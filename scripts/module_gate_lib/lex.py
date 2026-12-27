"""文件扫描、Cargo 包名解析与 Rust/SQL 词法注释/字符串掩码原语。"""

from __future__ import annotations

import re
from pathlib import Path

IGNORE_DIRS = {
    ".git",
    ".tmp",
    "target",
    "node_modules",
    "dist",
    "build",
    "__pycache__",
    ".vite",
    ".nuxt",
    ".output",
}

SCAN_EXTS = {".rs", ".ts", ".tsx", ".vue", ".js", ".jsx"}

RUST_CHAR_LITERAL_RE = re.compile(
    r"'(?:\\(?:x[0-9a-fA-F]{2}|u\{[0-9a-fA-F_]+\}|.)|[^'\\\n])'"
)
CARGO_PKG_NAME_RE = re.compile(r'^\s*name\s*=\s*"([^"]+)"')


def should_skip_dir(name: str) -> bool:
    return name in IGNORE_DIRS


def is_test_file(rel: Path) -> bool:
    parts = {p.lower() for p in rel.parts}
    if "tests" in parts or "test" in parts or "__tests__" in parts:
        return True
    name = rel.name.lower()
    return name == "mock.rs" or name.endswith(
        ("_test.rs", ".spec.ts", ".test.ts", ".spec.js", ".test.js")
    )


def iter_files(
    root: Path, *, exts: set[str], include_tests: bool = False
) -> list[Path]:
    if not root.exists():
        return []
    out: list[Path] = []
    for path in sorted(root.rglob("*")):
        if not path.is_file():
            continue
        rel = path.relative_to(root)
        if any(should_skip_dir(p) for p in rel.parts[:-1]):
            continue
        if path.suffix.lower() not in exts:
            continue
        if not include_tests and is_test_file(rel):
            continue
        out.append(path)
    return out


def read_cargo_package_name(cargo_toml: Path) -> str | None:
    """只读取 Cargo.toml 中 [package] 节的 name，避免被依赖段干扰。"""
    in_package = False
    for raw_line in cargo_toml.read_text(
        encoding="utf-8", errors="ignore"
    ).splitlines():
        line = raw_line.split("#", 1)[0].strip()
        if not line:
            continue
        if line.startswith("[") and line.endswith("]"):
            in_package = line == "[package]"
            continue
        if in_package:
            match = CARGO_PKG_NAME_RE.match(line)
            if match:
                return match.group(1)
    return None


def rust_raw_string_end(text: str, start: int) -> int:
    """若 text[start:] 为 Rust 原始字符串（r/br/cr + #*"..."#*），返回结束后的下标，否则返回 -1。"""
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
    hashes = 0
    while j < n and text[j] == "#":
        hashes += 1
        j += 1
    if j >= n or text[j] != '"':
        return -1
    end_seq = '"' + ("#" * hashes)
    end_idx = text.find(end_seq, j + 1)
    return n if end_idx == -1 else end_idx + len(end_seq)


def rust_char_literal_end(text: str, start: int) -> int:
    """若 text[start:] 为 Rust 字符字面量（如 '\"'、'\\''），返回结束后的下标，否则返回 -1。"""
    m = RUST_CHAR_LITERAL_RE.match(text, start)
    return m.end() if m else -1


def strip_rust_comments(text: str) -> str:
    """移除 Rust 行注释与嵌套块注释，保留换行符、字符字面量及字符串字面量（含 r#\"...\"#）。"""
    out: list[str] = []
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        nxt = text[i + 1] if i + 1 < n else ""
        if ch == "/" and nxt == "/":
            out.append("  ")
            i += 2
            while i < n and text[i] != "\n":
                out.append(" ")
                i += 1
            continue
        if ch == "/" and nxt == "*":
            depth = 1
            out.append("  ")
            i += 2
            while i < n and depth > 0:
                if text[i] == "/" and i + 1 < n and text[i + 1] == "*":
                    depth += 1
                    out.append("  ")
                    i += 2
                elif text[i] == "*" and i + 1 < n and text[i + 1] == "/":
                    depth -= 1
                    out.append("  ")
                    i += 2
                else:
                    out.append("\n" if text[i] == "\n" else " ")
                    i += 1
            continue
        raw_end = rust_raw_string_end(text, i)
        if raw_end != -1:
            out.append(text[i:raw_end])
            i = raw_end
            continue
        if ch == "'":
            char_end = rust_char_literal_end(text, i)
            if char_end != -1:
                out.append(text[i:char_end])
                i = char_end
                continue
        if ch == '"':
            out.append(ch)
            i += 1
            while i < n:
                c = text[i]
                out.append(c)
                i += 1
                if c == "\\" and i < n:
                    out.append(text[i])
                    i += 1
                elif c == '"':
                    break
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def strip_sql_comments(text: str) -> str:
    """移除 SQL 行注释（--）与块注释（/* ... */），保留单引号字符串与换行符。"""
    out: list[str] = []
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        nxt = text[i + 1] if i + 1 < n else ""
        if ch == "-" and nxt == "-":
            out.append("  ")
            i += 2
            while i < n and text[i] != "\n":
                out.append(" ")
                i += 1
            continue
        if ch == "/" and nxt == "*":
            depth = 1
            out.append("  ")
            i += 2
            while i < n and depth > 0:
                if text[i] == "/" and i + 1 < n and text[i + 1] == "*":
                    depth += 1
                    out.append("  ")
                    i += 2
                elif text[i] == "*" and i + 1 < n and text[i + 1] == "/":
                    depth -= 1
                    out.append("  ")
                    i += 2
                else:
                    out.append("\n" if text[i] == "\n" else " ")
                    i += 1
            continue
        if ch == "'":
            out.append(ch)
            i += 1
            while i < n:
                out.append(text[i])
                if text[i] == "'":
                    if i + 1 < n and text[i + 1] == "'":
                        out.append(text[i + 1])
                        i += 2
                        continue
                    i += 1
                    break
                i += 1
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def mask_rust_strings(clean_text: str) -> str:
    """将去注释后的 Rust 字符串与字符字面量替换为等长空格（保留换行符），使索引与原文一一对应。"""
    out: list[str] = []
    i = 0
    n = len(clean_text)
    while i < n:
        raw_end = rust_raw_string_end(clean_text, i)
        if raw_end != -1:
            out.append(
                "".join("\n" if c == "\n" else " " for c in clean_text[i:raw_end])
            )
            i = raw_end
            continue
        if clean_text[i] == "'":
            char_end = rust_char_literal_end(clean_text, i)
            if char_end != -1:
                out.append(" " * (char_end - i))
                i = char_end
                continue
        if clean_text[i] == '"':
            out.append(" ")
            i += 1
            while i < n:
                c = clean_text[i]
                if c == "\\" and i + 1 < n:
                    out.append(" \n" if clean_text[i + 1] == "\n" else "  ")
                    i += 2
                elif c == '"':
                    out.append(" ")
                    i += 1
                    break
                else:
                    out.append("\n" if c == "\n" else " ")
                    i += 1
            continue
        out.append(clean_text[i])
        i += 1
    return "".join(out)


def strip_rust_comments_and_strings(text: str) -> str:
    """移除 Rust 注释、字符串与字符字面量内容，保留换行符以维持行号。"""
    return mask_rust_strings(strip_rust_comments(text))


def find_matching_delim(masked: str, open_idx: int, open_ch: str, close_ch: str) -> int:
    """在已等长屏蔽注释与字符串的文本上定位成对分隔符闭合位置。"""
    depth = 0
    for i in range(open_idx, len(masked)):
        ch = masked[i]
        if ch == open_ch:
            depth += 1
        elif ch == close_ch:
            depth -= 1
            if depth == 0:
                return i
    return -1


def split_top_level_args(
    clean: str, masked: str, open_paren: int
) -> tuple[list[tuple[str, str]], int]:
    """按顶层逗号切分参数，返回每项的 (去注释原文切片, 等长去字符串切片) 与闭合括号位置。"""
    close_paren = find_matching_delim(masked, open_paren, "(", ")")
    if close_paren == -1:
        return [], -1
    args: list[tuple[str, str]] = []
    seg_start = open_paren + 1
    depth_paren = depth_brack = depth_brace = 0
    for i in range(open_paren + 1, close_paren):
        ch = masked[i]
        if ch == "(":
            depth_paren += 1
        elif ch == ")":
            depth_paren -= 1
        elif ch == "[":
            depth_brack += 1
        elif ch == "]":
            depth_brack -= 1
        elif ch == "{":
            depth_brace += 1
        elif ch == "}":
            depth_brace -= 1
        elif ch == "," and depth_paren == 0 and depth_brack == 0 and depth_brace == 0:
            args.append((clean[seg_start:i], masked[seg_start:i]))
            seg_start = i + 1
    tail_clean = clean[seg_start:close_paren]
    if tail_clean.strip():
        args.append((tail_clean, masked[seg_start:close_paren]))
    return args, close_paren
