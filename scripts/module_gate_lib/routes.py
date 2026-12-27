"""路由（OpenAPI / Axum / 文档）与数据表（DDL / 迁移）提取与对账。"""

from __future__ import annotations

import json
import re
from pathlib import Path

from .lex import (
    find_matching_delim,
    iter_files,
    mask_rust_strings,
    split_top_level_args,
    strip_rust_comments,
    strip_sql_comments,
)

BRACE_ENUM_RE = re.compile(r"\{([a-zA-Z0-9_.-]+(?:,[a-zA-Z0-9_.-]+)+)\}")
VERSIONED_PREFIX_RE = re.compile(r"^(/(?:[a-z][a-z0-9_-]*/)?v\d+)(?:/|$)")
HTTP_METHOD_DOC_PREFIX_RE = re.compile(
    r"\b(?:GET|POST|PUT|PATCH|DELETE|HEAD|OPTIONS)\b[ \t`*|]+(/(?:[a-z][a-z0-9_-]*/)?v\d+)(?:/|\*)"
)
AUTO_DOC_PREFIX_RE = re.compile(
    r"(?<![a-zA-Z0-9_.:/-])(/(?:api|app|admin|console|portal|partner|merchant|tenant|ops|ent|client|mobile|callbacks|internal|public|web)/v\d+|/v\d+)(?:/|\*)"
)
CREATE_TABLE_RE = re.compile(
    r"\bCREATE\s+TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?(?:[a-zA-Z_][a-zA-Z0-9_]*\.)?\"?([a-zA-Z_][a-zA-Z0-9_]*)\"?",
    re.IGNORECASE,
)
DOC_EXTRA_TABLE_RE = re.compile(
    r"(?:\bREFERENCES\s+([a-z][a-z0-9_]{2,})\s*\(|数据模型[（(]\s*`([a-z][a-z0-9_]{2,})`)",
)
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


def matches_any_prefix(route: str, prefixes: tuple[str, ...]) -> bool:
    return any(_route_has_prefix(route, p) for p in prefixes)


def _extract_fn_spans(
    clean_src: str, masked_src: str
) -> dict[str, tuple[int, int, str, str]]:
    spans: dict[str, tuple[int, int, str, str]] = {}
    for m in RUST_FN_HEADER_RE.finditer(masked_src):
        fn_name = m.group(1)
        param_close = find_matching_delim(masked_src, m.end() - 1, "(", ")")
        if param_close == -1:
            continue
        brace_open = masked_src.find("{", param_close + 1)
        semi = masked_src.find(";", param_close + 1)
        if brace_open == -1 or (semi != -1 and semi < brace_open):
            continue
        brace_close = find_matching_delim(masked_src, brace_open, "{", "}")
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
        args, close_paren = split_top_level_args(expr_clean, expr_masked, open_paren)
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
    masked = mask_rust_strings(clean_text) if masked_text is None else masked_text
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
    contracts_dir = repo / "contracts"
    if not contracts_dir.is_dir():
        return set(), False
    candidates: list[Path] = []
    single = contracts_dir / "openapi.json"
    if single.is_file():
        candidates.append(single)
    candidates.extend(
        p for p in sorted(contracts_dir.glob("openapi-*.json")) if p.is_file()
    )
    if not candidates:
        return set(), False
    routes: set[str] = set()
    has_valid = False
    for oa_path in candidates:
        try:
            data = json.loads(oa_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(data, dict):
            continue
        raw_paths = data.get("paths")
        if not isinstance(raw_paths, dict):
            continue
        has_valid = True
        routes.update(
            _normalize_route(k)
            for k in raw_paths
            if isinstance(k, str) and k.startswith("/")
        )
    return routes, has_valid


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
    for md in iter_files(docs_dir, exts={".md"}, include_tests=True):
        text = md.read_text(encoding="utf-8", errors="ignore")
        for pat in (HTTP_METHOD_DOC_PREFIX_RE, AUTO_DOC_PREFIX_RE):
            for m in pat.finditer(text):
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
    for md in iter_files(docs_dir, exts={".md"}, include_tests=True):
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
    for rs in iter_files(src_root, exts={".rs"}, include_tests=False):
        rel_str = str(rs.relative_to(repo))
        raw_text = rs.read_text(encoding="utf-8", errors="ignore")
        clean_text = strip_rust_comments(raw_text)
        masked_text = mask_rust_strings(clean_text)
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


def route_is_covered(doc_route: str, code_routes: set[str]) -> bool:
    if "*" in doc_route:
        regex = _wildcard_to_regex(doc_route)
        return any(regex.fullmatch(cr) is not None for cr in code_routes)
    if doc_route in code_routes:
        return True
    return any(_concrete_route_matches(doc_route, cr) for cr in code_routes)


def extract_doc_tables(docs_dir: Path) -> set[str]:
    tables: set[str] = set()
    for md in iter_files(docs_dir, exts={".md"}, include_tests=True):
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
    for f in iter_files(src_root, exts={".sql", ".rs"}, include_tests=False):
        rel_lower = f.relative_to(repo).as_posix().lower()
        if f.suffix.lower() == ".rs" and not any(
            k in rel_lower for k in ("migrat", "schema", "ddl", "db")
        ):
            continue
        raw = f.read_text(encoding="utf-8", errors="ignore")
        text = (
            strip_rust_comments(raw)
            if f.suffix.lower() == ".rs"
            else strip_sql_comments(raw)
        )
        for m in CREATE_TABLE_RE.finditer(text):
            tbl = m.group(1).lower()
            if tbl in {"table", "if", "not", "exists"} or len(tbl) < 3:
                continue
            tables.add(tbl)
    return tables
