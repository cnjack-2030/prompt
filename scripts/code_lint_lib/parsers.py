"""多语言词法掩码、注释提取与测试函数体量解析。"""

from __future__ import annotations

import ast
import io
import re
import tokenize
from dataclasses import dataclass

SCRIPT_EXTS = {".sh", ".bash", ".zsh", ".ps1"}

RUST_CHAR_LITERAL_RE = re.compile(
    r"'(?:\\(?:x[0-9a-fA-F]{2}|u\{[0-9a-fA-F_]+\}|.)|[^'\\\n])'"
)
RUST_TEST_ATTR_RE = re.compile(
    r"#\[\s*(?:[a-zA-Z_]\w*::)*(?:test|wasm_bindgen_test|rstest|test_case)\b"
)
RUST_FN_DECL_RE = re.compile(
    r"(?:pub(?:\([^)]*\))?\s+)?(?:async\s+)?(?:unsafe\s+)?fn\s+([a-zA-Z_]\w*)\b"
)
GO_TEST_FN_RE = re.compile(r"^\s*func\s+((?:Test|Fuzz|Benchmark)[A-Z0-9_]\w*)\s*\(")
JS_TEST_HEAD_RE = re.compile(
    r"(?<![\w.$])(?:it|test)(?:\s*\.\s*(?:only|concurrent|skip|todo|failing|fixme|serial))*"
)
JS_EACH_RE = re.compile(r"\s*\.\s*each\b")
JS_LEADING_COMMENT_RE = re.compile(r"(?:\s+|//[^\n]*|/\*[\s\S]*?\*/)*")
JS_REGEX_PREV_KEYWORDS = {
    "return",
    "case",
    "throw",
    "in",
    "of",
    "typeof",
    "void",
    "delete",
    "new",
    "yield",
    "await",
    "else",
    "do",
}
HTML_EMBEDDED_BLOCK_RE = re.compile(
    r"<(script|style)\b[^>]*>(.*?)</\1\s*>", re.IGNORECASE | re.DOTALL
)
JS_TITLE_ARG_RE = re.compile(
    r"""^\s*(?:'((?:\\.|[^'\\\n])*)'|"((?:\\.|[^"\\\n])*)"|`((?:\\.|[^`\\])*)`)"""
)
HASH_COMMENT_TOKEN_RE = re.compile(
    r"""'[^']*'|"(?:\\.|[^"\\])*"|\\.|(?<![^\s;|&()])(#.*)"""
)


@dataclass(frozen=True)
class TestFunction:
    name: str
    start_line: int
    end_line: int
    span: int
    is_js_title: bool = False


def _rust_raw_string_end(text: str, start: int) -> int:
    n = len(text)
    if text[start] != "r":
        return -1
    if start > 0 and (text[start - 1].isalnum() or text[start - 1] == "_"):
        is_prefixed = text[start - 1] in ("b", "c") and (
            start == 1 or not (text[start - 2].isalnum() or text[start - 2] == "_")
        )
        if not is_prefixed:
            return -1
    j = start + 1
    while j < n and text[j] == "#":
        j += 1
    if j >= n or text[j] != '"':
        return -1
    end_seq = '"' + ("#" * (j - start - 1))
    end_idx = text.find(end_seq, j + 1)
    return n if end_idx == -1 else end_idx + len(end_seq)


def _can_start_js_regex(masked: list[str]) -> bool:
    """判断当前位置是否处于 JS/TS 允许正则字面量起始的表达式上下文。"""
    word_chars: list[str] = []
    prev_ch = ""
    for chunk in reversed(masked):
        for ch in reversed(chunk):
            if not prev_ch:
                if ch.isspace():
                    continue
                prev_ch = ch
                if ch.isalnum() or ch in ("_", "$"):
                    word_chars.append(ch)
                elif ch not in ("+", "-"):
                    return ch in "([,;:!&|?{}~*%^="
            elif word_chars:
                if ch.isalnum() or ch in ("_", "$"):
                    word_chars.append(ch)
                else:
                    return "".join(reversed(word_chars)) in JS_REGEX_PREV_KEYWORDS
            else:
                return ch != prev_ch
    if word_chars:
        return "".join(reversed(word_chars)) in JS_REGEX_PREV_KEYWORDS
    return True


def _js_regex_literal_end(text: str, start: int) -> int:
    """扫描 JS/TS 正则字面量 /pattern/，成功返回闭合 / 后下标，否则返回 -1。"""
    i, n, in_class = start + 1, len(text), False
    while i < n:
        c = text[i]
        if c == "\n":
            return -1
        if c == "\\" and i + 1 < n and text[i + 1] != "\n":
            i += 2
            continue
        if c == "[":
            in_class = True
        elif c == "]" and in_class:
            in_class = False
        elif c == "/" and not in_class:
            return i + 1
        i += 1
    return -1


def _scan_js_template_seg(
    text: str, i: int, line_no: int, masked: list[str], tpl_braces: list[int]
) -> tuple[int, int]:
    """扫描 JS 模板字符串体，遇 `${` 压栈返回代码模式，遇闭合反引号结束。"""
    n = len(text)
    while i < n:
        c = text[i]
        if c == "\n":
            masked.append("\n")
            line_no += 1
            i += 1
            continue
        if c == "\\" and i + 1 < n:
            nxt_nl = text[i + 1] == "\n"
            masked.append(" \n" if nxt_nl else "  ")
            line_no += int(nxt_nl)
            i += 2
            continue
        if c == "$" and i + 1 < n and text[i + 1] == "{":
            masked.append("  ")
            tpl_braces.append(1)
            return i + 2, line_no
        masked.append(" ")
        i += 1
        if c == "`":
            return i, line_no
    return i, line_no


def _scan_c_like(
    text: str, *, rust_mode: bool = False, js_mode: bool = False, go_mode: bool = False
) -> tuple[str, list[tuple[int, str]]]:
    """返回等长去注释/去字符串掩码，以及 (1-based 行号, 注释片段) 列表。"""
    masked: list[str] = []
    comments: list[tuple[int, str]] = []
    tpl_braces: list[int] = []
    i, n, line_no = 0, len(text), 1

    while i < n:
        ch = text[i]
        nxt = text[i + 1] if i + 1 < n else ""
        if ch == "\n":
            masked.append("\n")
            line_no += 1
            i += 1
            continue
        if ch == "/" and nxt == "/":
            end = text.find("\n", i + 2)
            end = n if end == -1 else end
            comments.append((line_no, text[i + 2 : end]))
            masked.append(" " * (end - i))
            i = end
            continue
        if ch == "/" and nxt == "*":
            depth, cur_line, i, buf = 1, line_no, i + 2, []
            masked.append("  ")
            while i < n and depth > 0:
                c, c2 = text[i], text[i + 1] if i + 1 < n else ""
                if rust_mode and c == "/" and c2 == "*":
                    depth += 1
                    masked.append("  ")
                    i += 2
                elif c == "*" and c2 == "/":
                    depth -= 1
                    masked.append("  ")
                    i += 2
                elif c == "\n":
                    if buf:
                        comments.append((cur_line, "".join(buf)))
                        buf = []
                    masked.append("\n")
                    line_no += 1
                    cur_line = line_no
                    i += 1
                else:
                    buf.append(c)
                    masked.append(" ")
                    i += 1
            if buf:
                comments.append((cur_line, "".join(buf)))
            continue
        if js_mode and ch == "/" and _can_start_js_regex(masked):
            re_end = _js_regex_literal_end(text, i)
            if re_end != -1:
                masked.append(" " * (re_end - i))
                i = re_end
                continue
        if rust_mode:
            raw_end = _rust_raw_string_end(text, i)
            if raw_end != -1:
                seg = text[i:raw_end]
                line_no += seg.count("\n")
                masked.append("".join("\n" if c == "\n" else " " for c in seg))
                i = raw_end
                continue
            if ch == "'" and (m := RUST_CHAR_LITERAL_RE.match(text, i)):
                masked.append(" " * (m.end() - i))
                i = m.end()
                continue
        if js_mode and ch == "`":
            masked.append(" ")
            i, line_no = _scan_js_template_seg(text, i + 1, line_no, masked, tpl_braces)
            continue
        if ch == '"' or ((js_mode or go_mode) and ch in ("'", "`")):
            quote = ch
            allow_multiline = quote == "`" or rust_mode
            masked.append(" ")
            i += 1
            while i < n:
                c = text[i]
                if c == "\n":
                    masked.append("\n")
                    line_no += 1
                    i += 1
                    if not allow_multiline:
                        break
                    continue
                if c == "\\" and (quote != "`" or js_mode) and i + 1 < n:
                    nxt_nl = text[i + 1] == "\n"
                    masked.append(" \n" if nxt_nl else "  ")
                    line_no += int(nxt_nl)
                    i += 2
                    continue
                masked.append(" ")
                i += 1
                if c == quote:
                    break
            continue
        if tpl_braces:
            if ch == "{":
                tpl_braces[-1] += 1
            elif ch == "}":
                tpl_braces[-1] -= 1
                if tpl_braces[-1] == 0:
                    tpl_braces.pop()
                    masked.append(" ")
                    i, line_no = _scan_js_template_seg(
                        text, i + 1, line_no, masked, tpl_braces
                    )
                    continue
        masked.append(ch)
        i += 1

    return "".join(masked), comments


def _extract_html_template_comments(text: str) -> list[tuple[int, str]]:
    """提取 Vue/Svelte 中 <script>/<style> 注释以及外部多行 HTML 注释，避免字符串误报。"""
    comments: list[tuple[int, str]] = []
    outside_chars = list(text)
    for m in HTML_EMBEDDED_BLOCK_RE.finditer(text):
        base_line = text.count("\n", 0, m.start(2)) + 1
        _, block_comments = _scan_c_like(m.group(2), js_mode=True)
        comments.extend((base_line + ln - 1, txt) for ln, txt in block_comments)
        for idx in range(m.start(), m.end()):
            if outside_chars[idx] != "\n":
                outside_chars[idx] = " "
    outside = "".join(outside_chars)
    pos = 0
    while (start := outside.find("<!--", pos)) != -1:
        end = outside.find("-->", start + 4)
        body = outside[start + 4 :] if end == -1 else outside[start + 4 : end]
        base_line = outside.count("\n", 0, start) + 1
        for offset, part in enumerate(body.split("\n")):
            if part.strip():
                comments.append((base_line + offset, part))
        if end == -1:
            break
        pos = end + 3
    comments.sort(key=lambda item: item[0])
    return comments


def _lua_long_bracket_end(text: str, start: int) -> tuple[int, int]:
    """若 text[start:] 为 Lua 长方括号 [=[...]=]，返回 (内容起始, 闭合后下标)，否则 (-1, -1)。"""
    n = len(text)
    if start >= n or text[start] != "[":
        return -1, -1
    eq_idx = start + 1
    while eq_idx < n and text[eq_idx] == "=":
        eq_idx += 1
    if eq_idx >= n or text[eq_idx] != "[":
        return -1, -1
    close_seq = "]" + ("=" * (eq_idx - start - 1)) + "]"
    end_idx = text.find(close_seq, eq_idx + 1)
    return eq_idx + 1, (n if end_idx == -1 else end_idx + len(close_seq))


def _extract_sql_lua_comments(text: str, *, is_lua: bool) -> list[tuple[int, str]]:
    """跳过字符串后提取 SQL/Lua 行注释与多行块注释。"""
    comments: list[tuple[int, str]] = []
    i, n, line_no = 0, len(text), 1
    while i < n:
        ch, nxt = text[i], text[i + 1] if i + 1 < n else ""
        if ch == "\n":
            line_no += 1
            i += 1
            continue
        if ch in ("'", '"'):
            quote = ch
            i += 1
            while i < n:
                c = text[i]
                if c == "\n":
                    line_no += 1
                if is_lua and c == "\\" and i + 1 < n:
                    if text[i + 1] == "\n":
                        line_no += 1
                    i += 2
                    continue
                if c == quote:
                    if not is_lua and i + 1 < n and text[i + 1] == quote:
                        i += 2
                        continue
                    i += 1
                    break
                i += 1
            continue
        if is_lua and ch == "[":
            body_start, end_after = _lua_long_bracket_end(text, i)
            if body_start != -1:
                line_no += text.count("\n", i, end_after)
                i = end_after
                continue
        if ch == "-" and nxt == "-":
            if is_lua:
                body_start, end_after = _lua_long_bracket_end(text, i + 2)
                if body_start != -1:
                    close_len = body_start - (i + 2)
                    body_end = (
                        end_after - close_len
                        if end_after < n
                        or text.endswith("]" + "=" * (close_len - 2) + "]")
                        else n
                    )
                    body = text[body_start:body_end]
                    for offset, part in enumerate(body.split("\n")):
                        if part.strip():
                            comments.append((line_no + offset, part))
                    line_no += text.count("\n", i, end_after)
                    i = end_after
                    continue
            end = text.find("\n", i + 2)
            end = n if end == -1 else end
            comments.append((line_no, text[i + 2 : end]))
            i = end
            continue
        if not is_lua and ch == "/" and nxt == "*":
            depth, cur_line, i, buf = 1, line_no, i + 2, []
            while i < n and depth > 0:
                c, c2 = text[i], text[i + 1] if i + 1 < n else ""
                if c == "/" and c2 == "*":
                    depth += 1
                    i += 2
                elif c == "*" and c2 == "/":
                    depth -= 1
                    i += 2
                elif c == "\n":
                    if buf:
                        comments.append((cur_line, "".join(buf)))
                        buf = []
                    line_no += 1
                    cur_line = line_no
                    i += 1
                else:
                    buf.append(c)
                    i += 1
            if buf:
                comments.append((cur_line, "".join(buf)))
            continue
        i += 1
    return comments


def _extract_python_comments(text: str) -> list[tuple[int, str]]:
    try:
        return [
            (tok.start[0], tok.string[1:])
            for tok in tokenize.generate_tokens(io.StringIO(text).readline)
            if tok.type == tokenize.COMMENT
        ]
    except (tokenize.TokenError, IndentationError):
        return _extract_hash_comments(text)


def _extract_hash_comments(text: str) -> list[tuple[int, str]]:
    comments: list[tuple[int, str]] = []
    for line_no, raw in enumerate(text.splitlines(), start=1):
        for m in HASH_COMMENT_TOKEN_RE.finditer(raw):
            if m.group(1) is not None:
                comments.append((line_no, m.group(1)[1:]))
                break
    return comments


def _find_matching_delim(
    masked: str, open_idx: int, open_ch: str, close_ch: str
) -> int:
    depth = 0
    for idx in range(open_idx, len(masked)):
        if masked[idx] == open_ch:
            depth += 1
        elif masked[idx] == close_ch:
            depth -= 1
            if depth == 0:
                return idx
    return -1


def _line_offsets(text: str) -> list[int]:
    starts: list[int] = []
    pos = 0
    for line in text.splitlines(keepends=True):
        starts.append(pos)
        pos += len(line)
    return starts


def _find_rust_fn_body_open(masked: str, after_name: int) -> int:
    """定位 Rust 函数体起始 `{`，跳过参数列表与 `[T; N]` 等括号内分号。"""
    n = len(masked)
    paren_open = masked.find("(", after_name)
    if paren_open == -1:
        return -1
    paren_close = _find_matching_delim(masked, paren_open, "(", ")")
    if paren_close == -1:
        return -1
    depth_paren = depth_brack = 0
    for idx in range(paren_close + 1, n):
        ch = masked[idx]
        if ch == "(":
            depth_paren += 1
        elif ch == ")":
            depth_paren = max(0, depth_paren - 1)
        elif ch == "[":
            depth_brack += 1
        elif ch == "]":
            depth_brack = max(0, depth_brack - 1)
        elif depth_paren == 0 and depth_brack == 0:
            if ch == "{":
                return idx
            if ch == ";":
                return -1
    return -1


def _extract_rust_test_fns(masked: str) -> list[TestFunction]:
    out: list[TestFunction] = []
    seen_fn_starts: set[int] = set()
    n = len(masked)
    pos = 0
    while m := RUST_TEST_ATTR_RE.search(masked, pos):
        attr_start = m.start()
        attr_end = _find_matching_delim(masked, attr_start + 1, "[", "]")
        if attr_end == -1:
            pos = m.end()
            continue
        scan = attr_end + 1
        while scan < n:
            while scan < n and masked[scan].isspace():
                scan += 1
            if masked.startswith("#[", scan):
                next_end = _find_matching_delim(masked, scan + 1, "[", "]")
                if next_end == -1:
                    break
                scan = next_end + 1
                continue
            break
        fn_match = RUST_FN_DECL_RE.match(masked, scan)
        if not fn_match or scan in seen_fn_starts:
            pos = attr_end + 1
            continue
        seen_fn_starts.add(scan)
        brace_open = _find_rust_fn_body_open(masked, fn_match.end())
        if brace_open == -1:
            pos = fn_match.end()
            continue
        brace_close = _find_matching_delim(masked, brace_open, "{", "}")
        if brace_close == -1:
            pos = brace_open + 1
            continue
        start_line = masked.count("\n", 0, attr_start) + 1
        end_line = masked.count("\n", 0, brace_close) + 1
        out.append(
            TestFunction(
                fn_match.group(1), start_line, end_line, end_line - start_line + 1
            )
        )
        pos = brace_close + 1
    return out


def _extract_python_test_fns(text: str) -> list[TestFunction]:
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return []
    out = [
        TestFunction(
            node.name,
            start := min([node.lineno, *(d.lineno for d in node.decorator_list)]),
            end := (node.end_lineno or node.lineno),
            end - start + 1,
        )
        for node in ast.walk(tree)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        and node.name.startswith("test_")
    ]
    out.sort(key=lambda fn: (fn.start_line, fn.name))
    return out


def _extract_js_test_fns(text: str, masked: str) -> list[TestFunction]:
    out: list[TestFunction] = []
    pos, n = 0, len(masked)
    while m := JS_TEST_HEAD_RE.search(masked, pos):
        scan = m.end()
        if each_m := JS_EACH_RE.match(masked, scan):
            after_each = each_m.end()
            while after_each < n and masked[after_each].isspace():
                after_each += 1
            if after_each < n and masked[after_each] == "(":
                # 区分 test.each(cases)(...) 与模板标签 test.each`...`(...)：后者原文中 .each 后紧跟反引号
                raw_after = each_m.end()
                while raw_after < n and text[raw_after].isspace():
                    raw_after += 1
                if raw_after < n and text[raw_after] == "`":
                    scan = after_each
                else:
                    each_close = _find_matching_delim(masked, after_each, "(", ")")
                    if each_close == -1:
                        pos = m.end()
                        continue
                    scan = each_close + 1
            else:
                pos = m.end()
                continue
        while scan < n and masked[scan].isspace():
            scan += 1
        if scan >= n or masked[scan] != "(":
            pos = m.end()
            continue
        open_paren = scan
        close_paren = _find_matching_delim(masked, open_paren, "(", ")")
        if close_paren == -1:
            pos = open_paren + 1
            continue
        start_line = masked.count("\n", 0, m.start()) + 1
        end_line = masked.count("\n", 0, close_paren) + 1
        arg_slice = text[open_paren + 1 : close_paren]
        lead = JS_LEADING_COMMENT_RE.match(arg_slice)
        title_match = JS_TITLE_ARG_RE.match(
            arg_slice[lead.end() :] if lead else arg_slice
        )
        raw_title = (
            (title_match.group(1) or title_match.group(2) or title_match.group(3) or "")
            if title_match
            else ""
        )
        title = " ".join(raw_title.split()) if title_match else f"line_{start_line}"
        out.append(
            TestFunction(
                title,
                start_line,
                end_line,
                end_line - start_line + 1,
                bool(title_match),
            )
        )
        pos = close_paren + 1
    return out


def _extract_go_test_fns(masked: str) -> list[TestFunction]:
    masked_lines, starts = masked.splitlines(), _line_offsets(masked)
    out: list[TestFunction] = []
    for idx, line in enumerate(masked_lines):
        m = GO_TEST_FN_RE.match(line)
        if not m:
            continue
        brace_open = masked.find("{", starts[idx])
        brace_close = (
            _find_matching_delim(masked, brace_open, "{", "}")
            if brace_open != -1
            else -1
        )
        if brace_close == -1:
            continue
        start_line, end_line = idx + 1, masked.count("\n", 0, brace_close) + 1
        out.append(
            TestFunction(m.group(1), start_line, end_line, end_line - start_line + 1)
        )
    return out


def extract_comments_and_tests(
    text: str, ext: str, is_test: bool
) -> tuple[list[tuple[int, str]], list[TestFunction]]:
    if ext == ".py":
        return _extract_python_comments(text), (
            _extract_python_test_fns(text) if is_test else []
        )
    if ext in SCRIPT_EXTS or ext == ".rb":
        return _extract_hash_comments(text), []
    if ext == ".rs":
        masked, comments = _scan_c_like(text, rust_mode=True)
        return comments, (_extract_rust_test_fns(masked) if is_test else [])
    if ext in {".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs"}:
        masked, comments = _scan_c_like(text, js_mode=True)
        return comments, (_extract_js_test_fns(text, masked) if is_test else [])
    if ext == ".go":
        masked, comments = _scan_c_like(text, go_mode=True)
        return comments, (_extract_go_test_fns(masked) if is_test else [])
    if ext in {".vue", ".svelte"}:
        return _extract_html_template_comments(text), []
    if ext in {".sql", ".lua"}:
        return _extract_sql_lua_comments(text, is_lua=ext == ".lua"), []
    _, comments = _scan_c_like(text)
    return comments, []
