"""Rust 与 Shell/YAML 轻量词法扫描原语（零外部依赖）。"""

from __future__ import annotations


def scan_rust_char_literal(line: str, quote_idx: int) -> int | None:
    """若 line[quote_idx] 开启字符字面量（区别于生命周期 'a），返回闭合单引号后的索引。"""
    n = len(line)
    if quote_idx + 2 >= n or line[quote_idx] != "'":
        return None
    if line[quote_idx + 1] == "\\":
        i = quote_idx + 2
        while i < n:
            if line[i] == "'":
                return i + 1
            if line[i] == "\\":
                i += 2
            else:
                i += 1
        return None
    if line[quote_idx + 1] != "'" and line[quote_idx + 2] == "'":
        return quote_idx + 3
    return None


def scan_rust_lines(lines: list[str]) -> tuple[list[str], list[int]]:
    """一次词法扫描去除 Rust 注释，并精确计算每行真实代码级大括号净变化。"""
    out: list[str] = []
    deltas: list[int] = []
    block_depth = 0
    in_str = False
    raw_hashes: int | None = None

    for line in lines:
        buf: list[str] = []
        delta = 0
        i = 0
        n = len(line)
        escaped = False
        while i < n:
            ch = line[i]
            if block_depth > 0:
                if ch == "/" and i + 1 < n and line[i + 1] == "*":
                    block_depth += 1
                    i += 2
                elif ch == "*" and i + 1 < n and line[i + 1] == "/":
                    block_depth -= 1
                    i += 2
                else:
                    i += 1
                continue

            if raw_hashes is not None:
                buf.append(ch)
                if ch == '"':
                    end_hashes = 0
                    while (
                        i + 1 + end_hashes < n
                        and line[i + 1 + end_hashes] == "#"
                        and end_hashes < raw_hashes
                    ):
                        end_hashes += 1
                    if end_hashes == raw_hashes:
                        buf.extend("#" * end_hashes)
                        i += 1 + end_hashes
                        raw_hashes = None
                        continue
                i += 1
                continue

            if in_str:
                buf.append(ch)
                if escaped:
                    escaped = False
                elif ch == "\\":
                    escaped = True
                elif ch == '"':
                    in_str = False
                i += 1
                continue

            if ch == "/" and i + 1 < n and line[i + 1] == "/":
                break
            if ch == "/" and i + 1 < n and line[i + 1] == "*":
                block_depth += 1
                i += 2
                continue

            if ch == "b" and i + 1 < n and line[i + 1] == "'":
                end_char = scan_rust_char_literal(line, i + 1)
                if end_char is not None:
                    buf.append(line[i:end_char])
                    i = end_char
                    continue
            if ch == "'":
                end_char = scan_rust_char_literal(line, i)
                if end_char is not None:
                    buf.append(line[i:end_char])
                    i = end_char
                    continue

            prev_is_ident = i > 0 and (line[i - 1].isalnum() or line[i - 1] == "_")
            if not prev_is_ident and ch in ("r", "b", "c"):
                j = (
                    i + 1
                    if ch == "r"
                    else (i + 2 if i + 1 < n and line[i + 1] == "r" else -1)
                )
                if j != -1:
                    k = j
                    while k < n and line[k] == "#":
                        k += 1
                    if k < n and line[k] == '"':
                        buf.append(line[i : k + 1])
                        raw_hashes = k - j
                        i = k + 1
                        continue

            if ch == '"':
                in_str = True
                buf.append(ch)
                i += 1
                continue

            if ch == "{":
                delta += 1
            elif ch == "}":
                delta -= 1

            buf.append(ch)
            i += 1
        out.append("".join(buf))
        deltas.append(delta)
    return out, deltas


def mask_double_quoted(text: str) -> str:
    """将双引号字符串内容替换为空格，避免文档属性字符串触发 derive/schema 误匹配。"""
    out: list[str] = []
    in_str = False
    escaped = False
    for ch in text:
        if in_str:
            if escaped:
                escaped = False
                out.append(" ")
            elif ch == "\\":
                escaped = True
                out.append(" ")
            elif ch == '"':
                in_str = False
                out.append('"')
            else:
                out.append(" ")
        else:
            if ch == '"':
                in_str = True
            out.append(ch)
    return "".join(out)


def collect_attribute_block(lines: list[str], start_idx: int) -> tuple[str, int]:
    """从属性起始行开始收集一个完整 #[...] 块（支持跨多行字符串与嵌套括号）。"""
    chunks: list[str] = []
    bracket_depth = 0
    started = False
    in_str = False
    idx = start_idx
    while idx < len(lines):
        code = lines[idx]
        chunks.append(code)
        escaped = False
        i = 0
        n = len(code)
        while i < n:
            ch = code[i]
            if in_str:
                if escaped:
                    escaped = False
                elif ch == "\\":
                    escaped = True
                elif ch == '"':
                    in_str = False
                i += 1
                continue
            if ch == "'":
                end_char = scan_rust_char_literal(code, i)
                if end_char is not None:
                    i = end_char
                    continue
            if ch == '"':
                in_str = True
            elif ch == "[":
                bracket_depth += 1
                started = True
            elif ch == "]":
                bracket_depth = max(0, bracket_depth - 1)
            i += 1
        idx += 1
        if started and bracket_depth == 0:
            break
    return "\n".join(chunks), idx


def split_top_level_commas(text: str) -> list[str]:
    """按顶层逗号拆分单行结构体字段（跳过括号、方括号、尖括号与引号内部逗号）。"""
    parts: list[str] = []
    cur: list[str] = []
    paren = bracket = angle = 0
    in_str = False
    escaped = False
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if in_str:
            cur.append(ch)
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_str = False
            i += 1
            continue
        if ch == "'":
            end_char = scan_rust_char_literal(text, i)
            if end_char is not None:
                cur.append(text[i:end_char])
                i = end_char
                continue
        if ch == '"':
            in_str = True
        elif ch == "(":
            paren += 1
        elif ch == ")":
            paren = max(0, paren - 1)
        elif ch == "[":
            bracket += 1
        elif ch == "]":
            bracket = max(0, bracket - 1)
        elif ch == "<":
            angle += 1
        elif ch == ">":
            angle = max(0, angle - 1)
        elif ch == "," and paren == 0 and bracket == 0 and angle == 0:
            parts.append("".join(cur))
            cur.clear()
            i += 1
            continue
        cur.append(ch)
        i += 1
    if cur:
        parts.append("".join(cur))
    return parts


def pop_leading_attr(seg: str) -> tuple[str | None, str]:
    """剥离行首单个完整 #[...] 属性（感知字符串与嵌套方括号）。"""
    if not seg.startswith("#["):
        return None, seg
    depth = 0
    in_str = False
    escaped = False
    for idx, ch in enumerate(seg):
        if in_str:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch == "[":
            depth += 1
        elif ch == "]":
            depth -= 1
            if depth == 0:
                return seg[: idx + 1], seg[idx + 1 :].strip()
    return None, seg


def strip_shell_inline_comment(line: str) -> str:
    """剥离 Shell/YAML 行尾 # 注释（保留引号内 #、${...} 展开及紧贴非空白字符的 #）。"""
    in_single = False
    in_double = False
    escaped = False
    brace_expand = 0
    i = 0
    n = len(line)
    while i < n:
        ch = line[i]
        if in_single:
            if ch == "'":
                in_single = False
            i += 1
            continue
        if in_double:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_double = False
            i += 1
            continue
        if escaped:
            escaped = False
            i += 1
            continue
        if ch == "\\":
            escaped = True
        elif ch == "'":
            in_single = True
        elif ch == '"':
            in_double = True
        elif ch == "$" and i + 1 < n and line[i + 1] == "{":
            brace_expand += 1
            i += 2
            continue
        elif ch == "}" and brace_expand > 0:
            brace_expand -= 1
        elif ch == "#" and brace_expand == 0 and (i == 0 or line[i - 1].isspace()):
            return line[:i].rstrip()
        i += 1
    return line


def detect_heredoc_start(line: str) -> tuple[str, bool] | None:
    """仅在 Shell 引号外识别真实 heredoc（<< / <<-），显式忽略引号内文本与 <<< here-string。"""
    in_single = False
    in_double = False
    escaped = False
    i = 0
    n = len(line)
    while i < n:
        ch = line[i]
        if in_single:
            if ch == "'":
                in_single = False
            i += 1
            continue
        if in_double:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_double = False
            i += 1
            continue
        if escaped:
            escaped = False
            i += 1
            continue
        if ch == "\\":
            escaped = True
            i += 1
            continue
        if ch == "'":
            in_single = True
            i += 1
            continue
        if ch == '"':
            in_double = True
            i += 1
            continue
        if ch == "<" and i + 1 < n and line[i + 1] == "<":
            # 排除 <<< here-string
            if i + 2 < n and line[i + 2] == "<":
                i += 3
                continue
            j = i + 2
            strip_tabs = False
            if j < n and line[j] == "-":
                strip_tabs = True
                j += 1
            while j < n and line[j].isspace():
                j += 1
            if j >= n:
                return None
            if line[j] in ("'", '"'):
                q = line[j]
                end = line.find(q, j + 1)
                if end != -1 and end > j + 1:
                    return line[j + 1 : end], strip_tabs
                return None
            start = j
            while j < n and (line[j].isalnum() or line[j] in ("_", "-")):
                j += 1
            if j > start:
                return line[start:j], strip_tabs
            i += 2
            continue
        i += 1
    return None
