#!/usr/bin/env python3
"""跨仓库代理规范、CI 门禁与容器运行时基线巡检及受控同步脚本（仅依赖 Python 3 标准库）。

以本提示词库为唯一事实源，对一个或多个目标仓库执行：
1. AGENTS.md 通用规范漂移检测（支持识别保留的本地定制段）与受控 --apply-agents 同步
2. .github/workflows/ CI 机械门禁覆盖检测（doc_lint、code_lint / repo_guard）
3. 跨平台容器运行时基线检测（含 docker-compose 时核查 macOS Apple container 适配脚本，
   并单点复用 contract_lint.inspect_shell_script 检查 scripts/*.sh 静默吞错与硬编码 docker）
4. .tmp/ 历史任务高频缺陷（recurring_defects）与工程硬化/自进化缺口态势

退出码：0 全部对齐无缺口；1 检出漂移/缺口或同步被守卫拒绝；2 参数或路径错误。
"""

from __future__ import annotations

import argparse
import difflib
import hashlib
import json
import re
import subprocess
import sys
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

if __package__:
    from . import contract_lint as _contract_lint
else:
    _SCRIPT_DIR = str(Path(__file__).resolve().parent)
    if _SCRIPT_DIR not in sys.path:
        sys.path.insert(0, _SCRIPT_DIR)
    import contract_lint as _contract_lint

CUSTOM_MARKER_RE = re.compile(
    r"<!--\s*project-custom-start\s*-->.*?<!--\s*project-custom-end\s*-->",
    re.DOTALL | re.IGNORECASE,
)
H2_SPLIT_RE = re.compile(r"(?m)^(?=##\s+)")
DOC_LINT_RE = re.compile(r"\bdoc_lint\.py\b|\bdoc-lint\b", re.IGNORECASE)
CODE_LINT_RE = re.compile(
    r"\bcode_lint\.py\b|\brepo_guard\.py\b|\bcode-lint\b", re.IGNORECASE
)
ARCH_LINT_RE = re.compile(r"\barch_lint\.py\b|\barch-lint\b", re.IGNORECASE)
COMPOSE_NAME_RE = re.compile(r"(?:^|[-_.])compose(?:[-_.].*)?\.ya?ml$", re.IGNORECASE)
APPLE_CONTAINER_RE = re.compile(
    r"\bcontainer\s+(?:run|list|ls|start|stop|network|volume|system|build)\b|apple[-_]container",
    re.IGNORECASE,
)
SCAN_IGNORE_DIRS = {
    ".git",
    ".tmp",
    ".hg",
    ".svn",
    "node_modules",
    "target",
    "dist",
    "build",
    "coverage",
    "__pycache__",
    ".venv",
    "venv",
    "vendor",
    "third_party",
}


@dataclass(frozen=True)
class Finding:
    target: str
    rule: str
    severity: str
    path: str
    message: str
    hint: str


def _sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def _split_custom_block(text: str) -> tuple[str, list[str]]:
    """拆分通用规范正文与全部以标记包裹的项目专属定制段。"""
    blocks = [m.group(0).strip() for m in CUSTOM_MARKER_RE.finditer(text)]
    if not blocks:
        return text.rstrip("\n") + "\n", []
    base = CUSTOM_MARKER_RE.sub("", text).rstrip("\n") + "\n"
    return base, blocks


def _strip_hash_comment_lines(text: str) -> str:
    """移除 YAML/Shell 整行与行尾 # 注释，防止注释里的命令制造假绿灯。"""
    return "\n".join(
        cleaned
        for line in text.splitlines()
        if (cleaned := _contract_lint.strip_shell_inline_comment(line).strip())
    )


def _extract_changed_sections(source_text: str, target_text: str) -> list[str]:
    """按 H2 章节找出内容发生差异的章节标题列表。"""

    def by_section(raw: str) -> dict[str, str]:
        sections: dict[str, str] = {}
        for chunk in H2_SPLIT_RE.split(raw.strip()):
            first_line = chunk.splitlines()[0].strip() if chunk.splitlines() else ""
            key = first_line if first_line.startswith("## ") else "(前言/H1)"
            sections[key] = chunk.strip()
        return sections

    src_map = by_section(source_text)
    dst_map = by_section(target_text)
    changed: list[str] = []
    for key in list(src_map.keys()) + [k for k in dst_map if k not in src_map]:
        if src_map.get(key) != dst_map.get(key):
            changed.append(key)
    return changed


def _git_file_dirty(repo: Path, rel_path: str) -> bool:
    if not (repo / ".git").exists():
        return False
    proc = subprocess.run(
        [
            "git",
            "-C",
            str(repo),
            "-c",
            "core.quotepath=false",
            "status",
            "--porcelain",
            "--",
            rel_path,
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    return proc.returncode == 0 and bool(proc.stdout.strip())


def _find_compose_files(target_root: Path) -> list[Path]:
    """剪枝遍历目标仓，跳过依赖与构建产物目录查找 Compose 文件。"""
    found: list[Path] = []

    def walk(cur: Path) -> None:
        for entry in sorted(cur.iterdir()):
            if entry.is_symlink():
                continue
            if entry.is_dir():
                if entry.name in SCAN_IGNORE_DIRS or entry.name.startswith("."):
                    continue
                walk(entry)
            elif entry.is_file() and COMPOSE_NAME_RE.search(entry.name):
                found.append(entry)

    walk(target_root)
    return found


def _inspect_agents(
    source_agents: Path,
    target_root: Path,
    target_label: str,
    apply_agents: bool,
    force_replace: bool,
) -> tuple[list[Finding], dict[str, Any]]:
    findings: list[Finding] = []
    source_norm = source_agents.read_text(encoding="utf-8").rstrip("\n") + "\n"
    target_agents = target_root / "AGENTS.md"
    info: dict[str, Any] = {
        "exists": target_agents.is_file(),
        "in_sync": False,
        "changed_sections": [],
        "applied": False,
        "created": False,
        "backup_path": None,
    }

    if not target_agents.is_file():
        if not apply_agents:
            findings.append(
                Finding(
                    target=target_label,
                    rule="agents-missing",
                    severity="P1",
                    path="AGENTS.md",
                    message="目标仓库根目录缺少 AGENTS.md",
                    hint="请核对后通过 --apply-agents 写入基座规范或显式在目标仓入口引用本规范库",
                )
            )
            return findings, info

        target_agents.write_text(source_norm, encoding="utf-8")
        info["exists"] = True
        info["in_sync"] = True
        info["applied"] = True
        info["created"] = True
        return findings, info

    try:
        target_raw = target_agents.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        findings.append(
            Finding(
                target=target_label,
                rule="agents-unreadable",
                severity="P0",
                path="AGENTS.md",
                message=f"目标仓 AGENTS.md 无法按 UTF-8 读取: {exc}",
                hint="请检查文件编码与权限后再执行巡检或同步",
            )
        )
        return findings, info
    target_base, custom_blocks = _split_custom_block(target_raw)

    if target_base == source_norm:
        info["in_sync"] = True
        return findings, info

    changed_sections = _extract_changed_sections(source_norm, target_base)
    info["changed_sections"] = changed_sections
    section_summary = "、".join(changed_sections[:5])
    if len(changed_sections) > 5:
        section_summary += f" 等 {len(changed_sections)} 节"

    if not apply_agents:
        findings.append(
            Finding(
                target=target_label,
                rule="agents-drift",
                severity="P1",
                path="AGENTS.md",
                message=(
                    f"AGENTS.md 与上游基座存在漂移（源 {_sha256_text(source_norm)} "
                    f"!= 目标 {_sha256_text(target_base)}；差异章节：{section_summary}）"
                ),
                hint="确认无本地冲突后运行本脚本加 --apply-agents 受控同步（自动备份旧稿至 .tmp/archive/）",
            )
        )
        return findings, info

    if _git_file_dirty(target_root, "AGENTS.md"):
        findings.append(
            Finding(
                target=target_label,
                rule="agents-dirty-refused",
                severity="P0",
                path="AGENTS.md",
                message="目标仓 AGENTS.md 存在未提交改动，已拒绝覆盖写入",
                hint="请先审阅并提交或还原目标仓 AGENTS.md 后再执行同步",
            )
        )
        return findings, info

    src_h2 = {
        line.strip() for line in source_norm.splitlines() if line.startswith("## ")
    }
    dst_h2 = {
        line.strip() for line in target_base.splitlines() if line.startswith("## ")
    }
    extra_custom_h2 = sorted(dst_h2 - src_h2)
    if extra_custom_h2 and not force_replace:
        findings.append(
            Finding(
                target=target_label,
                rule="agents-custom-conflict",
                severity="P1",
                path="AGENTS.md",
                message=(
                    "检测到未包裹在 <!-- project-custom-start/end --> 中的本地专属章节："
                    + "、".join(extra_custom_h2)
                ),
                hint="请先将本地专属章节移入标记块，或确认放弃后加 --force-replace 同步",
            )
        )
        return findings, info

    archive_dir = target_root / ".tmp" / "archive"
    archive_dir.mkdir(parents=True, exist_ok=True)
    ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S_%fZ")
    backup = archive_dir / f"AGENTS.md.backup.{ts}"
    backup.write_text(target_raw, encoding="utf-8")

    merged = source_norm
    if custom_blocks:
        merged = source_norm.rstrip("\n") + "\n\n" + "\n\n".join(custom_blocks) + "\n"
    target_agents.write_text(merged, encoding="utf-8")

    info["in_sync"] = True
    info["applied"] = True
    info["backup_path"] = backup.relative_to(target_root).as_posix()
    return findings, info


def _inspect_ci_and_scripts(
    target_root: Path, target_label: str
) -> tuple[list[Finding], dict[str, Any]]:
    findings: list[Finding] = []
    workflows_dir = target_root / ".github" / "workflows"
    workflow_files = (
        sorted(
            p
            for p in workflows_dir.iterdir()
            if p.is_file() and p.suffix.lower() in (".yml", ".yaml")
        )
        if workflows_dir.is_dir()
        else []
    )

    ci_corpus = "\n".join(
        _strip_hash_comment_lines(p.read_text(encoding="utf-8", errors="replace"))
        for p in workflow_files
    )
    has_docs = (target_root / "docs").is_dir() or (target_root / "README.md").is_file()
    has_arch_rules = (target_root / ".arch-rules.json").is_file()
    ci_has_doc_lint = bool(DOC_LINT_RE.search(ci_corpus))
    ci_has_code_lint = bool(CODE_LINT_RE.search(ci_corpus))
    ci_has_arch_lint = bool(ARCH_LINT_RE.search(ci_corpus))

    scripts_dir = target_root / "scripts"
    script_files: list[Path] = []
    if scripts_dir.is_dir() and not scripts_dir.is_symlink():

        def walk_scripts(cur: Path) -> None:
            for entry in sorted(cur.iterdir()):
                if entry.is_symlink():
                    continue
                if entry.is_dir():
                    if entry.name == "__pycache__" or entry.name.startswith("."):
                        continue
                    walk_scripts(entry)
                elif entry.is_file():
                    script_files.append(entry)

        walk_scripts(scripts_dir)
    sh_scripts = [p for p in script_files if p.suffix == ".sh"]
    has_verify_gate = any(
        "verify" in p.name.lower() or "gate" in p.name.lower() for p in sh_scripts
    )

    if workflow_files:
        if has_docs and not ci_has_doc_lint:
            findings.append(
                Finding(
                    target=target_label,
                    rule="ci-missing-doc-lint",
                    severity="P1",
                    path=".github/workflows",
                    message="CI 工作流未接入文档机械校验（doc_lint.py）",
                    hint="请在 CI repo-guard 阶段接入 doc_lint.py，阻断断链、宽表与高密长行回潮",
                )
            )
        if not ci_has_code_lint:
            findings.append(
                Finding(
                    target=target_label,
                    rule="ci-missing-code-lint",
                    severity="P1",
                    path=".github/workflows",
                    message="CI 工作流未接入代码/测试体量与命名红线门禁（code_lint.py 或 repo_guard.py）",
                    hint="请在 CI 接入 code_lint.py（存量仓先用 --diff-base 增量阻断），终结超限文件与过程标签回潮",
                )
            )
        if has_arch_rules and not ci_has_arch_lint:
            findings.append(
                Finding(
                    target=target_label,
                    rule="ci-missing-arch-lint",
                    severity="P1",
                    path=".github/workflows",
                    message="仓库已声明 .arch-rules.json，但 CI 工作流未接入架构边界门禁（arch_lint.py）",
                    hint="请在 CI 接入 arch_lint.py --require-config，防止架构规则退化为无人执行的死配置",
                )
            )

    if not has_verify_gate and (
        (target_root / "Cargo.toml").is_file()
        or (target_root / "package.json").is_file()
        or (target_root / "pyproject.toml").is_file()
    ):
        findings.append(
            Finding(
                target=target_label,
                rule="missing-local-verify-gate",
                severity="P1",
                path="scripts",
                message="目标仓缺少本地统一等价 CI 门禁入口脚本（如 scripts/verify_gate.sh）",
                hint="请提供与 .github/workflows/ci.yml 同口径的本地一键校验脚本，避免推送后反复挂 CI",
            )
        )

    compose_files = _find_compose_files(target_root)
    sh_corpus = "\n".join(
        _strip_hash_comment_lines(p.read_text(encoding="utf-8", errors="replace"))
        for p in sh_scripts
    )
    has_apple_container_adapter = bool(APPLE_CONTAINER_RE.search(sh_corpus))

    if compose_files and not has_apple_container_adapter:
        findings.append(
            Finding(
                target=target_label,
                rule="missing-macos-container-adapter",
                severity="P1",
                path=compose_files[0].relative_to(target_root).as_posix(),
                message=(
                    f"仓库含 {len(compose_files)} 份 Compose 编排文件，但 scripts/ 缺少 macOS Apple container 隔离测试适配脚本"
                ),
                hint="请按 AGENTS.md 容器规范补充 macOS container CLI 隔离测试启停脚本，不强依赖 docker compose",
            )
        )

    # 单点复用 contract_lint 的 Shell 检查，避免双处维护静默 env 与硬编码 docker 规则
    for sh_path in sh_scripts:
        for issue in _contract_lint.inspect_shell_script(sh_path, target_root):
            findings.append(
                Finding(
                    target=target_label,
                    rule=issue.rule,
                    severity="P1",
                    path=f"{issue.path}:{issue.line}",
                    message=issue.message,
                    hint=issue.hint,
                )
            )

    return findings, {
        "workflow_count": len(workflow_files),
        "ci_has_doc_lint": ci_has_doc_lint,
        "ci_has_code_lint": ci_has_code_lint,
        "has_arch_rules": has_arch_rules,
        "ci_has_arch_lint": ci_has_arch_lint,
        "script_count": len(script_files),
        "has_verify_gate": has_verify_gate,
        "compose_count": len(compose_files),
        "has_apple_container_adapter": has_apple_container_adapter,
    }


def _inspect_retro_debt(
    target_root: Path, target_label: str
) -> tuple[list[Finding], dict[str, Any]]:
    findings: list[Finding] = []
    tmp_dir = target_root / ".tmp"
    if not tmp_dir.is_dir():
        return findings, {
            "plan_count": 0,
            "recurring_defect_count": 0,
            "hardening_report_exists": False,
        }

    plans: list[Path] = []
    hardening_exists = False

    def walk_tmp(cur: Path) -> None:
        nonlocal hardening_exists
        for entry in sorted(cur.iterdir()):
            if entry.is_symlink():
                continue
            if entry.is_dir():
                walk_tmp(entry)
            elif entry.is_file():
                low = entry.name.lower()
                if (
                    "task_plan" in low or "flow_state" in low
                ) and entry.suffix.lower() == ".json":
                    plans.append(entry)
                elif (
                    "hardening" in low
                    and "report" in low
                    and entry.suffix.lower() == ".md"
                ):
                    hardening_exists = True

    if not tmp_dir.is_symlink():
        walk_tmp(tmp_dir)

    unique_defects: set[str] = set()
    unhardened_flow_defects: set[str] = set()
    legacy_plan_defects: set[str] = set()
    any_flow_evolve_done = False

    for plan_path in plans:
        try:
            data = json.loads(plan_path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            continue
        if not isinstance(data, dict):
            continue
        is_flow_state = "flow_state" in plan_path.name.lower()
        stage_states = data.get("stage_states")
        evolve_done = (
            isinstance(stage_states, dict)
            and isinstance(stage_states.get("evolve"), dict)
            and stage_states["evolve"].get("status") == "DONE"
        )
        if evolve_done:
            any_flow_evolve_done = True

        file_defects: set[str] = set()
        for container in (data, data.get("plan_state")):
            if not isinstance(container, dict):
                continue
            defects = container.get("recurring_defects")
            if isinstance(defects, list):
                for item in defects:
                    if isinstance(item, str) and item.strip():
                        file_defects.add(item.strip())
        unique_defects.update(file_defects)
        if is_flow_state:
            if not evolve_done:
                unhardened_flow_defects.update(file_defects)
        else:
            legacy_plan_defects.update(file_defects)

    pending_defects = unhardened_flow_defects | (
        set() if (hardening_exists or any_flow_evolve_done) else legacy_plan_defects
    )
    if pending_defects:
        findings.append(
            Finding(
                target=target_label,
                rule="unhardened-recurring-defects",
                severity="P1",
                path=".tmp",
                message=(
                    f"检测到 {len(pending_defects)} 条未硬化 recurring_defects，"
                    "对应流水线尚未完成自进化/硬化（flow_state evolve=DONE 或 hardening_report.md）"
                ),
                hint="请运行 retro-harden Skill（或 flow/提速与进化.md）将高频缺陷下沉为 CI 机械门禁并实证反例",
            )
        )

    return findings, {
        "plan_count": len(plans),
        "recurring_defect_count": len(unique_defects),
        "unhardened_defect_count": len(pending_defects),
        "hardening_report_exists": hardening_exists or any_flow_evolve_done,
    }


def inspect_target(
    source_agents: Path,
    target_root: Path,
    *,
    apply_agents: bool = False,
    force_replace: bool = False,
) -> tuple[list[Finding], dict[str, Any]]:
    target_label = target_root.name or str(target_root)
    all_findings: list[Finding] = []

    agents_findings, agents_info = _inspect_agents(
        source_agents, target_root, target_label, apply_agents, force_replace
    )
    all_findings.extend(agents_findings)

    ci_findings, ci_info = _inspect_ci_and_scripts(target_root, target_label)
    all_findings.extend(ci_findings)

    retro_findings, retro_info = _inspect_retro_debt(target_root, target_label)
    all_findings.extend(retro_findings)

    summary = {
        "target": str(target_root),
        "name": target_label,
        "agents": agents_info,
        "ci_and_runtime": ci_info,
        "retro_debt": retro_info,
        "finding_count": len(all_findings),
    }
    return all_findings, summary


def build_diff_preview(source_agents: Path, target_agents: Path) -> str:
    if not target_agents.is_file():
        return ""
    try:
        target_text = target_agents.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return ""
    src_lines = source_agents.read_text(encoding="utf-8").splitlines(keepends=True)
    dst_base, _ = _split_custom_block(target_text)
    dst_lines = dst_base.splitlines(keepends=True)
    return "".join(
        difflib.unified_diff(
            dst_lines,
            src_lines,
            fromfile=f"{target_agents.parent.name}/AGENTS.md",
            tofile="prompt/AGENTS.md",
            n=2,
        )
    )


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="跨仓库代理规范、CI 门禁与容器运行时基线巡检及受控同步脚本"
    )
    parser.add_argument(
        "--source",
        default=str(Path(__file__).resolve().parent.parent),
        help="上游规范源仓库根目录（默认本脚本所在提示词库根目录）",
    )
    parser.add_argument(
        "--target",
        action="append",
        required=True,
        help="目标仓库路径（可多次指定）",
    )
    parser.add_argument(
        "--apply-agents",
        action="store_true",
        help="受控同步 AGENTS.md（缺失时创建，存在时先做未提交改动与定制段预检并备份旧稿至 .tmp/archive/）",
    )
    parser.add_argument(
        "--force-replace",
        action="store_true",
        help="配合 --apply-agents 使用：允许替换未加标记块的额外章节",
    )
    parser.add_argument(
        "--show-diff",
        action="store_true",
        help="文本模式下附带输出 AGENTS.md 差异摘要",
    )
    parser.add_argument("--json", action="store_true", help="输出 JSON 格式报告")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(sys.argv[1:] if argv is None else argv)
    source_root = Path(args.source).resolve()
    source_agents = source_root / "AGENTS.md"
    if not source_agents.is_file():
        print(f"错误：规范源缺少 AGENTS.md: {source_agents}", file=sys.stderr)
        return 2

    if args.force_replace and not args.apply_agents:
        print("错误：--force-replace 必须配合 --apply-agents 使用", file=sys.stderr)
        return 2

    target_roots: list[Path] = []
    for raw_target in args.target:
        resolved = Path(raw_target).resolve()
        if not resolved.is_dir():
            print(f"错误：目标仓库目录不存在: {resolved}", file=sys.stderr)
            return 2
        target_roots.append(resolved)

    all_findings: list[Finding] = []
    summaries: list[dict[str, Any]] = []
    diffs: dict[str, str] = {}

    for target_root in target_roots:
        findings, summary = inspect_target(
            source_agents,
            target_root,
            apply_agents=args.apply_agents,
            force_replace=args.force_replace,
        )
        all_findings.extend(findings)
        summaries.append(summary)
        if args.show_diff and not summary["agents"]["in_sync"]:
            diffs[summary["name"]] = build_diff_preview(
                source_agents, target_root / "AGENTS.md"
            )

    payload = {
        "source": str(source_root),
        "target_count": len(target_roots),
        "finding_count": len(all_findings),
        "targets": summaries,
        "findings": [asdict(item) for item in all_findings],
    }

    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(
            f"巡检完成：{len(target_roots)} 个目标仓，检出 {len(all_findings)} 项漂移/缺口。"
        )
        for item in all_findings:
            print(
                f"- [{item.severity}][{item.rule}] {item.target}/{item.path}: "
                f"{item.message}\n  修复建议: {item.hint}"
            )
        for name, diff_text in diffs.items():
            if diff_text:
                print(f"\n--- AGENTS.md 差异预览 ({name}) ---\n{diff_text}")

    return 1 if all_findings else 0


if __name__ == "__main__":
    raise SystemExit(main())
