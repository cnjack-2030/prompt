#!/usr/bin/env python3
"""Rust/Axum + 固定文档目录结构（docs/requirements、docs/design）零配置专项交付门禁（只读，零第三方依赖）。

全部事实直接取自仓库文档、contracts/openapi.json、Cargo.toml 与源码本身，不维护任何镜像配置文件。

检查维度：
0. 需求与设计双基线：扫描 docs/requirements/ 与 docs/design/，统计验收 ID 并追踪双向链接/词干覆盖与测试存在性
1. 路由对账：读取 contracts/openapi.json 并合并解析 Axum .route() / .route_service() / .nest()，
   自动推导版本化 API 前缀并与 docs/design/ 路由逐条核对
2. 数据表对账：docs/design/ 中的 CREATE TABLE / REFERENCES / 数据模型标题 vs src/ 去注释后的 .sql/.rs 迁移建表
3. 组合根可达性：从 src/server/app/src/ 生产源码出发对 src/server/crates/**/Cargo.toml 做引用传递闭包（BFS），
   精准识别未挂载 crate 与含 HTTP 但 0 async fn 的同步壳
4. 反骨架与质量扫描：剔除 Rust 注释后的 todo!()、unimplemented!()、panic!("not implemented")、空 handler，
   以及生产代码 MOCK、Scaffold

退出码：
- full_module 模式：存在任一阻断项返回 1 并标记 MISSING_IMPL。
- skeleton / vertical_slice 模式：首行打印交付层级标签并如实披露真实完成率，返回 0。
- 参数或路径非法：返回 2。
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import unquote

TIERS = ("skeleton", "vertical_slice", "full_module")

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

BRACE_ENUM_RE = re.compile(r"\{([a-zA-Z0-9_.-]+(?:,[a-zA-Z0-9_.-]+)+)\}")
VERSIONED_PREFIX_RE = re.compile(r"^(/(?:[a-z][a-z0-9_-]*/)?v\d+)(?:/|$)")
AUTO_DOC_PREFIX_RE = re.compile(
    r"(?<![a-zA-Z0-9_.:/-])(/(?:api|app|admin|callbacks|internal|public|web)/v\d+|/v\d+)(?:/|\*)"
)
RUST_CHAR_LITERAL_RE = re.compile(
    r"'(?:\\(?:x[0-9a-fA-F]{2}|u\{[0-9a-fA-F_]+\}|.)|[^'\\\n])'"
)
CREATE_TABLE_RE = re.compile(
    r"\bCREATE\s+TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?(?:[a-zA-Z_][a-zA-Z0-9_]*\.)?\"?([a-zA-Z_][a-zA-Z0-9_]*)\"?",
    re.IGNORECASE,
)
DOC_EXTRA_TABLE_RE = re.compile(
    r"(?:\bREFERENCES\s+([a-z][a-z0-9_]{2,})\s*\(|数据模型[（(]\s*`([a-z][a-z0-9_]{2,})`)",
)
REQ_ID_RE = re.compile(r"\b([A-Z]{2,6}(?:-[A-Z]{2,6})?-\d{2,3}|R\d{1,3})\b")
NON_REQ_ID_PREFIXES = {
    "HTTP-",
    "UTF-",
    "SHA-",
    "AES-",
    "TLS-",
    "ISO-",
    "RFC-",
    "CSS-",
    "PNG-",
    "JPG-",
    "MP-",
    "SQL-",
    "AVX-",
    "SSE-",
    "ERC-",
    "BIP-",
}
MD_LINK_RE = re.compile(r"\[[^\]]*\]\(([^)#\s]+)")
ASYNC_FN_RE = re.compile(r"\basync\s+fn\b")
EMPTY_HANDLER_RE = re.compile(
    r"(?:pub(?:\([^)]*\))?\s+)?(?:async\s+)?fn\s+[a-zA-Z_][a-zA-Z0-9_]*\s*(?:<[^>{}]*>)?\s*\([^)]*\)[^{]*\{\s*(?:Ok\(\(\)\)|todo!\([^)]*\)|unimplemented!\([^)]*\))?\s*\}",
    re.MULTILINE,
)
RUST_FN_HEADER_RE = re.compile(
    r"\b(?:pub(?:\([^)]*\))?\s+)?(?:async\s+)?fn\s+([a-zA-Z_][a-zA-Z0-9_]*)\s*(?:<[^>{}]*>)?\s*\("
)
ROUTER_CALL_RE = re.compile(r"\.\s*(route_service|route|nest)\s*\(")
CALL_IDENT_RE = re.compile(r"\b([a-zA-Z_][a-zA-Z0-9_]*)\s*\(")
STRING_LITERAL_RE = re.compile(r'^\s*"((?:[^"\\]|\\.)*)"\s*$', re.DOTALL)
CARGO_PKG_NAME_RE = re.compile(r'^\s*name\s*=\s*"([^"]+)"')

NO_STRING_MACRO_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("todo!()", re.compile(r"\btodo!\s*\(")),
    ("unimplemented!()", re.compile(r"\bunimplemented!\s*\(")),
)
NO_COMMENT_MACRO_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "panic_not_implemented",
        re.compile(r'panic!\s*\(\s*"[^"]*not implemented', re.IGNORECASE),
    ),
)
TEXT_PLACEHOLDER_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("MOCK", re.compile(r"\bMOCK\b")),
    ("Scaffold", re.compile(r"\bscaffold\b", re.IGNORECASE)),
)
ANTIPATTERN_NAMES: tuple[str, ...] = tuple(
    name
    for name, _ in (
        *NO_STRING_MACRO_PATTERNS,
        *NO_COMMENT_MACRO_PATTERNS,
        *TEXT_PLACEHOLDER_PATTERNS,
    )
)


@dataclass
class CrateStatus:
    name: str
    package: str
    crate_path: str
    wired: bool
    has_http: bool
    has_migrations: bool
    has_tests: bool
    async_fn_count: int
    is_sync_shell: bool


@dataclass
class RequirementCoverage:
    req_doc: str
    title: str
    req_ids: list[str]
    design_docs: list[str]
    test_state: str  # HAS_TESTS | MISSING_TESTS
    status: str  # COVERED | REQ_GAP
    gap_reason: str | None = None


@dataclass
class GateReport:
    tier: str
    status: str  # PASS | MISSING_IMPL | INCOMPLETE_OK
    module_filter: str | None
    repo: str
    docs: str
    reqs_dir: str | None
    requirements: dict[str, Any] = field(default_factory=dict)
    routes: dict[str, Any] = field(default_factory=dict)
    tables: dict[str, Any] = field(default_factory=dict)
    bootstrap: dict[str, Any] = field(default_factory=dict)
    quality: dict[str, Any] = field(default_factory=dict)
    blockers: list[str] = field(default_factory=list)


def _should_skip_dir(name: str) -> bool:
    return name in IGNORE_DIRS


def _is_test_file(rel: Path) -> bool:
    parts = {p.lower() for p in rel.parts}
    if "tests" in parts or "test" in parts or "__tests__" in parts:
        return True
    name = rel.name.lower()
    return name == "mock.rs" or name.endswith(
        ("_test.rs", ".spec.ts", ".test.ts", ".spec.js", ".test.js")
    )


def _iter_files(
    root: Path, *, exts: set[str], include_tests: bool = False
) -> list[Path]:
    if not root.exists():
        return []
    out: list[Path] = []
    for path in sorted(root.rglob("*")):
        if not path.is_file():
            continue
        rel = path.relative_to(root)
        if any(_should_skip_dir(p) for p in rel.parts[:-1]):
            continue
        if path.suffix.lower() not in exts:
            continue
        if not include_tests and _is_test_file(rel):
            continue
        out.append(path)
    return out


def _read_cargo_package_name(cargo_toml: Path) -> str | None:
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


def _expand_braces(raw: str) -> list[str]:
    match = BRACE_ENUM_RE.search(raw)
    if not match:
        return [raw]
    prefix = raw[: match.start()]
    suffix = raw[match.end() :]
    expanded: list[str] = []
    for option in match.group(1).split(","):
        expanded.extend(_expand_braces(f"{prefix}{option}{suffix}"))
    return expanded


def _normalize_route(raw: str) -> str:
    route = raw.strip().rstrip(".,;:)`'\"|】）")
    # Markdown 粗体闭合符 ** 不是合法路由通配符
    if route.endswith("**"):
        route = route.rstrip("*")
    if route.endswith("/") and len(route) > 1:
        route = route[:-1]
    route = re.sub(r"\{[^}/]+\}", "{}", route)
    route = re.sub(r":[a-zA-Z_][a-zA-Z0-9_]*", "{}", route)
    return route


def _join_route(prefix: str, child: str) -> str:
    left = prefix.strip()
    right = child.strip()
    if not left or left == "/":
        return right or "/"
    if not right or right == "/":
        return left.rstrip("/") or "/"
    return f"{left.rstrip('/')}/{right.lstrip('/')}"


def _route_has_prefix(route: str, prefix: str) -> bool:
    norm_prefix = prefix.rstrip("/")
    return route == norm_prefix or route.startswith(
        (norm_prefix + "/", norm_prefix + "*")
    )


def _matches_any_prefix(route: str, prefixes: tuple[str, ...]) -> bool:
    return any(_route_has_prefix(route, p) for p in prefixes)


def _rust_raw_string_end(text: str, start: int) -> int:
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


def _rust_char_literal_end(text: str, start: int) -> int:
    """若 text[start:] 为 Rust 字符字面量（如 '\"'、'\\''），返回结束后的下标，否则返回 -1。"""
    m = RUST_CHAR_LITERAL_RE.match(text, start)
    return m.end() if m else -1


def _strip_rust_comments(text: str) -> str:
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
        raw_end = _rust_raw_string_end(text, i)
        if raw_end != -1:
            out.append(text[i:raw_end])
            i = raw_end
            continue
        if ch == "'":
            char_end = _rust_char_literal_end(text, i)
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


def _strip_sql_comments(text: str) -> str:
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


def _mask_rust_strings(clean_text: str) -> str:
    """将去注释后的 Rust 字符串与字符字面量替换为等长空格（保留换行符），使索引与原文一一对应。"""
    out: list[str] = []
    i = 0
    n = len(clean_text)
    while i < n:
        raw_end = _rust_raw_string_end(clean_text, i)
        if raw_end != -1:
            out.append(
                "".join("\n" if c == "\n" else " " for c in clean_text[i:raw_end])
            )
            i = raw_end
            continue
        if clean_text[i] == "'":
            char_end = _rust_char_literal_end(clean_text, i)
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


def _strip_rust_comments_and_strings(text: str) -> str:
    """移除 Rust 注释、字符串与字符字面量内容，保留换行符以维持行号。"""
    return _mask_rust_strings(_strip_rust_comments(text))


def _find_matching_delim(
    masked: str, open_idx: int, open_ch: str, close_ch: str
) -> int:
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


def _split_top_level_args(
    clean: str, masked: str, open_paren: int
) -> tuple[list[tuple[str, str]], int]:
    """按顶层逗号切分参数，返回每项的 (去注释原文切片, 等长去字符串切片) 与闭合括号位置。"""
    close_paren = _find_matching_delim(masked, open_paren, "(", ")")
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


def _extract_fn_spans(
    clean_src: str, masked_src: str
) -> dict[str, tuple[int, int, str, str]]:
    spans: dict[str, tuple[int, int, str, str]] = {}
    for m in RUST_FN_HEADER_RE.finditer(masked_src):
        fn_name = m.group(1)
        param_close = _find_matching_delim(masked_src, m.end() - 1, "(", ")")
        if param_close == -1:
            continue
        brace_open = masked_src.find("{", param_close + 1)
        semi = masked_src.find(";", param_close + 1)
        if brace_open == -1 or (semi != -1 and semi < brace_open):
            continue
        brace_close = _find_matching_delim(masked_src, brace_open, "{", "}")
        if brace_close == -1:
            continue
        spans[fn_name] = (
            brace_open + 1,
            brace_close,
            clean_src[brace_open + 1 : brace_close],
            masked_src[brace_open + 1 : brace_close],
        )
    return spans


def _extract_string_literal(arg: str) -> str | None:
    m = STRING_LITERAL_RE.match(arg)
    return m.group(1) if m else None


def _extract_routes_from_expr(
    expr_clean: str,
    expr_masked: str,
    fn_bodies: dict[str, tuple[str, str]],
    prefix: str = "",
    visited_fns: frozenset[str] = frozenset(),
    consumed_fns: set[str] | None = None,
) -> set[str]:
    """解析 Axum .route() / .route_service() / .nest()（在去字符串视图定位调用，防字面量误匹配）。"""
    routes: set[str] = set()
    own_masked_segments: list[str] = []
    pos = 0
    while True:
        match = ROUTER_CALL_RE.search(expr_masked, pos)
        if not match:
            own_masked_segments.append(expr_masked[pos:])
            break
        own_masked_segments.append(expr_masked[pos : match.start()])
        kind = match.group(1)
        open_paren = match.end() - 1
        args, close_paren = _split_top_level_args(expr_clean, expr_masked, open_paren)
        if close_paren == -1:
            own_masked_segments.append(expr_masked[match.start() :])
            break
        if kind in ("route", "route_service") and args:
            lit = _extract_string_literal(args[0][0])
            if lit is not None:
                joined = _normalize_route(_join_route(prefix, lit))
                if joined.startswith("/"):
                    routes.add(joined)
        elif kind == "nest" and len(args) >= 2:
            sub_prefix = _extract_string_literal(args[0][0])
            if sub_prefix is not None:
                next_prefix = _join_route(prefix, sub_prefix)
                routes.update(
                    _extract_routes_from_expr(
                        args[1][0],
                        args[1][1],
                        fn_bodies,
                        next_prefix,
                        visited_fns,
                        consumed_fns,
                    )
                )
        pos = close_paren + 1

    if prefix:
        own_masked = "".join(own_masked_segments)
        for call in CALL_IDENT_RE.finditer(own_masked):
            fn_name = call.group(1)
            if fn_name in fn_bodies and fn_name not in visited_fns:
                if consumed_fns is not None:
                    consumed_fns.add(fn_name)
                body_clean, body_masked = fn_bodies[fn_name]
                routes.update(
                    _extract_routes_from_expr(
                        body_clean,
                        body_masked,
                        fn_bodies,
                        prefix,
                        visited_fns | {fn_name},
                        consumed_fns,
                    )
                )
    return routes


def _extract_file_axum_routes(
    clean_text: str, masked_text: str | None = None
) -> set[str]:
    masked = _mask_rust_strings(clean_text) if masked_text is None else masked_text
    fn_spans = _extract_fn_spans(clean_text, masked)
    fn_bodies = {
        name: (body_clean, body_masked)
        for name, (_, _, body_clean, body_masked) in fn_spans.items()
    }
    consumed_fns: set[str] = set()
    routes = _extract_routes_from_expr(
        clean_text, masked, fn_bodies, consumed_fns=consumed_fns
    )
    if not consumed_fns:
        return routes
    # 已被 .nest() 消费的子路由函数不再以空前缀重复提取其内部相对路径
    clean_chars = list(clean_text)
    masked_chars = list(masked)
    for fn_name in consumed_fns:
        start, end, _, _ = fn_spans[fn_name]
        for idx in range(start, end):
            if clean_chars[idx] != "\n":
                clean_chars[idx] = " "
                masked_chars[idx] = " "
    return _extract_routes_from_expr(
        "".join(clean_chars), "".join(masked_chars), fn_bodies
    )


def extract_openapi_routes(repo: Path) -> tuple[set[str], bool]:
    oa_path = repo / "contracts" / "openapi.json"
    if not oa_path.is_file():
        return set(), False
    try:
        data = json.loads(oa_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return set(), False
    raw_paths = data.get("paths")
    if not isinstance(raw_paths, dict):
        return set(), False
    routes = {
        _normalize_route(k)
        for k in raw_paths
        if isinstance(k, str) and k.startswith("/")
    }
    return routes, True


def discover_route_prefixes(
    docs_dir: Path,
    openapi_routes: set[str],
    axum_routes: set[str],
) -> tuple[str, ...]:
    found: set[str] = set()
    for route in openapi_routes | axum_routes:
        m = VERSIONED_PREFIX_RE.match(route)
        if m:
            found.add(m.group(1))
    # 始终合并文档中声明的独立根路径版本前缀，避免文档新规划前缀被已实现前缀掩盖
    for md in _iter_files(docs_dir, exts={".md"}, include_tests=True):
        text = md.read_text(encoding="utf-8", errors="ignore")
        for m in AUTO_DOC_PREFIX_RE.finditer(text):
            found.add(m.group(1))
    return tuple(sorted(found)) if found else ("/api/v1",)


def _build_doc_route_regex(prefixes: tuple[str, ...]) -> re.Pattern[str]:
    ordered = sorted(prefixes, key=len, reverse=True)
    alt = "|".join(re.escape(p.rstrip("/")) for p in ordered)
    return re.compile(
        rf"(?<![a-zA-Z0-9_.:/-])((?:{alt})/(?:\{{[a-zA-Z0-9_,.-]+\}}|[a-zA-Z0-9_.:/*-])*)"
    )


def _strip_italic_closing_star(line: str, match_start: int, raw: str) -> str:
    """区分 Markdown 斜体闭合符（如 *GET /api/v1/users*）与真实前缀通配（/api/v1/foo*）。"""
    if not raw.endswith("*") or raw.endswith(("/*", "**")):
        return raw
    before = re.sub(r"`[^`]*`", "", line[:match_start])
    singles = before.replace("**", "").count("*")
    return raw[:-1] if singles % 2 == 1 else raw


def extract_doc_routes(
    docs_dir: Path,
    prefixes: tuple[str, ...],
) -> tuple[set[str], set[str]]:
    concrete: set[str] = set()
    wildcards: set[str] = set()
    route_re = _build_doc_route_regex(prefixes)
    prefix_set = {p.rstrip("/") for p in prefixes}
    for md in _iter_files(docs_dir, exts={".md"}, include_tests=True):
        text = md.read_text(encoding="utf-8", errors="ignore")
        for line in text.splitlines():
            for match in route_re.finditer(line):
                cleaned = _strip_italic_closing_star(
                    line, match.start(), match.group(1)
                )
                for expanded in _expand_braces(cleaned):
                    norm = _normalize_route(expanded)
                    if (
                        not norm
                        or norm in prefix_set
                        or norm.count("{") != norm.count("}")
                    ):
                        continue
                    if "*" in norm:
                        wildcards.add(norm)
                    else:
                        concrete.add(norm)
    return concrete, wildcards


def extract_axum_routes(
    repo: Path, scan_root: Path | None = None
) -> tuple[set[str], list[str]]:
    routes: set[str] = set()
    empty_handlers: list[str] = []
    if scan_root is None:
        src_root = repo / "src" / "server"
        if not src_root.exists():
            src_root = repo / "src"
    else:
        src_root = scan_root
    for rs in _iter_files(src_root, exts={".rs"}, include_tests=False):
        rel_str = str(rs.relative_to(repo))
        raw_text = rs.read_text(encoding="utf-8", errors="ignore")
        clean_text = _strip_rust_comments(raw_text)
        masked_text = _mask_rust_strings(clean_text)
        routes.update(_extract_file_axum_routes(clean_text, masked_text))
        if any(k in rs.name.lower() for k in ("http", "route", "handler")):
            for m in EMPTY_HANDLER_RE.finditer(masked_text):
                line_no = masked_text.count("\n", 0, m.start()) + 1
                empty_handlers.append(f"{rel_str}:{line_no}")
    return routes, empty_handlers


def _wildcard_to_regex(doc_route: str) -> re.Pattern[str]:
    pattern = doc_route
    has_trailing_slash_star = pattern.endswith("/*")
    if has_trailing_slash_star:
        pattern = pattern[:-2]
    tokens = re.split(r"(\{\}|\*)", pattern)
    parts: list[str] = []
    for tok in tokens:
        if tok == "{}":
            parts.append(r"[^/]+")
        elif tok == "*":
            parts.append(r".*")
        elif tok:
            parts.append(re.escape(tok))
    if has_trailing_slash_star:
        parts.append(r"(?:/.*)?")
    return re.compile("^" + "".join(parts) + "$")


def _concrete_route_matches(doc_route: str, code_route: str) -> bool:
    if doc_route == code_route:
        return True
    doc_segs = doc_route.split("/")
    code_segs = code_route.split("/")
    if len(doc_segs) != len(code_segs):
        return False
    for d_seg, c_seg in zip(doc_segs, code_segs, strict=True):
        if d_seg == c_seg:
            continue
        # Axum 0.8 仅支持整段路径参数捕获（如 {statement_file} 承接文档中的 {statement_id}.xlsx）
        if c_seg == "{}" and d_seg.startswith("{}."):
            continue
        return False
    return True


def _route_is_covered(doc_route: str, code_routes: set[str]) -> bool:
    if "*" in doc_route:
        regex = _wildcard_to_regex(doc_route)
        return any(regex.fullmatch(cr) is not None for cr in code_routes)
    if doc_route in code_routes:
        return True
    return any(_concrete_route_matches(doc_route, cr) for cr in code_routes)


def extract_doc_tables(docs_dir: Path) -> set[str]:
    tables: set[str] = set()
    for md in _iter_files(docs_dir, exts={".md"}, include_tests=True):
        text = md.read_text(encoding="utf-8", errors="ignore")
        candidates = [m.group(1).lower() for m in CREATE_TABLE_RE.finditer(text)]
        for m in DOC_EXTRA_TABLE_RE.finditer(text):
            tbl = (m.group(1) or m.group(2) or "").lower()
            if tbl and "_" in tbl:
                candidates.append(tbl)
        for tbl in candidates:
            if tbl in {"table", "if", "not", "exists", "name", "tbl"} or len(tbl) < 3:
                continue
            tables.add(tbl)
    return tables


def extract_code_tables(repo: Path, scan_root: Path | None = None) -> set[str]:
    tables: set[str] = set()
    src_root = scan_root if scan_root is not None else repo / "src"
    if not src_root.exists():
        return tables
    for f in _iter_files(src_root, exts={".sql", ".rs"}, include_tests=False):
        rel_lower = f.relative_to(repo).as_posix().lower()
        if f.suffix.lower() == ".rs" and not any(
            k in rel_lower for k in ("migrat", "schema", "ddl", "db")
        ):
            continue
        raw = f.read_text(encoding="utf-8", errors="ignore")
        text = (
            _strip_rust_comments(raw)
            if f.suffix.lower() == ".rs"
            else _strip_sql_comments(raw)
        )
        for m in CREATE_TABLE_RE.finditer(text):
            tbl = m.group(1).lower()
            if tbl in {"table", "if", "not", "exists"} or len(tbl) < 3:
                continue
            tables.add(tbl)
    return tables


def _disabled_bootstrap() -> dict[str, Any]:
    return {
        "enabled": False,
        "total_crates": 0,
        "wired_count": 0,
        "unwired": [],
        "sync_shells": [],
        "modules": [],
    }


def _disabled_requirements() -> dict[str, Any]:
    return {
        "enabled": False,
        "reqs_dir": None,
        "total_docs": 0,
        "total_req_ids": 0,
        "covered_docs": 0,
        "gap_docs": 0,
        "items": [],
        "req_gaps": [],
    }


def _resolve_md_link(base_file: Path, raw_target: str) -> Path | None:
    target = unquote(raw_target.split("?", 1)[0]).strip()
    if (
        not target
        or "\0" in target
        or target.lower().startswith(("http://", "https://", "mailto:", "tel:"))
    ):
        return None
    try:
        return (base_file.parent / target).resolve()
    except (OSError, ValueError):
        return None


def _rust_refs_crate(code_no_str: str, ident: str) -> bool:
    """仅匹配 Rust 真实 crate 路径/导入引用（ident:: 或 use/extern crate ident），排除局部变量与字符串。"""
    esc = re.escape(ident)
    return bool(
        re.search(
            rf"(?:\b(?:use|extern\s+crate)\s+(?:::)?{esc}\b(?:\s*::|\s*;|\s+as\b)|\b{esc}\s*::)",
            code_no_str,
        )
    )


def _read_prod_rust(src_dir: Path) -> str:
    if not src_dir.is_dir():
        return ""
    return "\n".join(
        _strip_rust_comments_and_strings(p.read_text(encoding="utf-8", errors="ignore"))
        for p in _iter_files(src_dir, exts={".rs"}, include_tests=False)
    )


def _inspect_crate(crate_dir: Path) -> tuple[bool, bool, bool, int, str]:
    crate_src = crate_dir / "src"
    rs_files = _iter_files(crate_src, exts={".rs"}, include_tests=False)
    all_rs_files = _iter_files(crate_src, exts={".rs"}, include_tests=True)
    sql_files = _iter_files(crate_src, exts={".sql"}, include_tests=False)
    has_http = any(
        "http" in f.name.lower() or "route" in f.name.lower() for f in rs_files
    )
    has_migrations = bool(sql_files) or any(
        "migrat" in f.name.lower() or "schema" in f.name.lower() for f in rs_files
    )
    has_tests = (
        any(_is_test_file(f.relative_to(crate_dir)) for f in all_rs_files)
        or (crate_dir / "tests").is_dir()
    )
    prod_code = _read_prod_rust(crate_src)
    async_count = len(ASYNC_FN_RE.findall(prod_code))
    return has_http, has_migrations, has_tests, async_count, prod_code


def _crate_matches_filter(crate_dir: Path, package: str, module_filter: str) -> bool:
    key = module_filter.lower().strip()
    candidates = {
        crate_dir.name.lower(),
        package.lower(),
        package.lower().replace("_", "-"),
    }
    return key in candidates


def check_bootstrap_wiring(repo: Path, module_filter: str | None) -> dict[str, Any]:
    """从 src/server/app/src/ 生产源码出发做 workspace crate 引用传递闭包（BFS），零配置识别挂载状态。"""
    app_src = repo / "src" / "server" / "app" / "src"
    crates_root = repo / "src" / "server" / "crates"
    if not app_src.is_dir() or not crates_root.is_dir():
        return _disabled_bootstrap()

    # 收集所有 workspace crate 的真实包名与生产源码
    crate_entries: list[tuple[str, str, Path, bool, bool, bool, int, str]] = []
    code_by_ident: dict[str, str] = {}
    for cargo_toml in sorted(crates_root.rglob("Cargo.toml")):
        crate_dir = cargo_toml.parent
        package = _read_cargo_package_name(cargo_toml)
        if not package:
            continue
        ident = package.replace("-", "_")
        has_http, has_mig, has_tests, async_cnt, prod_code = _inspect_crate(crate_dir)
        crate_entries.append(
            (
                ident,
                package,
                crate_dir,
                has_http,
                has_mig,
                has_tests,
                async_cnt,
                prod_code,
            )
        )
        code_by_ident[ident] = prod_code

    app_code = _read_prod_rust(app_src)
    reachable: set[str] = set()
    queue = [ident for ident in code_by_ident if _rust_refs_crate(app_code, ident)]
    while queue:
        cur = queue.pop()
        if cur in reachable:
            continue
        reachable.add(cur)
        code = code_by_ident[cur]
        for nxt in code_by_ident:
            if nxt not in reachable and _rust_refs_crate(code, nxt):
                queue.append(nxt)

    modules: list[CrateStatus] = []
    for (
        ident,
        package,
        crate_dir,
        has_http,
        has_mig,
        has_tests,
        async_cnt,
        _,
    ) in crate_entries:
        if module_filter and not _crate_matches_filter(
            crate_dir, package, module_filter
        ):
            continue
        wired = ident in reachable
        is_sync_shell = has_http and async_cnt == 0
        modules.append(
            CrateStatus(
                name=crate_dir.name,
                package=package,
                crate_path=str(crate_dir.relative_to(repo)),
                wired=wired,
                has_http=has_http,
                has_migrations=has_mig,
                has_tests=has_tests,
                async_fn_count=async_cnt,
                is_sync_shell=is_sync_shell,
            )
        )

    unwired = [m.name for m in modules if not m.wired]
    sync_shells = [m.name for m in modules if m.is_sync_shell]
    return {
        "enabled": True,
        "total_crates": len(modules),
        "wired_count": len(modules) - len(unwired),
        "unwired": unwired,
        "sync_shells": sync_shells,
        "modules": [asdict(m) for m in modules],
    }


def scan_antipatterns(repo: Path, scan_root: Path | None = None) -> dict[str, Any]:
    if scan_root is None:
        src_root = repo / "src"
        if not src_root.exists():
            src_root = repo
    else:
        src_root = scan_root
    counts: dict[str, int] = {name: 0 for name in ANTIPATTERN_NAMES}
    hits: dict[str, list[dict[str, Any]]] = {name: [] for name in ANTIPATTERN_NAMES}

    for f in _iter_files(src_root, exts=SCAN_EXTS, include_tests=False):
        rel_str = str(f.relative_to(repo))
        raw_text = f.read_text(encoding="utf-8", errors="ignore")
        is_rs = f.suffix.lower() == ".rs"
        no_comment_text = _strip_rust_comments(raw_text) if is_rs else raw_text
        no_string_text = (
            _mask_rust_strings(no_comment_text) if is_rs else raw_text
        )
        raw_lines = raw_text.split("\n")
        no_comment_lines = no_comment_text.split("\n")
        no_string_lines = no_string_text.split("\n")
        for idx, (raw_line, no_cmt_line, no_str_line) in enumerate(
            zip(raw_lines, no_comment_lines, no_string_lines, strict=True), start=1
        ):
            for name, regex in NO_STRING_MACRO_PATTERNS:
                if regex.search(no_str_line):
                    counts[name] += 1
                    hits[name].append(
                        {
                            "path": rel_str,
                            "line": idx,
                            "snippet": raw_line.strip()[:120],
                        }
                    )
            for name, regex in NO_COMMENT_MACRO_PATTERNS:
                if regex.search(no_cmt_line):
                    counts[name] += 1
                    hits[name].append(
                        {
                            "path": rel_str,
                            "line": idx,
                            "snippet": raw_line.strip()[:120],
                        }
                    )
            for name, regex in TEXT_PLACEHOLDER_PATTERNS:
                if regex.search(raw_line):
                    counts[name] += 1
                    hits[name].append(
                        {
                            "path": rel_str,
                            "line": idx,
                            "snippet": raw_line.strip()[:120],
                        }
                    )

    scaffold_files = sorted({h["path"] for h in hits["Scaffold"]})
    return {
        "counts": counts,
        "scaffold_file_count": len(scaffold_files),
        "scaffold_files": scaffold_files,
        "samples": {k: v[:15] for k, v in hits.items() if v},
    }


def _extract_req_ids(text: str) -> list[str]:
    found: list[str] = []
    seen: set[str] = set()
    for m in REQ_ID_RE.finditer(text):
        token = m.group(1)
        if any(token.startswith(p) for p in NON_REQ_ID_PREFIXES):
            continue
        if token not in seen:
            seen.add(token)
            found.append(token)
    return found


def _extract_title(text: str, fallback: str) -> str:
    for line in text.splitlines():
        s = line.strip()
        if s.startswith("# "):
            return s[2:].strip()
    return fallback


def _stem_tokens(stem: str) -> list[str]:
    raw_parts = re.split(r"[与和及的_/\-\s]+", stem)
    tokens: list[str] = []
    for part in raw_parts:
        if len(part) >= 2:
            tokens.append(part)
            if len(part) >= 4:
                tokens.append(part[:2])
                tokens.append(part[-2:])
    return list(dict.fromkeys(tokens))


def _repo_has_tests(repo: Path, all_modules: list[dict[str, Any]]) -> bool:
    if any(m.get("has_tests") for m in all_modules):
        return True
    for candidate in (repo / "src" / "server" / "app" / "tests", repo / "tests"):
        if candidate.is_dir() and _iter_files(
            candidate, exts=SCAN_EXTS, include_tests=True
        ):
            return True
    src_root = repo / "src"
    if src_root.is_dir():
        for f in _iter_files(src_root, exts=SCAN_EXTS, include_tests=True):
            if _is_test_file(f.relative_to(src_root)):
                return True
    return False


def check_requirements_baseline(
    repo: Path,
    docs_dir: Path,
    reqs_dir: Path | None,
    all_modules: list[dict[str, Any]],
) -> dict[str, Any]:
    if not reqs_dir or not reqs_dir.is_dir():
        return _disabled_requirements()

    design_files = [
        f
        for f in _iter_files(docs_dir, exts={".md"}, include_tests=True)
        if f.name.lower() != "readme.md"
    ]
    design_by_resolved = {f.resolve(): str(f.relative_to(repo)) for f in design_files}
    design_index: list[tuple[str, str]] = [
        (str(f.relative_to(repo)), f.stem) for f in design_files
    ]
    req_files = [
        f
        for f in _iter_files(reqs_dir, exts={".md"}, include_tests=True)
        if f.name.lower() != "readme.md"
    ]
    req_resolved_set = {f.resolve() for f in req_files}

    # 采集设计文档指向需求文档的反向相对链接
    design_backlinks: dict[Path, set[str]] = {r.resolve(): set() for r in req_files}
    for df in design_files:
        d_rel = str(df.relative_to(repo))
        d_text = df.read_text(encoding="utf-8", errors="ignore")
        for m in MD_LINK_RE.finditer(d_text):
            target = _resolve_md_link(df, m.group(1))
            if target is not None and target in req_resolved_set:
                design_backlinks[target].add(d_rel)

    has_repo_tests = _repo_has_tests(repo, all_modules)
    items: list[RequirementCoverage] = []
    req_gaps: list[str] = []
    total_req_ids = 0

    for rf in req_files:
        rel_doc = str(rf.relative_to(repo))
        stem = rf.stem
        text = rf.read_text(encoding="utf-8", errors="ignore")
        title = _extract_title(text, stem)
        req_ids = _extract_req_ids(text)
        total_req_ids += len(req_ids)

        matched_designs: set[str] = set(design_backlinks.get(rf.resolve(), set()))
        for m in MD_LINK_RE.finditer(text):
            target = _resolve_md_link(rf, m.group(1))
            if target is not None and target in design_by_resolved:
                matched_designs.add(design_by_resolved[target])
        tokens = _stem_tokens(stem)
        for d_rel, d_stem in design_index:
            if stem in d_stem or d_stem in stem or any(tok in d_stem for tok in tokens):
                matched_designs.add(d_rel)

        test_state = "HAS_TESTS" if has_repo_tests else "MISSING_TESTS"
        reasons: list[str] = []
        if not matched_designs:
            reasons.append("无对应设计文档")
        if test_state == "MISSING_TESTS":
            reasons.append("缺真测试")

        if not reasons:
            status = "COVERED"
            gap_reason = None
        else:
            status = "REQ_GAP"
            gap_reason = " / ".join(reasons)
            req_gaps.append(f"REQ_GAP [{rel_doc}]: {gap_reason}")

        items.append(
            RequirementCoverage(
                req_doc=rel_doc,
                title=title,
                req_ids=req_ids,
                design_docs=sorted(matched_designs)[:6],
                test_state=test_state,
                status=status,
                gap_reason=gap_reason,
            )
        )

    covered = sum(1 for i in items if i.status == "COVERED")
    gap_cnt = len(items) - covered
    return {
        "enabled": True,
        "reqs_dir": str(reqs_dir),
        "total_docs": len(items),
        "total_req_ids": total_req_ids,
        "covered_docs": covered,
        "gap_docs": gap_cnt,
        "coverage_pct": round(covered / len(items) * 100, 1) if items else 100.0,
        "items": [asdict(i) for i in items],
        "req_gaps": req_gaps,
    }


def _find_crate_dir(repo: Path, module_filter: str) -> Path | None:
    crates_root = repo / "src" / "server" / "crates"
    if not crates_root.is_dir():
        return None
    for cargo_toml in sorted(crates_root.rglob("Cargo.toml")):
        crate_dir = cargo_toml.parent
        package = _read_cargo_package_name(cargo_toml) or crate_dir.name
        if _crate_matches_filter(crate_dir, package, module_filter):
            return crate_dir
    return None


def evaluate_gate(
    repo: Path,
    docs_dir: Path,
    reqs_dir: Path | None,
    tier: str,
    module_filter: str | None,
    *,
    is_subdocs: bool = False,
) -> GateReport:
    target_crate_dir = _find_crate_dir(repo, module_filter) if module_filter else None

    raw_openapi_routes, has_openapi = extract_openapi_routes(repo)
    raw_axum_routes, empty_handlers = extract_axum_routes(repo, target_crate_dir)
    route_prefixes = discover_route_prefixes(
        docs_dir, raw_openapi_routes, raw_axum_routes
    )

    doc_concrete, doc_wildcards = extract_doc_routes(docs_dir, route_prefixes)
    openapi_routes = {
        r for r in raw_openapi_routes if _matches_any_prefix(r, route_prefixes)
    }
    axum_routes = {r for r in raw_axum_routes if _matches_any_prefix(r, route_prefixes)}
    code_routes = openapi_routes | axum_routes

    missing_concrete = sorted(
        r for r in doc_concrete if not _route_is_covered(r, code_routes)
    )
    missing_wildcards = sorted(
        r for r in doc_wildcards if not _route_is_covered(r, code_routes)
    )
    matched_concrete = len(doc_concrete) - len(missing_concrete)
    route_total = len(doc_concrete)
    route_pct = round(matched_concrete / route_total * 100, 1) if route_total else 100.0

    doc_tables = extract_doc_tables(docs_dir)
    code_tables = extract_code_tables(repo)
    missing_tables = sorted(doc_tables - code_tables)
    matched_tables = len(doc_tables) - len(missing_tables)
    table_total = len(doc_tables)
    table_pct = round(matched_tables / table_total * 100, 1) if table_total else 100.0

    needs_reqs = not module_filter and bool(reqs_dir and reqs_dir.is_dir())
    if module_filter:
        bootstrap = check_bootstrap_wiring(repo, module_filter)
        req_modules: list[dict[str, Any]] = []
    elif is_subdocs:
        bootstrap = _disabled_bootstrap()
        req_modules = (
            check_bootstrap_wiring(repo, None)["modules"] if needs_reqs else []
        )
    else:
        bootstrap = check_bootstrap_wiring(repo, None)
        req_modules = bootstrap["modules"]

    quality = scan_antipatterns(repo, target_crate_dir)
    quality["empty_handlers"] = empty_handlers

    requirements = (
        check_requirements_baseline(repo, docs_dir, reqs_dir, req_modules)
        if needs_reqs
        else _disabled_requirements()
    )

    blockers: list[str] = []
    if requirements.get("req_gaps"):
        blockers.append(
            f"REQ_GAP: 需求文档未闭环 {requirements['gap_docs']}/{requirements['total_docs']} 份"
            f"（覆盖率 {requirements.get('coverage_pct', 0.0)}%）"
        )
    if missing_concrete:
        blockers.append(f"MISSING_ROUTES: 缺失具体路由 {len(missing_concrete)} 条")
    if missing_wildcards:
        blockers.append(
            f"MISSING_ROUTE_PREFIXES: 缺失路由前缀 {len(missing_wildcards)} 组 ({', '.join(missing_wildcards)})"
        )
    if missing_tables:
        blockers.append(
            f"MISSING_TABLES: 缺失数据表 {len(missing_tables)} 张 ({', '.join(missing_tables)})"
        )
    if bootstrap["unwired"]:
        blockers.append(
            f"UNWIRED_MODULES: 组合根不可达 crate ({', '.join(bootstrap['unwired'])})"
        )
    if bootstrap["sync_shells"]:
        blockers.append(
            f"SYNC_SHELL_MODULES: 含 HTTP 但 0 async fn 的疑似同步壳 ({', '.join(bootstrap['sync_shells'])})"
        )
    if quality["counts"]["todo!()"] > 0:
        blockers.append(f"TODO_MACRO: 残留 todo!() {quality['counts']['todo!()']} 处")
    if quality["counts"]["unimplemented!()"] > 0:
        blockers.append(
            f"UNIMPLEMENTED_MACRO: 残留 unimplemented!() {quality['counts']['unimplemented!()']} 处"
        )
    if quality["counts"]["panic_not_implemented"] > 0:
        blockers.append(
            f'PANIC_NOT_IMPL: 残留 panic!("not implemented") {quality["counts"]["panic_not_implemented"]} 处'
        )
    if quality["counts"]["Scaffold"] > 0:
        blockers.append(
            f"SCAFFOLD_REMAINING: 生产代码残留 Scaffold {quality['counts']['Scaffold']} 处"
            f"（{quality['scaffold_file_count']} 个文件）"
        )
    if empty_handlers:
        blockers.append(f"EMPTY_HANDLERS: 检出疑似空 handler {len(empty_handlers)} 处")

    if tier == "full_module":
        status = "MISSING_IMPL" if blockers else "PASS"
    else:
        status = "INCOMPLETE_OK" if blockers else "PASS"

    return GateReport(
        tier=tier,
        status=status,
        module_filter=module_filter,
        repo=str(repo),
        docs=str(docs_dir),
        reqs_dir=str(reqs_dir) if reqs_dir and reqs_dir.is_dir() else None,
        requirements=requirements,
        routes={
            "prefixes": list(route_prefixes),
            "has_openapi": has_openapi,
            "openapi_total": len(openapi_routes),
            "axum_total": len(axum_routes),
            "doc_concrete_total": route_total,
            "code_total": len(code_routes),
            "matched_concrete": matched_concrete,
            "completion_pct": route_pct,
            "missing_concrete": missing_concrete,
            "doc_wildcards_total": len(doc_wildcards),
            "missing_wildcards": missing_wildcards,
        },
        tables={
            "doc_total": table_total,
            "code_total": len(code_tables),
            "matched": matched_tables,
            "completion_pct": table_pct,
            "missing": missing_tables,
        },
        bootstrap=bootstrap,
        quality=quality,
        blockers=blockers,
    )


def format_text(report: GateReport) -> str:
    lines: list[str] = []
    if report.tier == "full_module":
        tag = "PASS" if report.status == "PASS" else "FAIL · MISSING_IMPL (P0 阻断)"
        lines.append(
            f"[DELIVERY_TIER: full_module | BASELINE: reqs+design | GATE: {tag}]"
        )
    elif report.tier == "vertical_slice":
        lines.append(
            "[DELIVERY_TIER: vertical_slice | BASELINE: reqs+design | PARTIAL — 禁止汇报为“已完成/已闭环”]"
        )
    else:
        lines.append(
            "[DELIVERY_TIER: skeleton | BASELINE: reqs+design | SKELETON ONLY — 禁止汇报为“已完成/已闭环”]"
        )

    scope_str = (
        f"crate 过滤: {report.module_filter}" if report.module_filter else "全仓"
    )
    lines.append(
        f"检查范围: {scope_str} | repo={report.repo} | reqs={report.reqs_dir or 'N/A'} | docs={report.docs}"
    )
    lines.append("")

    req = report.requirements
    if req.get("enabled"):
        lines.append(
            f"0. 需求双基线对账（docs/requirements/ → docs/design/ 与测试）: "
            f"需求文档 {req['total_docs']} 份（{req['total_req_ids']} 个验收 ID） | "
            f"已闭环 {req['covered_docs']} 份 ({req.get('coverage_pct', 0.0)}%) | "
            f"缺口 {req['gap_docs']} 份"
        )
        for item in req["items"]:
            ids_str = f" [{len(item['req_ids'])} ID]" if item["req_ids"] else ""
            gap_str = f" -> {item['gap_reason']}" if item["gap_reason"] else ""
            lines.append(
                f"   - [{item['status']}] {item['req_doc']}{ids_str}: "
                f"设计={len(item['design_docs'])} | 测试={item['test_state']}{gap_str}"
            )
    else:
        reason = (
            "单 crate 过滤模式跳过全仓需求汇总"
            if report.module_filter
            else "未检测到 docs/requirements/ 目录（仅运行 design 单基线）"
        )
        lines.append(f"0. 需求双基线对账: {reason}")

    lines.append("")
    r = report.routes
    prefix_label = ", ".join(f"{p}/*" for p in r["prefixes"])
    source_note = (
        f"OpenAPI={r['openapi_total']}, Axum={r['axum_total']}"
        if r["has_openapi"]
        else f"Axum={r['axum_total']}"
    )
    lines.append(
        f"1. 路由对账（{prefix_label}）: 文档具体 {r['doc_concrete_total']} 条 | "
        f"代码合并 {r['code_total']} 条（{source_note}） | "
        f"命中 {r['matched_concrete']} 条 ({r['completion_pct']}%)"
    )
    if r["missing_wildcards"]:
        lines.append(
            f"   缺失路由前缀 ({len(r['missing_wildcards'])}): {', '.join(r['missing_wildcards'])}"
        )
    if r["missing_concrete"]:
        preview = ", ".join(r["missing_concrete"][:10])
        more = (
            f" ...(+{len(r['missing_concrete']) - 10})"
            if len(r["missing_concrete"]) > 10
            else ""
        )
        lines.append(f"   缺失具体路由 ({len(r['missing_concrete'])}): {preview}{more}")

    t = report.tables
    lines.append(
        f"2. 数据表对账（CREATE TABLE / REFERENCES）: 文档 {t['doc_total']} 张 | "
        f"代码迁移 {t['code_total']} 张 | 命中 {t['matched']} 张 ({t['completion_pct']}%)"
    )
    if t["missing"]:
        lines.append(f"   缺失表 ({len(t['missing'])}): {', '.join(t['missing'])}")

    b = report.bootstrap
    if b.get("enabled"):
        lines.append(
            f"3. 组合根可达性（src/server/app → crates）: 可达 {b['wired_count']}/{b['total_crates']} 个 crate"
        )
        if b["unwired"]:
            lines.append(f"   未挂载 crate: {', '.join(b['unwired'])}")
        if b["sync_shells"]:
            lines.append(
                f"   含 HTTP 但 0 async fn 同步壳: {', '.join(b['sync_shells'])}"
            )
    else:
        repo_path = Path(report.repo)
        has_workspace_layout = (repo_path / "src" / "server" / "app" / "src").is_dir() and (
            repo_path / "src" / "server" / "crates"
        ).is_dir()
        reason = (
            "设计子目录模式跳过全仓组合根"
            if has_workspace_layout
            else "非多 crate 组合根布局（跳过）"
        )
        lines.append(f"3. 组合根可达性: {reason}")

    q = report.quality
    c = q["counts"]
    lines.append(
        "4. 反骨架与质量扫描: "
        f"todo!()={c['todo!()']} | unimplemented!()={c['unimplemented!()']} | "
        f"panic_not_impl={c['panic_not_implemented']} | MOCK={c['MOCK']} | "
        f"Scaffold={c['Scaffold']} ({q['scaffold_file_count']} 文件) | "
        f"空 handler={len(q.get('empty_handlers', []))}"
    )
    if q["scaffold_files"]:
        for sf in q["scaffold_files"][:10]:
            lines.append(f"   Scaffold: {sf}")
        if len(q["scaffold_files"]) > 10:
            lines.append(
                f"   ... 其余 {len(q['scaffold_files']) - 10} 个 Scaffold 文件"
            )

    if report.blockers:
        lines.append("")
        label = (
            "MISSING_IMPL (P0 阻断)"
            if report.tier == "full_module"
            else "未完成项（如实披露）"
        )
        lines.append(f"{label}: {len(report.blockers)} 项")
        for blk in report.blockers:
            lines.append(f"- {blk}")
    else:
        lines.append("")
        lines.append("结论: 需求/设计双基线、组合根可达性与反骨架扫描全部通过。")

    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Rust/Axum + 固定文档目录结构零配置专项交付门禁（只读）"
    )
    parser.add_argument("--repo", default=".", help="目标仓库根目录")
    parser.add_argument(
        "--docs",
        default=None,
        help="设计文档目录（默认 <repo>/docs/design 或 <repo>/docs；局部单模块验收可指向对应设计子目录）",
    )
    parser.add_argument(
        "--reqs",
        default=None,
        help="需求文档目录（默认 <repo>/docs/requirements，存在即自动启用双基线）",
    )
    parser.add_argument("--tier", required=True, choices=TIERS, help="交付级别")
    parser.add_argument(
        "--module",
        default=None,
        help="可选：按 crate 目录名或包名过滤组合根与反骨架范围（常与 --docs <子目录> 联用）",
    )
    parser.add_argument("--json", action="store_true", help="输出 JSON 格式报告")
    args = parser.parse_args(argv)

    repo = Path(args.repo).resolve()
    if not repo.is_dir():
        print(f"错误：仓库目录不存在: {repo}", file=sys.stderr)
        return 2

    if args.module and not args.docs:
        print(
            "错误：使用 --module 时须同时通过 --docs 指定该模块对应的设计文档目录，避免混入全仓其他模块文档",
            file=sys.stderr,
        )
        return 2

    default_docs = (
        (repo / "docs" / "design").resolve()
        if (repo / "docs" / "design").is_dir()
        else (repo / "docs").resolve()
    )
    docs_dir = Path(args.docs).resolve() if args.docs else default_docs
    is_subdocs = bool(args.docs) and docs_dir != default_docs

    if not docs_dir.is_dir():
        print(f"错误：设计文档目录不存在: {docs_dir}", file=sys.stderr)
        return 2

    if args.reqs:
        reqs_dir: Path | None = Path(args.reqs).resolve()
        if not reqs_dir.is_dir():
            print(f"错误：需求文档目录不存在: {reqs_dir}", file=sys.stderr)
            return 2
    elif is_subdocs:
        reqs_dir = None
    else:
        default_reqs = repo / "docs" / "requirements"
        reqs_dir = default_reqs if default_reqs.is_dir() else None

    if args.module and _find_crate_dir(repo, args.module) is None:
        print(
            f"错误：在 src/server/crates 下未找到 crate: {args.module}", file=sys.stderr
        )
        return 2

    report = evaluate_gate(
        repo, docs_dir, reqs_dir, args.tier, args.module, is_subdocs=is_subdocs
    )
    if args.json:
        print(json.dumps(asdict(report), ensure_ascii=False, indent=2))
    else:
        print(format_text(report))

    if report.tier == "full_module" and report.status == "MISSING_IMPL":
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
