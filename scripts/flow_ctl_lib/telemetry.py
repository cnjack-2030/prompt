"""只读脱敏遥测采集器（历史台账、Git 故障热点与可选本地 Agent 工具调用统计）。"""

from __future__ import annotations

import json
import re
from collections import Counter
from pathlib import Path
from typing import Any

from .workspace import run_git

FIX_OR_REVERT_RE = re.compile(
    r"^(?:fix|hotfix|revert)(?:\([^)]*\))?:|\brevert\b", re.IGNORECASE
)
TOOL_NAME_KEYS = ("tool_name", "tool", "name")
DURATION_KEYS = ("duration_ms", "elapsed_ms", "latency_ms")


def _scan_tmp_ledgers(repo: Path) -> dict[str, Any]:
    tmp_dir = repo / ".tmp"
    recurring_defects: list[str] = []
    hardening_candidates: list[str] = []
    seen_defects: set[str] = set()
    seen_candidates: set[str] = set()
    ledger_count = 0
    blocked_items = 0
    total_retries = 0

    if not tmp_dir.is_dir() or tmp_dir.is_symlink():
        return {
            "ledger_count": 0,
            "blocked_items": 0,
            "total_retries": 0,
            "recurring_defects": [],
            "hardening_candidates": [],
        }

    for path in sorted(tmp_dir.rglob("*.json")):
        if path.is_symlink():
            continue
        low = path.name.lower()
        if "flow_state" not in low and "task_plan" not in low:
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            continue
        if not isinstance(data, dict):
            continue
        ledger_count += 1

        # 兼容 flow_state.json 与旧版 task_plan.json
        containers = [data]
        if isinstance(data.get("plan_state"), dict):
            containers.append(data["plan_state"])

        for container in containers:
            for item in container.get("recurring_defects") or []:
                if (
                    isinstance(item, str)
                    and (clean := item.strip())
                    and clean not in seen_defects
                ):
                    seen_defects.add(clean)
                    recurring_defects.append(clean)
            for item in container.get("hardening_candidates") or []:
                if (
                    isinstance(item, str)
                    and (clean := item.strip())
                    and clean not in seen_candidates
                ):
                    seen_candidates.add(clean)
                    hardening_candidates.append(clean)

        for card in data.get("task_items") or []:
            if not isinstance(card, dict):
                continue
            if card.get("status") == "BLOCKED":
                blocked_items += 1
            fc = card.get("fail_count")
            if isinstance(fc, int) and not isinstance(fc, bool):
                total_retries += max(0, fc)

        for info in (data.get("stage_states") or {}).values():
            if isinstance(info, dict):
                if info.get("status") == "BLOCKED":
                    blocked_items += 1
                attempts = info.get("attempts")
                if isinstance(attempts, int) and attempts > 1:
                    total_retries += attempts - 1

    return {
        "ledger_count": ledger_count,
        "blocked_items": blocked_items,
        "total_retries": total_retries,
        "recurring_defects": recurring_defects,
        "hardening_candidates": hardening_candidates,
    }


def _scan_git_hotspots(repo: Path, since_days: int) -> dict[str, Any]:
    if not (repo / ".git").exists():
        return {"commit_count": 0, "fix_or_revert_count": 0, "hot_files": []}

    log_proc = run_git(
        repo,
        "log",
        f"--since={since_days}.days",
        "--pretty=format:%s",
    )
    subjects = (
        [line.strip() for line in log_proc.stdout.splitlines() if line.strip()]
        if log_proc.returncode == 0
        else []
    )
    fix_count = sum(1 for s in subjects if FIX_OR_REVERT_RE.search(s))

    files_proc = run_git(
        repo,
        "log",
        f"--since={since_days}.days",
        "--name-only",
        "--pretty=format:",
    )
    churn: Counter[str] = Counter()
    if files_proc.returncode == 0:
        for line in files_proc.stdout.splitlines():
            clean = line.strip()
            if clean:
                churn[clean] += 1

    return {
        "commit_count": len(subjects),
        "fix_or_revert_count": fix_count,
        "hot_files": [
            {"path": path, "touches": count} for path, count in churn.most_common(10)
        ],
    }


def _extract_tool_record(obj: Any) -> tuple[str | None, float | None, bool]:
    """从单条脱敏事件对象中提取工具名、耗时(ms)与是否失败；不读取参数与载荷正文。"""
    if not isinstance(obj, dict):
        return None, None, False
    tool_name: str | None = None
    for key in TOOL_NAME_KEYS:
        val = obj.get(key)
        if isinstance(val, str) and val.strip() and len(val) <= 80:
            tool_name = val.strip()
            break
    if tool_name is None and isinstance(obj.get("function"), dict):
        fn_name = obj["function"].get("name")
        if isinstance(fn_name, str) and fn_name.strip() and len(fn_name) <= 80:
            tool_name = fn_name.strip()
    if tool_name is None:
        return None, None, False

    duration: float | None = None
    for key in DURATION_KEYS:
        val = obj.get(key)
        if isinstance(val, (int, float)) and not isinstance(val, bool) and val >= 0:
            duration = float(val)
            break

    failed = (
        obj.get("is_error") is True
        or obj.get("ok") is False
        or str(obj.get("status", "")).lower() in ("error", "failed", "timeout")
        or (isinstance(obj.get("exit_code"), int) and obj["exit_code"] != 0)
    )
    return tool_name, duration, failed


def _iter_tool_records(obj: Any) -> list[tuple[str, float | None, bool]]:
    """兼容顶层记录与嵌套 tool_calls / message.content(tool_use) 块，仅返回脱敏统计元组。"""
    if not isinstance(obj, dict):
        return []
    out: list[tuple[str, float | None, bool]] = []
    name, duration, failed = _extract_tool_record(obj)
    if name is not None:
        out.append((name, duration, failed))
    for container_key in ("tool_calls", "content"):
        items = obj.get(container_key)
        if isinstance(items, list):
            for entry in items:
                if (
                    container_key == "content"
                    and isinstance(entry, dict)
                    and entry.get("type")
                    not in ("tool_use", "tool_call", "tool_result")
                ):
                    continue
                n, d, f = _extract_tool_record(entry)
                if n is not None:
                    out.append((n, d, f))
    msg = obj.get("message")
    if isinstance(msg, dict):
        out.extend(_iter_tool_records(msg))
    return out


def _scan_agent_logs(log_dirs: list[Path]) -> dict[str, Any]:
    """只读聚合本地 Agent JSONL 日志的工具调用频次、总耗时与失败率（绝不导出正文或参数）。"""
    call_counts: Counter[str] = Counter()
    fail_counts: Counter[str] = Counter()
    total_ms: dict[str, float] = {}
    scanned_files = 0
    parsed_events = 0

    for root in log_dirs:
        if not root.exists():
            continue
        files = [root] if root.is_file() else sorted(root.rglob("*.jsonl"))
        for file_path in files:
            if file_path.is_symlink() or not file_path.is_file():
                continue
            scanned_files += 1
            try:
                text = file_path.read_text(encoding="utf-8", errors="ignore")
            except OSError:
                continue
            for raw_line in text.splitlines():
                stripped = raw_line.strip()
                if not stripped or not stripped.startswith("{"):
                    continue
                try:
                    record = json.loads(stripped)
                except json.JSONDecodeError:
                    continue
                for tool_name, duration, failed in _iter_tool_records(record):
                    parsed_events += 1
                    call_counts[tool_name] += 1
                    if failed:
                        fail_counts[tool_name] += 1
                    if duration is not None:
                        total_ms[tool_name] = total_ms.get(tool_name, 0.0) + duration

    tools_summary = []
    for name, calls in call_counts.most_common(15):
        fails = fail_counts.get(name, 0)
        ms = round(total_ms.get(name, 0.0), 1)
        tools_summary.append(
            {
                "tool": name,
                "calls": calls,
                "failures": fails,
                "fail_rate": round(fails / calls, 3) if calls else 0.0,
                "total_ms": ms,
                "avg_ms": round(ms / calls, 1) if calls else 0.0,
            }
        )
    tools_summary.sort(key=lambda r: (-r["total_ms"], -r["failures"], -r["calls"]))
    return {
        "scanned_files": scanned_files,
        "parsed_events": parsed_events,
        "tools": tools_summary,
    }


def collect_telemetry(
    repo: Path,
    *,
    since_days: int = 30,
    agent_log_dirs: list[Path] | None = None,
) -> dict[str, Any]:
    return {
        "repo": str(repo.resolve()),
        "since_days": since_days,
        "ledgers": _scan_tmp_ledgers(repo),
        "git": _scan_git_hotspots(repo, since_days),
        "agent_logs": _scan_agent_logs(agent_log_dirs or []),
    }
