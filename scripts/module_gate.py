#!/usr/bin/env python3
"""Rust/Axum + 固定文档目录结构（docs/requirements、docs/design）零配置专项交付门禁（只读，零第三方依赖）。

全部事实直接取自仓库文档、contracts/openapi*.json、Cargo.toml 与源码本身，不维护任何镜像配置文件。

检查维度：
0. 需求与设计双基线：扫描 docs/requirements/ 与 docs/design/，统计验收 ID 并追踪双向链接/词干覆盖与测试存在性
1. 路由对账：读取 contracts/openapi.json 与 contracts/openapi-*.json 并合并解析 Axum .route() / .route_service() / .nest()，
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
import sys
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

if __package__:
    from .module_gate_lib import checks as _checks
    from .module_gate_lib import routes as _routes
else:
    _SCRIPT_DIR = str(Path(__file__).resolve().parent)
    if _SCRIPT_DIR not in sys.path:
        sys.path.insert(0, _SCRIPT_DIR)
    from module_gate_lib import checks as _checks
    from module_gate_lib import routes as _routes

CrateStatus = _checks.CrateStatus
RequirementCoverage = _checks.RequirementCoverage
check_bootstrap_wiring = _checks.check_bootstrap_wiring
check_requirements_baseline = _checks.check_requirements_baseline
disabled_bootstrap = _checks.disabled_bootstrap
disabled_requirements = _checks.disabled_requirements
find_crate_dir = _checks.find_crate_dir
scan_antipatterns = _checks.scan_antipatterns
discover_route_prefixes = _routes.discover_route_prefixes
extract_axum_routes = _routes.extract_axum_routes
extract_code_tables = _routes.extract_code_tables
extract_doc_routes = _routes.extract_doc_routes
extract_doc_tables = _routes.extract_doc_tables
extract_openapi_routes = _routes.extract_openapi_routes
matches_any_prefix = _routes.matches_any_prefix
_route_is_covered = _routes.route_is_covered

__all__ = [
    "TIERS",
    "CrateStatus",
    "GateReport",
    "RequirementCoverage",
    "_route_is_covered",
    "check_bootstrap_wiring",
    "check_requirements_baseline",
    "discover_route_prefixes",
    "evaluate_gate",
    "extract_axum_routes",
    "extract_code_tables",
    "extract_doc_routes",
    "extract_doc_tables",
    "extract_openapi_routes",
    "format_text",
    "main",
    "scan_antipatterns",
]

TIERS = ("skeleton", "vertical_slice", "full_module")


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


def evaluate_gate(
    repo: Path,
    docs_dir: Path,
    reqs_dir: Path | None,
    tier: str,
    module_filter: str | None,
    *,
    is_subdocs: bool = False,
) -> GateReport:
    target_crate_dir = find_crate_dir(repo, module_filter) if module_filter else None

    raw_openapi_routes, has_openapi = extract_openapi_routes(repo)
    raw_axum_routes, empty_handlers = extract_axum_routes(repo, target_crate_dir)
    route_prefixes = discover_route_prefixes(
        docs_dir, raw_openapi_routes, raw_axum_routes
    )

    doc_concrete, doc_wildcards = extract_doc_routes(docs_dir, route_prefixes)
    openapi_routes = {
        r for r in raw_openapi_routes if matches_any_prefix(r, route_prefixes)
    }
    axum_routes = {r for r in raw_axum_routes if matches_any_prefix(r, route_prefixes)}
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
        bootstrap = disabled_bootstrap()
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
        else disabled_requirements()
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
        has_workspace_layout = (
            repo_path / "src" / "server" / "app" / "src"
        ).is_dir() and (repo_path / "src" / "server" / "crates").is_dir()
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

    if args.module and find_crate_dir(repo, args.module) is None:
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
