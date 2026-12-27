"""组合根可达性（BFS 传递闭包）、反骨架扫描与需求/设计双基线检查。"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any
from urllib.parse import unquote

from .lex import (
    SCAN_EXTS,
    is_test_file,
    iter_files,
    mask_rust_strings,
    read_cargo_package_name,
    strip_rust_comments,
    strip_rust_comments_and_strings,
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


def disabled_bootstrap() -> dict[str, Any]:
    return {
        "enabled": False,
        "total_crates": 0,
        "wired_count": 0,
        "unwired": [],
        "sync_shells": [],
        "modules": [],
    }


def disabled_requirements() -> dict[str, Any]:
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
        strip_rust_comments_and_strings(p.read_text(encoding="utf-8", errors="ignore"))
        for p in iter_files(src_dir, exts={".rs"}, include_tests=False)
    )


def _inspect_crate(crate_dir: Path) -> tuple[bool, bool, bool, int, str]:
    crate_src = crate_dir / "src"
    rs_files = iter_files(crate_src, exts={".rs"}, include_tests=False)
    all_rs_files = iter_files(crate_src, exts={".rs"}, include_tests=True)
    sql_files = iter_files(crate_src, exts={".sql"}, include_tests=False)
    has_http = any(
        "http" in f.name.lower() or "route" in f.name.lower() for f in rs_files
    )
    has_migrations = bool(sql_files) or any(
        "migrat" in f.name.lower() or "schema" in f.name.lower() for f in rs_files
    )
    has_tests = (
        any(is_test_file(f.relative_to(crate_dir)) for f in all_rs_files)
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


def find_crate_dir(repo: Path, module_filter: str) -> Path | None:
    crates_root = repo / "src" / "server" / "crates"
    if not crates_root.is_dir():
        return None
    for cargo_toml in sorted(crates_root.rglob("Cargo.toml")):
        crate_dir = cargo_toml.parent
        package = read_cargo_package_name(cargo_toml) or crate_dir.name
        if _crate_matches_filter(crate_dir, package, module_filter):
            return crate_dir
    return None


def check_bootstrap_wiring(repo: Path, module_filter: str | None) -> dict[str, Any]:
    """从 src/server/app/src/ 生产源码出发做 workspace crate 引用传递闭包（BFS），零配置识别挂载状态。"""
    app_src = repo / "src" / "server" / "app" / "src"
    crates_root = repo / "src" / "server" / "crates"
    if not app_src.is_dir() or not crates_root.is_dir():
        return disabled_bootstrap()

    crate_entries: list[tuple[str, str, Path, bool, bool, bool, int, str]] = []
    code_by_ident: dict[str, str] = {}
    for cargo_toml in sorted(crates_root.rglob("Cargo.toml")):
        crate_dir = cargo_toml.parent
        package = read_cargo_package_name(cargo_toml)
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

    for f in iter_files(src_root, exts=SCAN_EXTS, include_tests=False):
        rel_str = str(f.relative_to(repo))
        raw_text = f.read_text(encoding="utf-8", errors="ignore")
        is_rs = f.suffix.lower() == ".rs"
        no_comment_text = strip_rust_comments(raw_text) if is_rs else raw_text
        no_string_text = mask_rust_strings(no_comment_text) if is_rs else raw_text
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
        if candidate.is_dir() and iter_files(
            candidate, exts=SCAN_EXTS, include_tests=True
        ):
            return True
    src_root = repo / "src"
    if src_root.is_dir():
        for f in iter_files(src_root, exts=SCAN_EXTS, include_tests=True):
            if is_test_file(f.relative_to(src_root)):
                return True
    return False


def check_requirements_baseline(
    repo: Path,
    docs_dir: Path,
    reqs_dir: Path | None,
    all_modules: list[dict[str, Any]],
) -> dict[str, Any]:
    if not reqs_dir or not reqs_dir.is_dir():
        return disabled_requirements()

    design_files = [
        f
        for f in iter_files(docs_dir, exts={".md"}, include_tests=True)
        if f.name.lower() != "readme.md"
    ]
    design_by_resolved = {f.resolve(): str(f.relative_to(repo)) for f in design_files}
    design_index: list[tuple[str, str]] = [
        (str(f.relative_to(repo)), f.stem) for f in design_files
    ]
    req_files = [
        f
        for f in iter_files(reqs_dir, exts={".md"}, include_tests=True)
        if f.name.lower() != "readme.md"
    ]
    req_resolved_set = {f.resolve() for f in req_files}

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
