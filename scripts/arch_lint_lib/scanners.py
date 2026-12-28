"""跨语言注释/字符串遮罩、导入提取、分支统计与 POSIX glob 匹配（零外部依赖）。"""

from __future__ import annotations

import ast
import posixpath
import re
from dataclasses import dataclass
from pathlib import Path

C_LIKE_EXTS = {
    ".ts",
    ".tsx",
    ".js",
    ".jsx",
    ".mjs",
    ".cjs",
    ".go",
    ".java",
    ".kt",
    ".swift",
    ".c",
    ".h",
    ".cc",
    ".cpp",
    ".hpp",
    ".cs",
    ".zig",
    ".dart",
}
JS_LIKE_EXTS = {".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs"}
SFC_EXTS = {".vue", ".svelte"}
RUST_EXTS = {".rs"}
PYTHON_EXTS = {".py"}
GO_EXTS = {".go"}
HASH_COMMENT_EXTS = {".py", ".sh", ".bash", ".zsh", ".rb", ".yaml", ".yml", ".toml"}

SCRIPT_TAG_RE = re.compile(r"<script\b[^>]*>(.*?)</script>", re.IGNORECASE | re.DOTALL)
JS_IMPORT_FROM_RE = re.compile(
    r"(?<![.\w$])import\s+(?:type\s+)?(?:[^;=()'\"]*?)\bfrom\s*(['\"])([^'\"]+)\1",
    re.DOTALL,
)
JS_REEXPORT_FROM_RE = re.compile(
    r"(?<![.\w$])export\s+(?:type\s+)?(?:\*(?:\s+as\s+[A-Za-z_$][\w$]*)?|\{[^}]*\})\s*from\s*(['\"])([^'\"]+)\1",
    re.DOTALL,
)
JS_BARE_IMPORT_RE = re.compile(r"(?:^|[;\n])\s*import\s*(['\"])([^'\"]+)\1")
JS_DYNAMIC_IMPORT_RE = re.compile(
    r"\b(?:import|require)\s*\(\s*(['\"])([^'\"]+)\1\s*\)"
)
JS_REGEX_PREFIX_KEYWORDS = {
    "return",
    "case",
    "throw",
    "typeof",
    "in",
    "of",
    "void",
    "delete",
    "await",
    "yield",
    "new",
    "else",
    "do",
}
JS_REGEX_PREFIX_CHARS = set("([{,;:!&|?+-*%~^<>=")
RUST_USE_RE = re.compile(
    r"(?:^|[;\n])\s*(?:pub(?:\([^)]*\))?\s+)?use\s+([^;]+);", re.DOTALL
)
RUST_EXTERN_CRATE_RE = re.compile(
    r"(?:^|[;\n])\s*(?:pub(?:\([^)]*\))?\s+)?extern\s+crate\s+([A-Za-z_][A-Za-z0-9_]*)\b"
)
CFG_TEST_RE = re.compile(r"#\[\s*cfg\s*\(\s*test\s*\)\s*\]")
GO_IMPORT_SINGLE_RE = re.compile(
    r"(?:^|[;\n])\s*import\s+(?:[A-Za-z0-9_.]+\s+)?\"([^\"]+)\""
)
GO_IMPORT_BLOCK_RE = re.compile(r"(?:^|[;\n])\s*import\s*\(([^)]*)\)", re.DOTALL)
GO_IMPORT_ENTRY_RE = re.compile(r"\"([^\"]+)\"")
DEFAULT_BRANCH_RE = re.compile(r"\b(?:if|elif|case|match|switch)\b")


@dataclass(frozen=True)
class ImportRef:
    line: int
    raw: str
    resolved: tuple[str, ...]


def expand_braces(pattern: str) -> list[str]:
    """展开单层或多组 {a,b} 花括号 glob 表达式。"""
    match = re.search(r"\{([^{}]+)\}", pattern)
    if not match:
        return [pattern]
    prefix = pattern[: match.start()]
    suffix = pattern[match.end() :]
    results: list[str] = []
    for option in match.group(1).split(","):
        results.extend(expand_braces(f"{prefix}{option.strip()}{suffix}"))
    return results


def _glob_single_to_regex(pattern: str) -> re.Pattern[str]:
    i = 0
    n = len(pattern)
    parts: list[str] = ["^"]
    while i < n:
        ch = pattern[i]
        if ch == "*":
            if i + 1 < n and pattern[i + 1] == "*":
                if i + 2 < n and pattern[i + 2] == "/":
                    parts.append("(?:.*/)?")
                    i += 3
                else:
                    if i > 0 and pattern[i - 1] == "/" and i + 2 == n:
                        parts.pop()
                        parts.append("(?:/.*)?")
                    else:
                        parts.append(".*")
                    i += 2
            else:
                parts.append("[^/]*")
                i += 1
        elif ch == "?":
            parts.append("[^/]")
            i += 1
        else:
            parts.append(re.escape(ch))
            i += 1
    parts.append("$")
    return re.compile("".join(parts))


def _strip_rel_prefix(path: str) -> str:
    """规范化斜杠并仅移除前导 './' 与 '/'，保留 '.config' 等点开头文件/目录名。"""
    norm = path.replace("\\", "/")
    while norm.startswith("./"):
        norm = norm[2:]
    return norm.lstrip("/")


def compile_glob(pattern: str) -> tuple[re.Pattern[str], ...]:
    """将支持 ** 与 {a,b} 的 POSIX glob 编译为正则元组。"""
    norm = _strip_rel_prefix(pattern)
    return tuple(_glob_single_to_regex(expanded) for expanded in expand_braces(norm))


def matches_any_glob(text: str, compiled: list[tuple[re.Pattern[str], ...]]) -> bool:
    norm = _strip_rel_prefix(text)
    return any(regex.match(norm) is not None for group in compiled for regex in group)


def extract_sibling_bucket(
    rel_path: str, sibling_glob: str, *, allow_bare: bool = False
) -> str | None:
    """给定如 'src/features/*' 或 'scripts/*_lib' 的兄弟目录模式，返回路径所属的兄弟目录根。"""
    norm_pattern = _strip_rel_prefix(sibling_glob).rstrip("/")
    norm_path = _strip_rel_prefix(rel_path)
    if "/" in norm_pattern:
        base, seg_pattern = norm_pattern.rsplit("/", 1)
    else:
        base, seg_pattern = "", norm_pattern
    if "*" not in seg_pattern:
        return None
    seg_re = _glob_single_to_regex(seg_pattern)
    prefix = f"{base}/" if base else ""
    if not norm_path.startswith(prefix):
        return None
    rest = norm_path[len(prefix) :]
    if not rest:
        return None
    if "/" not in rest:
        if not allow_bare or Path(rest).suffix.lower() in (
            C_LIKE_EXTS | SFC_EXTS | RUST_EXTS | PYTHON_EXTS
        ):
            return None
        sibling = rest
    else:
        sibling = rest.split("/", 1)[0]
    if seg_re.match(sibling) is None:
        return None
    return f"{base}/{sibling}" if base else sibling


def _strip_html_comments(text: str) -> str:
    """将 HTML 注释替换为等长空白并保留全部换行符。"""
    return re.sub(
        r"<!--.*?-->",
        lambda m: "".join("\n" if c == "\n" else " " for c in m.group(0)),
        text,
        flags=re.DOTALL,
    )


def _scan_rust_char_end(text: str, quote_idx: int) -> int | None:
    """若 text[quote_idx] 开启 Rust 字符字面量（含 \\xNN / \\u{...}），返回闭合单引号后的索引。"""
    n = len(text)
    if quote_idx + 2 >= n or text[quote_idx] != "'":
        return None
    if text[quote_idx + 1] == "\\":
        i = quote_idx + 2
        while i < n and text[i] != "\n":
            if text[i] == "'":
                return i + 1
            if text[i] == "\\":
                i += 2
            else:
                i += 1
        return None
    if text[quote_idx + 1] not in ("'", "\n") and text[quote_idx + 2] == "'":
        return quote_idx + 3
    return None


def _can_start_js_regex(text: str, slash_idx: int) -> bool:
    """判断 JS/TS 中位于 slash_idx 的 '/' 之前是否为允许出现正则字面量的上下文。"""
    # 紧贴 '<' 的 '</' 为 JSX/HTML 闭合标签，绝非正则字面量
    if slash_idx > 0 and text[slash_idx - 1] == "<":
        return False
    j = slash_idx - 1
    while j >= 0 and text[j] in " \t\r\n":
        j -= 1
    if j < 0:
        return True
    ch = text[j]
    if ch in JS_REGEX_PREFIX_CHARS:
        return True
    if ch.isalnum() or ch in ("_", "$"):
        end = j + 1
        while j >= 0 and (text[j].isalnum() or text[j] in ("_", "$")):
            j -= 1
        word = text[j + 1 : end]
        return word in JS_REGEX_PREFIX_KEYWORDS
    return False


def _scan_js_regex_end(text: str, slash_idx: int) -> int | None:
    """若 slash_idx 处为同行闭合的 JS/TS 正则字面量 /.../flags，返回结束索引。"""
    n = len(text)
    i = slash_idx + 1
    if i >= n or text[i] in ("/", "*", "\n"):
        return None
    in_class = False
    escaped = False
    while i < n:
        ch = text[i]
        if ch == "\n":
            return None
        if escaped:
            escaped = False
            i += 1
            continue
        if ch == "\\":
            escaped = True
            i += 1
            continue
        if in_class:
            if ch == "]":
                in_class = False
            i += 1
            continue
        if ch == "[":
            in_class = True
            i += 1
            continue
        if ch == "/":
            i += 1
            while i < n and text[i].isalpha():
                i += 1
            return i
        i += 1
    return None


def _mask_c_like(
    text: str,
    *,
    mask_strings: bool,
    nested_block_comment: bool,
    backtick_is_raw: bool = False,
    allow_js_regex: bool = False,
) -> str:
    """遮罩 C/JS/TS/Go/Rust 注释（及可选字符串内容），严格保留全部换行符与精确偏移。"""
    out: list[str] = []
    i = 0
    n = len(text)
    block_depth = 0
    in_line_comment = False
    str_quote: str | None = None
    rust_raw_hashes: int | None = None
    escaped = False

    while i < n:
        ch = text[i]
        if in_line_comment:
            if ch == "\n":
                in_line_comment = False
                out.append("\n")
            else:
                out.append(" ")
            i += 1
            continue

        if block_depth > 0:
            if nested_block_comment and ch == "/" and i + 1 < n and text[i + 1] == "*":
                block_depth += 1
                out.append("  ")
                i += 2
            elif ch == "*" and i + 1 < n and text[i + 1] == "/":
                block_depth -= 1
                out.append("  ")
                i += 2
            else:
                out.append("\n" if ch == "\n" else " ")
                i += 1
            continue

        if rust_raw_hashes is not None:
            if ch == '"':
                end_hashes = 0
                while (
                    i + 1 + end_hashes < n
                    and text[i + 1 + end_hashes] == "#"
                    and end_hashes < rust_raw_hashes
                ):
                    end_hashes += 1
                if end_hashes == rust_raw_hashes:
                    out.append('"' + "#" * end_hashes)
                    i += 1 + end_hashes
                    rust_raw_hashes = None
                    continue
            out.append("\n" if ch == "\n" else (" " if mask_strings else ch))
            i += 1
            continue

        if str_quote is not None:
            if escaped:
                out.append("\n" if ch == "\n" else (" " if mask_strings else ch))
                escaped = False
                i += 1
                continue
            if ch == "\\" and not (str_quote == "`" and backtick_is_raw):
                escaped = True
                out.append(" " if mask_strings else ch)
                i += 1
                continue
            if ch == str_quote:
                str_quote = None
                out.append(ch)
                i += 1
                continue
            # 非 Rust 语言中单/双引号字符串不允许未转义跨行，遇换行强制收口防吞没后续代码
            if ch == "\n" and str_quote in ('"', "'") and not nested_block_comment:
                str_quote = None
                out.append("\n")
                i += 1
                continue
            out.append("\n" if ch == "\n" else (" " if mask_strings else ch))
            i += 1
            continue

        if ch == "/" and i + 1 < n and text[i + 1] == "/":
            in_line_comment = True
            out.append("  ")
            i += 2
            continue
        if ch == "/" and i + 1 < n and text[i + 1] == "*":
            block_depth = 1
            out.append("  ")
            i += 2
            continue
        if allow_js_regex and ch == "/" and _can_start_js_regex(text, i):
            regex_end = _scan_js_regex_end(text, i)
            if regex_end is not None:
                out.append(" " * (regex_end - i) if mask_strings else text[i:regex_end])
                i = regex_end
                continue
        if nested_block_comment and ch in ("r", "b", "c"):
            prev_is_ident = i > 0 and (text[i - 1].isalnum() or text[i - 1] == "_")
            if not prev_is_ident:
                j = (
                    i + 1
                    if ch == "r"
                    else (i + 2 if i + 1 < n and text[i + 1] == "r" else -1)
                )
                if j != -1:
                    k = j
                    while k < n and text[k] == "#":
                        k += 1
                    if k < n and text[k] == '"':
                        out.append(text[i : k + 1])
                        rust_raw_hashes = k - j
                        i = k + 1
                        continue
        if ch in ('"', "'", "`"):
            # Rust 字符字面量（含 \xNN / \u{...}）与生命周期 'a 区分处理
            if ch == "'" and nested_block_comment:
                char_end = _scan_rust_char_end(text, i)
                if char_end is not None:
                    inner_len = char_end - i - 2
                    out.append(
                        f"'{' ' * inner_len}'" if mask_strings else text[i:char_end]
                    )
                    i = char_end
                    continue
                out.append(ch)
                i += 1
                continue
            # JS/TS 无字母前缀单引号字符串语法，紧贴字母后的单引号（如 JSX 文本 don't）视为撇号
            if ch == "'" and allow_js_regex and i > 0 and text[i - 1].isalpha():
                out.append(ch)
                i += 1
                continue
            str_quote = ch
            out.append(ch)
            i += 1
            continue

        out.append(ch)
        i += 1
    return "".join(out)


def _mask_python(text: str, *, mask_strings: bool) -> str:
    """遮罩 Python 注释与可选字符串内容，严格保留换行符。"""
    out: list[str] = []
    i = 0
    n = len(text)
    in_comment = False
    triple: str | None = None
    single: str | None = None
    escaped = False

    while i < n:
        ch = text[i]
        if in_comment:
            if ch == "\n":
                in_comment = False
                out.append("\n")
            else:
                out.append(" ")
            i += 1
            continue

        if triple is not None:
            if escaped:
                out.append("\n" if ch == "\n" else (" " if mask_strings else ch))
                escaped = False
                i += 1
                continue
            if ch == "\\":
                escaped = True
                out.append(" " if mask_strings else ch)
                i += 1
                continue
            if text[i : i + 3] == triple:
                out.append(triple)
                triple = None
                i += 3
                continue
            out.append("\n" if ch == "\n" else (" " if mask_strings else ch))
            i += 1
            continue

        if single is not None:
            if escaped:
                out.append("\n" if ch == "\n" else (" " if mask_strings else ch))
                escaped = False
                i += 1
                continue
            if ch == "\\":
                escaped = True
                out.append(" " if mask_strings else ch)
                i += 1
                continue
            if ch == single:
                out.append(ch)
                single = None
                i += 1
                continue
            out.append("\n" if ch == "\n" else (" " if mask_strings else ch))
            i += 1
            continue

        if ch == "#":
            in_comment = True
            out.append(" ")
            i += 1
            continue
        if text[i : i + 3] in ('"""', "'''"):
            triple = text[i : i + 3]
            out.append(triple)
            i += 3
            continue
        if ch in ('"', "'"):
            single = ch
            out.append(ch)
            i += 1
            continue

        out.append(ch)
        i += 1
    return "".join(out)


def mask_rust_cfg_test(text: str) -> str:
    """将 Rust #[cfg(test)] 后紧邻的 mod/花括号块替换为空白（保留换行）。

    花括号深度基于遮罩注释与字符串后的代码视图计算，防止测试字符串内假花括号打穿块边界。
    """
    raw_lines = text.splitlines(keepends=True)
    brace_lines = _mask_c_like(
        text, mask_strings=True, nested_block_comment=True
    ).splitlines(keepends=True)
    out: list[str] = []
    pending_cfg_test = False
    in_test_block = False
    brace_depth = 0

    for raw_line, code_line in zip(raw_lines, brace_lines, strict=False):
        nl = "\n" if raw_line.endswith("\n") else ""
        if in_test_block:
            brace_depth += code_line.count("{") - code_line.count("}")
            out.append(nl)
            if brace_depth <= 0:
                in_test_block = False
            continue
        cfg_match = CFG_TEST_RE.search(code_line)
        if cfg_match:
            after = code_line[cfg_match.end() :].strip()
            out.append(nl)
            if not after or after.startswith("#["):
                pending_cfg_test = True
            else:
                opens = after.count("{")
                closes = after.count("}")
                if opens > 0:
                    brace_depth = opens - closes
                    in_test_block = brace_depth > 0
                    pending_cfg_test = False
                elif after.endswith(";"):
                    pending_cfg_test = False
                else:
                    pending_cfg_test = True
            continue
        if pending_cfg_test:
            stripped = code_line.strip()
            if not stripped or stripped.startswith("#["):
                out.append(nl)
                continue
            opens = code_line.count("{")
            closes = code_line.count("}")
            if opens > 0:
                brace_depth = opens - closes
                in_test_block = brace_depth > 0
                pending_cfg_test = False
                out.append(nl)
                continue
            if stripped.endswith(";"):
                pending_cfg_test = False
                out.append(nl)
                continue
            pending_cfg_test = False
        out.append(raw_line)
    return "".join(out)


def mask_source(
    text: str, ext: str, *, mask_strings: bool, exclude_rust_cfg_test: bool
) -> str:
    """按文件扩展名遮罩注释与可选字符串，保持原始行号不变。"""
    ext_l = ext.lower()
    if ext_l in RUST_EXTS:
        masked = _mask_c_like(
            text, mask_strings=mask_strings, nested_block_comment=True
        )
        return mask_rust_cfg_test(masked) if exclude_rust_cfg_test else masked
    if ext_l in C_LIKE_EXTS:
        return _mask_c_like(
            text,
            mask_strings=mask_strings,
            nested_block_comment=False,
            backtick_is_raw=(ext_l in GO_EXTS),
            allow_js_regex=(ext_l in JS_LIKE_EXTS),
        )
    if ext_l in SFC_EXTS:
        # 保留 <script> 块内的代码并做 JS/TS 注释遮罩，其余 HTML 注释也替换为空格
        masked = _strip_html_comments(text)
        return re.sub(
            r"(<script\b[^>]*>)(.*?)(</script>)",
            lambda m: (
                m.group(1)
                + _mask_c_like(
                    m.group(2),
                    mask_strings=mask_strings,
                    nested_block_comment=False,
                    backtick_is_raw=False,
                    allow_js_regex=True,
                )
                + m.group(3)
            ),
            masked,
            flags=re.IGNORECASE | re.DOTALL,
        )
    if ext_l in HASH_COMMENT_EXTS:
        return _mask_python(text, mask_strings=mask_strings)
    return text


def _line_of_offset(text: str, offset: int) -> int:
    return text.count("\n", 0, offset) + 1


def _resolve_relative_posix(rel_file: str, specifier: str) -> str | None:
    if not (specifier.startswith(("./", "../")) or specifier in (".", "..")):
        return None
    base_dir = posixpath.dirname(rel_file)
    joined = posixpath.normpath(posixpath.join(base_dir, specifier))
    return _strip_rel_prefix(joined)


def _extract_js_imports(text: str, rel_file: str) -> list[ImportRef]:
    # 在遮罩注释、正则字面量与字符串内容后的 code_only 上匹配结构，再按精确偏移从原文切片恢复路径，
    # 彻底避免字符串或正则内含引号/"export " 跨行吞并后续真实导入语句。
    code_only = _mask_c_like(
        text, mask_strings=True, nested_block_comment=False, allow_js_regex=True
    )
    refs: list[ImportRef] = []
    seen: set[tuple[int, str]] = set()
    for regex in (
        JS_IMPORT_FROM_RE,
        JS_REEXPORT_FROM_RE,
        JS_BARE_IMPORT_RE,
        JS_DYNAMIC_IMPORT_RE,
    ):
        for match in regex.finditer(code_only):
            spec = text[match.start(2) : match.end(2)].strip()
            line = _line_of_offset(code_only, match.start(2))
            key = (line, spec)
            if spec and key not in seen:
                seen.add(key)
                resolved = _resolve_relative_posix(rel_file, spec)
                refs.append(
                    ImportRef(
                        line=line,
                        raw=spec,
                        resolved=(resolved,) if resolved else (),
                    )
                )
    return sorted(refs, key=lambda r: (r.line, r.raw))


def _expand_rust_use_tree(expr: str) -> list[str]:
    """展开 Rust use 树（如 crate::a::{b, c::{d, self}}）为扁平路径列表。"""
    s = " ".join(expr.split())
    if not s:
        return []
    brace = s.find("{")
    if brace == -1:
        cleaned = s.split(" as ", 1)[0].strip().rstrip(",")
        return [cleaned] if cleaned else []
    prefix = s[:brace].strip()
    end = s.rfind("}")
    if end == -1 or end <= brace:
        return [s]
    inner = s[brace + 1 : end]
    items: list[str] = []
    buf: list[str] = []
    depth = 0
    for ch in inner:
        if ch == "{":
            depth += 1
            buf.append(ch)
        elif ch == "}":
            depth = max(0, depth - 1)
            buf.append(ch)
        elif ch == "," and depth == 0:
            items.append("".join(buf).strip())
            buf = []
        else:
            buf.append(ch)
    if buf:
        items.append("".join(buf).strip())

    out: list[str] = []
    for item in items:
        if not item:
            continue
        for leaf in _expand_rust_use_tree(item):
            if leaf == "self":
                out.append(prefix.rstrip(":"))
            else:
                out.append(f"{prefix}{leaf}")
    return out


def _resolve_rust_path(rel_file: str, use_path: str) -> str | None:
    parts = [p for p in use_path.split("::") if p and p != "*"]
    if not parts:
        return None
    if parts[0] == "crate":
        # 寻找最近的 src/ 目录作为 crate 根
        file_parts = rel_file.split("/")
        if "src" in file_parts:
            src_idx = len(file_parts) - 1 - file_parts[::-1].index("src")
            crate_root = "/".join(file_parts[: src_idx + 1])
            return f"{crate_root}/" + "/".join(parts[1:])
        return "/".join(parts[1:])
    if parts[0] in ("super", "self"):
        file_name = posixpath.basename(rel_file)
        parent_dir = posixpath.dirname(rel_file)
        if file_name in ("mod.rs", "lib.rs", "main.rs"):
            cur_dir = parent_dir
        else:
            stem = Path(file_name).stem
            cur_dir = posixpath.join(parent_dir, stem) if parent_dir else stem
        idx = 0
        while idx < len(parts) and parts[idx] in ("super", "self"):
            if parts[idx] == "super":
                cur_dir = posixpath.dirname(cur_dir)
            idx += 1
        rest = "/".join(parts[idx:])
        return _strip_rel_prefix(posixpath.normpath(posixpath.join(cur_dir, rest)))
    return "/".join(parts)


def _extract_rust_imports(
    text: str, rel_file: str, *, exclude_tests: bool
) -> list[ImportRef]:
    cleaned = mask_source(
        text, ".rs", mask_strings=True, exclude_rust_cfg_test=exclude_tests
    )
    refs: list[ImportRef] = []
    for match in RUST_USE_RE.finditer(cleaned):
        line = _line_of_offset(cleaned, match.start(1))
        for expanded in _expand_rust_use_tree(match.group(1)):
            resolved = _resolve_rust_path(rel_file, expanded)
            refs.append(
                ImportRef(
                    line=line,
                    raw=expanded,
                    resolved=(resolved,) if resolved else (),
                )
            )
    for match in RUST_EXTERN_CRATE_RE.finditer(cleaned):
        crate = match.group(1)
        line = _line_of_offset(cleaned, match.start(1))
        refs.append(ImportRef(line=line, raw=crate, resolved=(crate,)))
    return sorted(refs, key=lambda r: (r.line, r.raw))


def _extract_python_imports(text: str, rel_file: str) -> list[ImportRef]:
    refs: list[ImportRef] = []
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return refs

    base_dir = posixpath.dirname(rel_file)
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                raw = alias.name
                refs.append(
                    ImportRef(
                        line=node.lineno,
                        raw=raw,
                        resolved=(raw.replace(".", "/"),),
                    )
                )
        elif isinstance(node, ast.ImportFrom):
            mod = node.module or ""
            level = node.level or 0
            if level > 0:
                up = base_dir
                for _ in range(level - 1):
                    up = posixpath.dirname(up)
                rel_mod = mod.replace(".", "/")
                base_res = _strip_rel_prefix(
                    posixpath.normpath(posixpath.join(up, rel_mod))
                )
                raw = "." * level + mod
                if not mod and node.names:
                    for alias in node.names:
                        sub = _strip_rel_prefix(
                            posixpath.normpath(posixpath.join(up, alias.name))
                        )
                        refs.append(
                            ImportRef(
                                line=node.lineno,
                                raw=f"{raw}{alias.name}",
                                resolved=(sub,),
                            )
                        )
                    continue
                extra = tuple(
                    _strip_rel_prefix(
                        posixpath.normpath(posixpath.join(base_res, alias.name))
                    )
                    for alias in node.names
                    if alias.name != "*"
                )
                refs.append(
                    ImportRef(
                        line=node.lineno,
                        raw=raw,
                        resolved=(base_res, *extra),
                    )
                )
            elif mod:
                base_res = mod.replace(".", "/")
                extra = tuple(
                    f"{base_res}/{alias.name}"
                    for alias in node.names
                    if alias.name != "*"
                )
                refs.append(
                    ImportRef(
                        line=node.lineno,
                        raw=mod,
                        resolved=(base_res, *extra),
                    )
                )
    return sorted(refs, key=lambda r: (r.line, r.raw))


def _extract_go_imports(text: str) -> list[ImportRef]:
    code_only = _mask_c_like(
        text, mask_strings=True, nested_block_comment=False, backtick_is_raw=True
    )
    refs: list[ImportRef] = []
    for match in GO_IMPORT_SINGLE_RE.finditer(code_only):
        pkg = text[match.start(1) : match.end(1)].strip()
        if pkg:
            refs.append(
                ImportRef(
                    line=_line_of_offset(code_only, match.start(1)),
                    raw=pkg,
                    resolved=(pkg,),
                )
            )
    for block in GO_IMPORT_BLOCK_RE.finditer(code_only):
        block_start = block.start(1)
        for entry in GO_IMPORT_ENTRY_RE.finditer(block.group(1)):
            s = block_start + entry.start(1)
            e = block_start + entry.end(1)
            pkg = text[s:e].strip()
            if pkg:
                refs.append(
                    ImportRef(
                        line=_line_of_offset(code_only, s), raw=pkg, resolved=(pkg,)
                    )
                )
    return sorted(refs, key=lambda r: (r.line, r.raw))


def extract_imports(
    text: str, rel_file: str, ext: str, *, exclude_rust_cfg_test: bool = True
) -> list[ImportRef]:
    """按文件类型提取真实代码中的导入引用（已剥离注释）。"""
    ext_l = ext.lower()
    if ext_l in JS_LIKE_EXTS:
        return _extract_js_imports(text, rel_file)
    if ext_l in SFC_EXTS:
        stripped = _strip_html_comments(text)
        refs: list[ImportRef] = []
        for match in SCRIPT_TAG_RE.finditer(stripped):
            base_line = _line_of_offset(stripped, match.start(1)) - 1
            for item in _extract_js_imports(match.group(1), rel_file):
                refs.append(
                    ImportRef(
                        line=base_line + item.line,
                        raw=item.raw,
                        resolved=item.resolved,
                    )
                )
        return sorted(refs, key=lambda r: (r.line, r.raw))
    if ext_l in PYTHON_EXTS:
        return _extract_python_imports(text, rel_file)
    if ext_l in RUST_EXTS:
        return _extract_rust_imports(
            text, rel_file, exclude_tests=exclude_rust_cfg_test
        )
    if ext_l in GO_EXTS:
        return _extract_go_imports(text)
    return []


def count_branches(
    text: str, ext: str, branch_regex: re.Pattern[str] | None = None
) -> int:
    """在去除注释与字符串后的源码中统计分支关键字数量。"""
    cleaned = mask_source(text, ext, mask_strings=True, exclude_rust_cfg_test=True)
    regex = branch_regex or DEFAULT_BRANCH_RE
    return sum(1 for _ in regex.finditer(cleaned))


def is_test_path(rel_path: str) -> bool:
    """判断仓内相对路径是否属于测试文件。"""
    p = Path(rel_path)
    parts_l = {part.lower() for part in p.parts[:-1]}
    if parts_l & {"tests", "test", "__tests__", "e2e", "spec"}:
        return True
    name = p.name.lower()
    return bool(
        re.match(
            r"^(?:test_.*|.*(?:_test|_tests|_spec|\.(?:test|spec))\.[^./]+)$", name
        )
    )
