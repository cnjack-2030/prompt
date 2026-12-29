#!/usr/bin/env python3
"""端到端确定性编排控制面 CLI（仅依赖 Python 3 标准库）。

将多阶段编排中易出错的机械守卫统一收口为确定性命令：
- doctor: 启动体检与 L0→L3 放手级别硬准入校验
- init: 初始化 .tmp/flow_state.json，捕获 avoid_paths 与 workspace_snapshot
- verify-workspace / refresh-snapshot: 防越界与断点续跑哈希校验
- backup / rollback / drop-backup: 批/卡前安全备份与零残留精准还原（禁 git clean）
- stage / finish / defect / queue / brief: 状态机流转、异步红线审批队列与脱敏晨报
- telemetry: 只读脱敏遥测聚合（历史台账、Git 故障热点与可选本地 Agent 工具调用统计）

退出码：0 通过；1 守卫阻断或校验检出问题；2 参数错误或状态文件不可读。
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

if __package__:
    from .flow_ctl_lib import (
        APPROVAL_CATEGORIES,
        APPROVAL_DECISIONS,
        ARCH_BOUNDARY_MODES,
        AUTONOMY_LEVELS,
        MODES,
        STAGE_STATUSES,
        STAGES,
        FlowError,
    )
    from .flow_ctl_lib.state import (
        add_approval,
        finish_flow,
        init_flow,
        load_state,
        record_learning,
        render_brief,
        resolve_approval,
        run_doctor,
        save_state,
        transition_stage,
    )
    from .flow_ctl_lib.telemetry import collect_telemetry
    from .flow_ctl_lib.workspace import (
        capture_workspace_snapshot,
        create_backup,
        diff_workspace_snapshot,
        resolve_tmp_output_path,
        restore_backup,
        update_snapshot_for_paths,
    )
else:
    _SCRIPT_DIR = str(Path(__file__).resolve().parent)
    if _SCRIPT_DIR not in sys.path:
        sys.path.insert(0, _SCRIPT_DIR)
    from flow_ctl_lib import (
        APPROVAL_CATEGORIES,
        APPROVAL_DECISIONS,
        ARCH_BOUNDARY_MODES,
        AUTONOMY_LEVELS,
        MODES,
        STAGE_STATUSES,
        STAGES,
        FlowError,
    )
    from flow_ctl_lib.state import (
        add_approval,
        finish_flow,
        init_flow,
        load_state,
        record_learning,
        render_brief,
        resolve_approval,
        run_doctor,
        save_state,
        transition_stage,
    )
    from flow_ctl_lib.telemetry import collect_telemetry
    from flow_ctl_lib.workspace import (
        capture_workspace_snapshot,
        create_backup,
        diff_workspace_snapshot,
        resolve_tmp_output_path,
        restore_backup,
        update_snapshot_for_paths,
    )


def _emit(payload: Any, as_json: bool) -> None:
    if as_json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    elif isinstance(payload, str):
        print(payload, end="" if payload.endswith("\n") else "\n")
    else:
        print(json.dumps(payload, ensure_ascii=False, indent=2))


def _resolve_repo(raw: str) -> Path:
    repo = Path(raw).resolve()
    if not repo.is_dir():
        raise FlowError(f"仓库目录不存在: {repo}", exit_code=2)
    return repo


def _cmd_doctor(args: argparse.Namespace) -> int:
    repo = _resolve_repo(args.repo)
    report = run_doctor(
        repo,
        mode=args.mode,
        level=args.level,
        expected_branch=args.expected_branch,
        arch_boundary=args.arch_boundary,
    )
    if args.json:
        _emit(report, True)
    else:
        status = "通过" if report["ok"] else f"失败（{len(report['issues'])} 项）"
        print(
            f"启动体检{status}：mode={report['mode']} level={report['level']} "
            f"branch={report.get('branch')} dirty={len(report.get('dirty_paths', []))}"
        )
        for item in report["issues"]:
            print(f"- [{item['rule']}] {item['message']}｜建议：{item['hint']}")
    return 0 if report["ok"] else 1


def _cmd_init(args: argparse.Namespace) -> int:
    repo = _resolve_repo(args.repo)
    stages = [s.strip() for s in args.stages.split(",") if s.strip()]
    state = init_flow(
        repo,
        stages=stages,
        mode=args.mode,
        level=args.level,
        l3_paths=args.l3_path,
        arch_boundary=args.arch_boundary,
    )
    _emit(state, args.json)
    return 0


def _cmd_verify_workspace(args: argparse.Namespace) -> int:
    repo = _resolve_repo(args.repo)
    state = load_state(repo)
    diff = diff_workspace_snapshot(
        repo,
        state["workspace_snapshot"],
        state.get("avoid_paths", []),
        allowed_paths=args.allowed or None,
    )
    active_backups = sorted(state.get("active_backups", {}).keys())
    head_blocked = diff["head_changed"] and not args.allow_head_move
    backup_blocked = bool(active_backups) and not args.allow_active_backups
    ok = (
        not head_blocked
        and not diff["avoid_touched"]
        and not diff["out_of_scope"]
        and not backup_blocked
    )
    payload = {
        "ok": ok,
        "active_backups": active_backups,
        **diff,
    }
    _emit(payload, args.json)
    return 0 if ok else 1


def _cmd_refresh_snapshot(args: argparse.Namespace) -> int:
    repo = _resolve_repo(args.repo)
    state = load_state(repo)
    diff = diff_workspace_snapshot(
        repo, state["workspace_snapshot"], state.get("avoid_paths", [])
    )
    if diff["avoid_touched"] and not args.ack_external:
        raise FlowError(
            f"avoid_paths 发生变化 {diff['avoid_touched']}，拒绝刷新快照（确认由用户授权外部变动后才可加 --ack-external）"
        )
    state["workspace_snapshot"] = capture_workspace_snapshot(repo)
    save_state(repo, state)
    _emit({"ok": True, "workspace_snapshot": state["workspace_snapshot"]}, args.json)
    return 0


def _cmd_backup(args: argparse.Namespace) -> int:
    repo = _resolve_repo(args.repo)
    state = load_state(repo)
    entry = create_backup(
        repo,
        backup_id=args.id,
        raw_allowed=args.path,
        avoid_paths=state.get("avoid_paths", []),
        active_backups=state.get("active_backups", {}),
    )
    state["active_backups"][args.id] = entry
    save_state(repo, state)
    _emit(entry, args.json)
    return 0


def _cmd_rollback(args: argparse.Namespace) -> int:
    repo = _resolve_repo(args.repo)
    state = load_state(repo)
    backups: dict[str, Any] = state.get("active_backups", {})
    if args.id not in backups:
        raise FlowError(f"未找到活跃快照 '{args.id}'", exit_code=2)
    entry = backups[args.id]
    result = restore_backup(
        repo,
        entry,
        state.get("avoid_paths", []),
        state["workspace_snapshot"],
    )
    del backups[args.id]
    state["workspace_snapshot"] = update_snapshot_for_paths(
        repo, state["workspace_snapshot"], entry["allowed_paths"], update_head=False
    )
    save_state(repo, state)
    _emit({"ok": True, "id": args.id, **result}, args.json)
    return 0


def _cmd_drop_backup(args: argparse.Namespace) -> int:
    repo = _resolve_repo(args.repo)
    state = load_state(repo)
    backups: dict[str, Any] = state.get("active_backups", {})
    if args.id not in backups:
        raise FlowError(f"未找到活跃快照 '{args.id}'", exit_code=2)
    entry = backups[args.id]
    del backups[args.id]
    state["workspace_snapshot"] = update_snapshot_for_paths(
        repo, state["workspace_snapshot"], entry["allowed_paths"], update_head=True
    )
    save_state(repo, state)
    _emit({"ok": True, "dropped": args.id}, args.json)
    return 0


def _cmd_stage(args: argparse.Namespace) -> int:
    repo = _resolve_repo(args.repo)
    state = transition_stage(
        repo,
        stage_name=args.name,
        status=args.status,
        artifact=args.artifact,
        note=args.note,
    )
    _emit(
        {
            "ok": True,
            "current_stage": state["current_stage"],
            "stage": state["stage_states"][args.name],
        },
        args.json,
    )
    return 0


def _cmd_finish(args: argparse.Namespace) -> int:
    repo = _resolve_repo(args.repo)
    state = finish_flow(repo)
    _emit({"ok": True, "run_id": state["run_id"], "finished": True}, args.json)
    return 0


def _cmd_defect(args: argparse.Namespace) -> int:
    repo = _resolve_repo(args.repo)
    state = record_learning(repo, kind=args.kind, item=args.item)
    _emit(
        {
            "ok": True,
            "recurring_defects": state["recurring_defects"],
            "hardening_candidates": state["hardening_candidates"],
        },
        args.json,
    )
    return 0


def _cmd_queue(args: argparse.Namespace) -> int:
    repo = _resolve_repo(args.repo)
    if args.action == "add":
        item = add_approval(
            repo,
            stage=args.stage,
            category=args.category,
            target=args.target,
            summary=args.summary,
            reason=args.reason,
            recommendation=args.recommendation,
        )
        _emit(item, args.json)
        return 0
    if args.action == "resolve":
        item = resolve_approval(
            repo,
            approval_id=args.id,
            status=args.status,
            resolution=args.resolution,
        )
        _emit(item, args.json)
        return 0
    state = load_state(repo)
    items = state.get("approval_queue", [])
    if args.pending_only:
        items = [i for i in items if i.get("status") == "PENDING"]
    _emit(items, args.json)
    return 0


def _cmd_brief(args: argparse.Namespace) -> int:
    repo = _resolve_repo(args.repo)
    state = load_state(repo)
    text = render_brief(state)
    if args.out:
        out_path = resolve_tmp_output_path(repo, args.out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(text, encoding="utf-8")
    _emit({"brief": text} if args.json else text, args.json)
    return 0


def _cmd_telemetry(args: argparse.Namespace) -> int:
    repo = _resolve_repo(args.repo)
    if args.since_days <= 0:
        raise FlowError("--since-days 须为正整数", exit_code=2)
    log_dirs = [Path(p).expanduser().resolve() for p in (args.agent_log or [])]
    report = collect_telemetry(
        repo, since_days=args.since_days, agent_log_dirs=log_dirs
    )
    _emit(report, args.json)
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="端到端确定性编排控制面 CLI")
    sub = parser.add_subparsers(dest="command", required=True)

    def add_common(p: argparse.ArgumentParser) -> None:
        p.add_argument("--repo", default=".", help="目标仓库根目录（默认当前目录）")
        p.add_argument("--json", action="store_true", help="输出 JSON 格式")

    p_doc = sub.add_parser("doctor", help="启动体检与放手级别准入校验")
    add_common(p_doc)
    p_doc.add_argument("--mode", choices=MODES, default="main")
    p_doc.add_argument("--level", choices=AUTONOMY_LEVELS, default="L0")
    p_doc.add_argument("--expected-branch", help="期望所在分支名")
    p_doc.add_argument(
        "--arch-boundary",
        choices=ARCH_BOUNDARY_MODES,
        default="auto",
        help="L2/L3 架构边界校验方式（auto 自动识别 .arch-rules.json 或原生边界；native 显式声明原生边界）",
    )
    p_doc.set_defaults(func=_cmd_doctor)

    p_init = sub.add_parser("init", help="初始化流水线状态与工作区快照")
    add_common(p_init)
    p_init.add_argument(
        "--stages",
        default=",".join(STAGES),
        help=f"逗号分隔的阶段列表（默认 {','.join(STAGES)}）",
    )
    p_init.add_argument("--mode", choices=MODES, default="main")
    p_init.add_argument("--level", choices=AUTONOMY_LEVELS, default="L0")
    p_init.add_argument(
        "--l3-path", nargs="+", action="extend", help="L3 受控自主合入白名单路径"
    )
    p_init.add_argument(
        "--arch-boundary",
        choices=ARCH_BOUNDARY_MODES,
        default="auto",
        help="L2/L3 架构边界校验方式（默认 auto）",
    )
    p_init.set_defaults(func=_cmd_init)

    p_ver = sub.add_parser("verify-workspace", help="防越界与续跑工作区哈希校验")
    add_common(p_ver)
    p_ver.add_argument(
        "--allowed", nargs="+", action="extend", help="本次允许改动的仓内路径"
    )
    p_ver.add_argument("--allow-head-move", action="store_true")
    p_ver.add_argument("--allow-active-backups", action="store_true")
    p_ver.set_defaults(func=_cmd_verify_workspace)

    p_ref = sub.add_parser("refresh-snapshot", help="合法提交或确认后刷新工作区快照")
    add_common(p_ref)
    p_ref.add_argument("--ack-external", action="store_true")
    p_ref.set_defaults(func=_cmd_refresh_snapshot)

    p_bk = sub.add_parser("backup", help="对指定写范围建立批前快照")
    add_common(p_bk)
    p_bk.add_argument("--id", required=True, help="批次或任务卡唯一标识")
    p_bk.add_argument(
        "--path", nargs="+", action="extend", required=True, help="写范围路径"
    )
    p_bk.set_defaults(func=_cmd_backup)

    p_rb = sub.add_parser("rollback", help="按批前快照精确回退并清理新建文件")
    add_common(p_rb)
    p_rb.add_argument("--id", required=True, help="待回退的快照标识")
    p_rb.set_defaults(func=_cmd_rollback)

    p_db = sub.add_parser("drop-backup", help="过审后释放活跃快照并刷新工作区基准")
    add_common(p_db)
    p_db.add_argument("--id", required=True, help="待释放的快照标识")
    p_db.set_defaults(func=_cmd_drop_backup)

    p_st = sub.add_parser("stage", help="流转阶段状态")
    add_common(p_st)
    p_st.add_argument("--name", choices=STAGES, required=True)
    p_st.add_argument("--status", choices=STAGE_STATUSES, required=True)
    p_st.add_argument("--artifact", help="本阶段关键产物路径")
    p_st.add_argument("--note", help="状态说明")
    p_st.set_defaults(func=_cmd_stage)

    p_fin = sub.add_parser("finish", help="核验全部阶段与审批清空后结束流水线")
    add_common(p_fin)
    p_fin.set_defaults(func=_cmd_finish)

    p_def = sub.add_parser("defect", help="登记高频缺陷或机械化硬化候选")
    add_common(p_def)
    p_def.add_argument(
        "--kind", choices=("recurring_defect", "hardening_candidate"), required=True
    )
    p_def.add_argument("--item", required=True)
    p_def.set_defaults(func=_cmd_defect)

    p_q = sub.add_parser("queue", help="管理异步高危审批队列")
    q_sub = p_q.add_subparsers(dest="action", required=True)

    p_qa = q_sub.add_parser("add", help="追加待审批红线项")
    add_common(p_qa)
    p_qa.add_argument("--stage", choices=STAGES, required=True)
    p_qa.add_argument("--category", choices=APPROVAL_CATEGORIES, required=True)
    p_qa.add_argument("--target", required=True)
    p_qa.add_argument("--summary", required=True)
    p_qa.add_argument("--reason", required=True)
    p_qa.add_argument("--recommendation", required=True)
    p_qa.set_defaults(func=_cmd_queue)

    p_qr = q_sub.add_parser("resolve", help="登记用户裁决结果")
    add_common(p_qr)
    p_qr.add_argument("--id", required=True)
    p_qr.add_argument("--status", choices=APPROVAL_DECISIONS, required=True)
    p_qr.add_argument("--resolution", required=True)
    p_qr.set_defaults(func=_cmd_queue)

    p_ql = q_sub.add_parser("list", help="列出审批队列")
    add_common(p_ql)
    p_ql.add_argument("--pending-only", action="store_true")
    p_ql.set_defaults(func=_cmd_queue)

    p_br = sub.add_parser("brief", help="生成脱敏流水线晨报/交付摘要")
    add_common(p_br)
    p_br.add_argument("--out", help="可选输出文件路径（如 .tmp/flow_brief.md）")
    p_br.set_defaults(func=_cmd_brief)

    p_tel = sub.add_parser("telemetry", help="只读采集脱敏历史遥测与慢工具统计")
    add_common(p_tel)
    p_tel.add_argument("--since-days", type=int, default=30)
    p_tel.add_argument(
        "--agent-log",
        nargs="+",
        action="extend",
        help="显式指定本地 Agent 日志目录或 jsonl 文件",
    )
    p_tel.set_defaults(func=_cmd_telemetry)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except FlowError as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return exc.exit_code


if __name__ == "__main__":
    raise SystemExit(main())
