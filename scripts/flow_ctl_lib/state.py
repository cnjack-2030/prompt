"""端到端流水线状态机、准入体检、异步审批队列与脱敏晨报（仅依赖 Python 3 标准库）。"""

from __future__ import annotations

import json
import os
import shutil
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from . import (
    APPROVAL_CATEGORIES,
    APPROVAL_DECISIONS,
    ARCH_BOUNDARY_MODES,
    AUTONOMY_LEVELS,
    MODES,
    STAGE_LABELS,
    STAGE_STATUSES,
    STAGES,
    FlowError,
)
from .workspace import (
    capture_workspace_snapshot,
    detect_default_branch,
    diff_workspace_snapshot,
    get_current_branch,
    get_git_head,
    is_tmp_ignored,
    list_dirty_files,
    list_staged_paths,
    parse_repo_path,
)

STATE_REL_PATH = ".tmp/flow_state.json"
ARCHIVE_REL_DIR = ".tmp/flow_archive"


def utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def state_file(repo: Path) -> Path:
    return repo / STATE_REL_PATH


def load_state(repo: Path) -> dict[str, Any]:
    path = state_file(repo)
    if not path.is_file():
        raise FlowError(
            f"未找到流水线控制状态 {STATE_REL_PATH}，请先运行 flow_ctl.py init",
            exit_code=2,
        )
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise FlowError(f"无法读取 {STATE_REL_PATH}: {exc}", exit_code=2) from exc
    if not isinstance(data, dict) or data.get("version") != 1:
        raise FlowError(f"{STATE_REL_PATH} 结构无效或版本不受支持", exit_code=2)
    return data


def save_state(repo: Path, state: dict[str, Any]) -> None:
    path = state_file(repo)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_suffix(".json.tmp")
    tmp_path.write_text(
        json.dumps(state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    os.replace(tmp_path, path)


def _has_local_verify_gate(repo: Path) -> bool:
    scripts_dir = repo / "scripts"
    if not scripts_dir.is_dir():
        return False
    return any(
        p.is_file()
        and p.suffix in (".sh", ".py")
        and any(tok in p.name.lower() for tok in ("verify", "gate", "ci", "check"))
        for p in scripts_dir.iterdir()
    )


def _detect_arch_boundary(repo: Path) -> str | None:
    """识别仓库已具备的架构边界强制机制：.arch-rules.json 或语言原生边界。"""
    if (repo / ".arch-rules.json").is_file():
        return "arch_lint"
    cargo_toml = repo / "Cargo.toml"
    if cargo_toml.is_file():
        try:
            if "[workspace]" in cargo_toml.read_text(encoding="utf-8", errors="ignore"):
                return "rust_workspace"
        except OSError:
            pass
    if (repo / "go.mod").is_file() and (repo / "internal").is_dir():
        return "go_internal"
    native_configs = (
        ".dependency-cruiser.js",
        ".dependency-cruiser.cjs",
        ".dependency-cruiser.mjs",
        ".dependency-cruiser.json",
        ".importlinter",
        "tach.toml",
    )
    for name in native_configs:
        if (repo / name).is_file():
            return f"native:{name}"
    return None


def run_doctor(
    repo: Path,
    *,
    mode: str = "main",
    level: str = "L0",
    expected_branch: str | None = None,
    arch_boundary: str = "auto",
) -> dict[str, Any]:
    """只读启动体检与 L0→L3 准入检查。"""
    if mode not in MODES:
        raise FlowError(f"非法 mode '{mode}'，可选 {MODES}", exit_code=2)
    if level not in AUTONOMY_LEVELS:
        raise FlowError(f"非法 level '{level}'，可选 {AUTONOMY_LEVELS}", exit_code=2)
    if arch_boundary not in ARCH_BOUNDARY_MODES:
        raise FlowError(
            f"非法 arch_boundary '{arch_boundary}'，可选 {ARCH_BOUNDARY_MODES}",
            exit_code=2,
        )

    issues: list[dict[str, str]] = []
    if not (repo / ".git").exists():
        issues.append(
            {
                "rule": "git-missing",
                "message": "目标目录不是 Git 仓库",
                "hint": "请在已初始化 Git 的项目根目录运行",
            }
        )
        return {"ok": False, "mode": mode, "level": level, "issues": issues}

    head = get_git_head(repo)
    branch = get_current_branch(repo)
    default_branch = detect_default_branch(repo)
    tmp_ignored = is_tmp_ignored(repo)
    staged = list_staged_paths(repo)
    dirty = list_dirty_files(repo)

    if head is None:
        issues.append(
            {
                "rule": "no-head",
                "message": "仓库缺少有效 HEAD 提交",
                "hint": "请先建立至少一次基线提交后再启动流水线",
            }
        )
    if branch is None:
        issues.append(
            {
                "rule": "detached-head",
                "message": "当前处于 detached HEAD 状态",
                "hint": "请先切换至明确分支后再启动流水线",
            }
        )
    if not tmp_ignored:
        issues.append(
            {
                "rule": "tmp-not-ignored",
                "message": ".tmp/ 未被 .gitignore 忽略，存在临时控制文件入库风险",
                "hint": "请在 .gitignore 中添加 .tmp/ 后重试",
            }
        )
    if staged:
        issues.append(
            {
                "rule": "staged-not-empty",
                "message": f"暂存区非空（共 {len(staged)} 个文件）",
                "hint": "请先提交或取消暂存，避免与后续精准提交混淆",
            }
        )

    if branch is not None:
        if mode == "main" and branch != default_branch:
            issues.append(
                {
                    "rule": "branch-mismatch",
                    "message": f"main 模式须在默认主分支 '{default_branch}' 运行，当前为 '{branch}'",
                    "hint": "切回默认主分支，或在获授权隔离分支模式加 --mode branch",
                }
            )
        elif mode == "branch" and branch == default_branch:
            issues.append(
                {
                    "rule": "branch-on-default",
                    "message": f"branch 模式（L1–L3 无人值守）禁止直接在默认主分支 '{default_branch}' 运行",
                    "hint": "请先由用户授权并切出专用工作分支（如 autopilot/<日期>-<主题>）",
                }
            )
        if expected_branch and branch != expected_branch:
            issues.append(
                {
                    "rule": "expected-branch-mismatch",
                    "message": f"当前分支 '{branch}' 与期望分支 '{expected_branch}' 不一致",
                    "hint": f"请核对并切至目标分支 '{expected_branch}'",
                }
            )

    if level in ("L1", "L2", "L3") and mode != "branch":
        issues.append(
            {
                "rule": "autonomy-requires-branch",
                "message": f"放手级别 {level} 必须在隔离工作分支运行（--mode branch）",
                "hint": "切出专用分支并以 --mode branch 启动，或降级为 L0",
            }
        )
    if level in ("L1", "L2", "L3") and not _has_local_verify_gate(repo):
        issues.append(
            {
                "rule": "missing-local-verify-gate",
                "message": f"放手级别 {level} 缺少本地统一等价 CI 验证脚本（scripts/*verify*/*gate*/*check*）",
                "hint": "先执行阶段「门禁与自证」补齐本地等价 CI 脚本并跑通正反冒烟，或降级为 L0",
            }
        )
    detected_arch = _detect_arch_boundary(repo)
    if level in ("L2", "L3"):
        if arch_boundary == "arch_lint" and detected_arch != "arch_lint":
            issues.append(
                {
                    "rule": "missing-arch-rules",
                    "message": f"放手级别 {level} 在 arch_lint 模式下缺少 .arch-rules.json",
                    "hint": "补齐 .arch-rules.json，或改用 --arch-boundary auto/native",
                }
            )
        elif arch_boundary == "auto" and detected_arch is None:
            issues.append(
                {
                    "rule": "missing-arch-boundary",
                    "message": f"放手级别 {level} 未检测到架构边界门禁（.arch-rules.json 或原生边界）",
                    "hint": "落盘 .arch-rules.json；若已由语言原生工具强制边界请显式传 --arch-boundary native，或降级至 L1",
                }
            )

    return {
        "ok": not issues,
        "mode": mode,
        "level": level,
        "arch_boundary": detected_arch
        or ("native:explicit" if arch_boundary == "native" else None),
        "head": head,
        "branch": branch,
        "default_branch": default_branch,
        "tmp_ignored": tmp_ignored,
        "staged_count": len(staged),
        "dirty_paths": dirty,
        "issues": issues,
    }


def init_flow(
    repo: Path,
    *,
    stages: list[str],
    mode: str = "main",
    level: str = "L0",
    l3_paths: list[str] | None = None,
    arch_boundary: str = "auto",
) -> dict[str, Any]:
    """初始化新流水线控制面，归档已完结旧状态，拒绝覆盖未完结状态。"""
    if not stages:
        raise FlowError("必须指定至少一个阶段", exit_code=2)
    invalid = [s for s in stages if s not in STAGES]
    if invalid:
        raise FlowError(f"包含未知阶段 {invalid}，可选 {STAGES}", exit_code=2)
    if len(set(stages)) != len(stages):
        raise FlowError("阶段列表不得重复", exit_code=2)

    if level == "L3":
        if not l3_paths:
            raise FlowError(
                "L3 受控自主合入必须通过 --l3-path 显式声明低爆炸半径白名单路径"
            )
        for p in l3_paths:
            parse_repo_path(p, "l3_whitelist_paths")

    existing = state_file(repo)
    archived_prev: str | None = None
    if existing.is_file():
        old = load_state(repo)
        if not old.get("finished", False):
            raise FlowError(
                f"检测到未完结的流水线 {STATE_REL_PATH}（run_id={old.get('run_id')}），"
                "请先运行 verify-workspace 断点续跑，禁止静默覆盖"
            )
        ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S_%fZ")
        archive_dir = repo / ARCHIVE_REL_DIR / f"run-{old.get('run_id', ts)}"
        archive_dir.mkdir(parents=True, exist_ok=True)
        dst = archive_dir / "flow_state.json"
        shutil.move(str(existing), str(dst))
        archived_prev = dst.relative_to(repo).as_posix()

    doctor = run_doctor(repo, mode=mode, level=level, arch_boundary=arch_boundary)
    if not doctor["ok"]:
        summary = "; ".join(f"[{i['rule']}] {i['message']}" for i in doctor["issues"])
        raise FlowError(f"启动体检未通过，已拒绝初始化: {summary}")

    snapshot = capture_workspace_snapshot(repo)
    run_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    stage_states = {
        name: {
            "status": "PENDING",
            "attempts": 0,
            "artifact": None,
            "note": None,
            "updated_at": None,
        }
        for name in stages
    }
    state: dict[str, Any] = {
        "version": 1,
        "run_id": run_id,
        "created_at": utc_now(),
        "mode": mode,
        "autonomy_level": level,
        "branch": doctor["branch"],
        "default_branch": doctor["default_branch"],
        "base_head": snapshot["head"],
        "pipeline": stages,
        "current_stage": stages[0],
        "finished": False,
        "avoid_paths": sorted(snapshot["files"].keys()),
        "workspace_snapshot": snapshot,
        "stage_states": stage_states,
        "active_backups": {},
        "approval_queue": [],
        "recurring_defects": [],
        "hardening_candidates": [],
        "l3_whitelist_paths": sorted(l3_paths or []),
        "archived_previous": archived_prev,
    }
    save_state(repo, state)
    return state


def transition_stage(
    repo: Path,
    *,
    stage_name: str,
    status: str,
    artifact: str | None = None,
    note: str | None = None,
) -> dict[str, Any]:
    if status not in STAGE_STATUSES:
        raise FlowError(f"非法阶段状态 '{status}'，可选 {STAGE_STATUSES}", exit_code=2)
    state = load_state(repo)
    stage_states: dict[str, Any] = state["stage_states"]
    if stage_name not in stage_states:
        raise FlowError(
            f"阶段 '{stage_name}' 不在当前流水线 {state['pipeline']} 中", exit_code=2
        )

    if status == "IN_PROGRESS":
        if state.get("active_backups"):
            raise FlowError(
                f"存在未清理的活跃快照 {sorted(state['active_backups'])}，禁止开启新阶段"
            )
        running = [
            name
            for name, info in stage_states.items()
            if name != stage_name and info.get("status") == "IN_PROGRESS"
        ]
        if running:
            raise FlowError(
                f"阶段 {running} 仍在 IN_PROGRESS，请先收口再开启 '{stage_name}'"
            )

    if status == "DONE" and state.get("active_backups"):
        raise FlowError(
            f"存在未释放的活跃快照 {sorted(state['active_backups'])}，无法将 '{stage_name}' 置 DONE"
        )

    entry = stage_states[stage_name]
    if status == "IN_PROGRESS":
        entry["attempts"] = int(entry.get("attempts", 0)) + 1
    entry["status"] = status
    if artifact is not None:
        entry["artifact"] = artifact
    if note is not None:
        entry["note"] = note
    entry["updated_at"] = utc_now()

    state["current_stage"] = stage_name
    if status in ("DONE", "SKIPPED"):
        for candidate in state["pipeline"]:
            if stage_states[candidate]["status"] == "PENDING":
                state["current_stage"] = candidate
                break

    save_state(repo, state)
    return state


def finish_flow(repo: Path) -> dict[str, Any]:
    state = load_state(repo)
    if state.get("active_backups"):
        raise FlowError(
            f"存在未释放活跃快照 {sorted(state['active_backups'])}，无法结束流水线"
        )
    pending_approvals = [
        item["id"]
        for item in state.get("approval_queue", [])
        if item.get("status") == "PENDING"
    ]
    if pending_approvals:
        raise FlowError(
            f"仍有待审批红线项 {pending_approvals}，保持 finished=false 并停报用户"
        )

    incomplete = [
        f"{name}({info['status']})"
        for name, info in state["stage_states"].items()
        if info.get("status") not in ("DONE", "SKIPPED")
    ]
    if incomplete:
        raise FlowError(f"尚有未完成阶段 {', '.join(incomplete)}，无法置 finished=true")

    diff = diff_workspace_snapshot(
        repo, state["workspace_snapshot"], state.get("avoid_paths", [])
    )
    if diff["avoid_touched"]:
        raise FlowError(
            f"检测到 avoid_paths 受损 {diff['avoid_touched']}，拒绝置 finished=true"
        )

    state["finished"] = True
    state["finished_at"] = utc_now()
    state["workspace_snapshot"] = capture_workspace_snapshot(repo)
    save_state(repo, state)
    return state


def add_approval(
    repo: Path,
    *,
    stage: str,
    category: str,
    target: str,
    summary: str,
    reason: str,
    recommendation: str,
) -> dict[str, Any]:
    if category not in APPROVAL_CATEGORIES:
        raise FlowError(
            f"非法审批分类 '{category}'，可选 {APPROVAL_CATEGORIES}", exit_code=2
        )
    state = load_state(repo)
    if stage not in state["stage_states"]:
        raise FlowError(f"阶段 '{stage}' 不在当前流水线中", exit_code=2)
    queue: list[dict[str, Any]] = state["approval_queue"]
    item = {
        "id": f"apr-{len(queue) + 1}",
        "stage": stage,
        "category": category,
        "target": target.strip(),
        "summary": summary.strip(),
        "reason": reason.strip(),
        "recommendation": recommendation.strip(),
        "status": "PENDING",
        "resolution": None,
        "created_at": utc_now(),
    }
    queue.append(item)
    save_state(repo, state)
    return item


def resolve_approval(
    repo: Path, *, approval_id: str, status: str, resolution: str
) -> dict[str, Any]:
    if status not in APPROVAL_DECISIONS:
        raise FlowError(f"裁决状态仅支持 {APPROVAL_DECISIONS}", exit_code=2)
    state = load_state(repo)
    for item in state["approval_queue"]:
        if item["id"] == approval_id:
            item["status"] = status
            item["resolution"] = resolution.strip()
            item["resolved_at"] = utc_now()
            save_state(repo, state)
            return item
    raise FlowError(f"未找到审批项 '{approval_id}'", exit_code=2)


def record_learning(repo: Path, *, kind: str, item: str) -> dict[str, Any]:
    if kind not in ("recurring_defect", "hardening_candidate"):
        raise FlowError(
            "kind 仅支持 recurring_defect 或 hardening_candidate", exit_code=2
        )
    text = item.strip()
    if not text:
        raise FlowError("记录内容不能为空", exit_code=2)
    state = load_state(repo)
    field = (
        "recurring_defects" if kind == "recurring_defect" else "hardening_candidates"
    )
    if text not in state[field]:
        state[field].append(text)
    save_state(repo, state)
    return state


def render_brief(state: dict[str, Any]) -> str:
    """生成脱敏流水线交付/晨报摘要。"""
    lines = [
        f"# 流水线运行简报（{state['run_id']}）",
        "",
        f"- 模式与级别：`{state['mode']}` / `{state['autonomy_level']}`，分支：`{state['branch']}`",
        f"- 完结状态：`{'DONE' if state.get('finished') else 'IN_PROGRESS/PAUSED'}`，当前阶段：`{state.get('current_stage')}`",
        f"- 基线提交：`{state['base_head'][:12]}` → 当前：`{state['workspace_snapshot']['head'][:12]}`",
        f"- 避让他人改动数：`{len(state.get('avoid_paths', []))}`，活跃快照数：`{len(state.get('active_backups', {}))}`",
        "",
        "## 阶段进度",
        "",
    ]
    for name in state["pipeline"]:
        info = state["stage_states"][name]
        label = STAGE_LABELS.get(name, name)
        artifact = f"，产物 `{info['artifact']}`" if info.get("artifact") else ""
        note = f"（{info['note']}）" if info.get("note") else ""
        lines.append(
            f"- **{label}** (`{name}`): `{info['status']}`，尝试 {info['attempts']} 次{artifact}{note}"
        )

    pending = [q for q in state.get("approval_queue", []) if q["status"] == "PENDING"]
    lines.extend(["", f"## 待人工审批队列（{len(pending)} 项）", ""])
    if not pending:
        lines.append("- 无待审批项。")
    else:
        for q in pending:
            lines.append(
                f"- `{q['id']}` [{q['category']}] `{q['target']}`：{q['summary']}｜推荐：{q['recommendation']}"
            )

    defects = state.get("recurring_defects", [])
    candidates = state.get("hardening_candidates", [])
    lines.extend(["", "## 硬化与自进化待办", ""])
    lines.append(f"- 高频缺陷 `recurring_defects`：{len(defects)} 条")
    for d in defects:
        lines.append(f"  - {d}")
    lines.append(f"- 机械化候选 `hardening_candidates`：{len(candidates)} 条")
    for c in candidates:
        lines.append(f"  - {c}")
    return "\n".join(lines) + "\n"
