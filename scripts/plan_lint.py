#!/usr/bin/env python3
"""代码编写台账校验脚本（仅依赖 Python 3 标准库，只读不改台账）。

校验能力：
1. 静态校验：字段与枚举、依赖存在、卡级与批次级无环、批次声明与卡一致、写范围避让他人改动、
   在跑卡前置已满足且零重叠
2. 发车预检（--start）：按给定顺序逐张模拟转入 IN_PROGRESS，核对门禁、前置、重叠、互斥与并发上限
3. 交付层级校验（可选，向后兼容旧台账）：校验 delivery_tier 与 exit_metrics，要求 full_module 显式禁用骨架并提供实质正整数或 true 布尔硬指标

退出码：0 通过；1 检出问题，禁止发车；2 参数错误或台账无法读取。
"""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

KINDS = {"normal", "merge_fix"}
STATUSES = {"TODO", "IN_PROGRESS", "DONE", "BLOCKED", "REPLACED"}
GATES = {"open", "frozen", "suspended"}
DELIVERY_TIERS = {"skeleton", "vertical_slice", "full_module"}
MAX_MERGE_FIX_ATTEMPTS = 2

RepoPath = tuple[str, ...]


class PlanError(Exception):
    """台账字段缺失、类型不符或取值非法。"""


@dataclass(frozen=True)
class Card:
    id: str
    kind: str
    batch: str
    depends_on: tuple[str, ...]
    allowed_paths: tuple[RepoPath, ...]
    verify_scope: tuple[RepoPath, ...]
    mutex_groups: frozenset[str]
    status: str
    delivery_tier: str | None = None
    exit_metrics: dict[str, int | bool] | None = None


@dataclass(frozen=True)
class Plan:
    avoid_paths: tuple[RepoPath, ...]
    core_batches: frozenset[str]
    merged_batches: frozenset[str]
    merge_gate: str
    merge_fix_attempts: int
    max_concurrency: int
    cards: dict[str, Card]

    def running(self) -> list[Card]:
        return [c for c in self.cards.values() if c.status == "IN_PROGRESS"]


def _get(data: Any, key: str, kind: type, where: str) -> Any:
    if not isinstance(data, dict) or key not in data:
        raise PlanError(f"{where} 缺少字段 {key}")
    value = data[key]
    if not isinstance(value, kind) or (kind is int and isinstance(value, bool)):
        raise PlanError(f"{where}.{key} 类型应为 {kind.__name__}")
    return value


def _get_nonempty_str(data: Any, key: str, where: str) -> str:
    value = _get(data, key, str, where)
    if not value.strip():
        raise PlanError(f"{where}.{key} 须为非空字符串")
    return value


def _get_enum(data: Any, key: str, allowed: set[str], where: str) -> str:
    value = _get(data, key, str, where)
    if value not in allowed:
        raise PlanError(f"{where}.{key} 取值 '{value}' 不在 {sorted(allowed)} 中")
    return value


def _get_strings(data: Any, key: str, where: str) -> tuple[str, ...]:
    values = _get(data, key, list, where)
    if not all(isinstance(v, str) and v.strip() for v in values):
        raise PlanError(f"{where}.{key} 只能包含非空字符串")
    return tuple(values)


def _get_paths(data: Any, key: str, where: str) -> tuple[RepoPath, ...]:
    return tuple(
        _parse_path(v, f"{where}.{key}") for v in _get_strings(data, key, where)
    )


def _parse_path(raw: str, where: str) -> RepoPath:
    """解析为路径片段；空元组表示整个仓库。"""
    if raw.startswith("/") or "\\" in raw or any(ch in raw for ch in "*?"):
        raise PlanError(
            f"{where} 的 '{raw}' 须为仓内相对文件或目录，禁止绝对路径与通配符"
        )
    parts = tuple(p for p in raw.split("/") if p not in ("", "."))
    if ".." in parts:
        raise PlanError(f"{where} 的 '{raw}' 禁止包含 '..'")
    return parts


def _parse_exit_metrics(
    item: dict[str, Any], where: str
) -> dict[str, int | bool] | None:
    if item.get("exit_metrics") is None:
        return None
    raw = _get(item, "exit_metrics", dict, where)
    metrics: dict[str, int | bool] = {}
    for key, value in raw.items():
        if not isinstance(key, str) or not key.strip():
            raise PlanError(f"{where}.exit_metrics 键名须为非空字符串")
        if key == "forbid_scaffold":
            if not isinstance(value, bool):
                raise PlanError(f"{where}.exit_metrics.forbid_scaffold 类型应为 bool")
        elif not isinstance(value, bool) and (not isinstance(value, int) or value < 0):
            raise PlanError(f"{where}.exit_metrics.{key} 须为 bool 或非负整数")
        metrics[key] = value
    return metrics


def parse_plan(data: Any) -> Plan:
    state = _get(data, "plan_state", dict, "台账")
    cards: dict[str, Card] = {}
    for idx, item in enumerate(_get(data, "task_items", list, "台账")):
        card_id = _get_nonempty_str(item, "id", f"task_items[{idx}]")
        where = f"卡 {card_id}"
        if card_id in cards:
            raise PlanError(f"{where} 的 id 重复")
        delivery_tier = (
            _get_enum(item, "delivery_tier", DELIVERY_TIERS, where)
            if item.get("delivery_tier") is not None
            else None
        )
        cards[card_id] = Card(
            id=card_id,
            kind=_get_enum(item, "kind", KINDS, where),
            batch=_get_nonempty_str(item, "batch", where),
            depends_on=_get_strings(item, "depends_on", where),
            allowed_paths=_get_paths(item, "allowed_paths", where),
            verify_scope=_get_paths(item, "verify_scope", where),
            mutex_groups=frozenset(_get_strings(item, "mutex_groups", where)),
            status=_get_enum(item, "status", STATUSES, where),
            delivery_tier=delivery_tier,
            exit_metrics=_parse_exit_metrics(item, where),
        )
    plan = Plan(
        avoid_paths=_get_paths(state, "avoid_paths", "plan_state"),
        core_batches=frozenset(_get_strings(state, "core_batches", "plan_state")),
        merged_batches=frozenset(_get_strings(state, "merged_batches", "plan_state")),
        merge_gate=_get_enum(state, "merge_gate", GATES, "plan_state"),
        merge_fix_attempts=_get(state, "merge_fix_attempts", int, "plan_state"),
        max_concurrency=_get(state, "max_concurrency", int, "plan_state"),
        cards=cards,
    )
    if plan.max_concurrency < 1:
        raise PlanError("plan_state.max_concurrency 须为正整数")
    return plan


def _covers(outer: RepoPath, inner: RepoPath) -> bool:
    return inner[: len(outer)] == outer


def _overlaps(
    left: tuple[RepoPath, ...], right: tuple[RepoPath, ...]
) -> list[tuple[RepoPath, RepoPath]]:
    return [(a, b) for a in left for b in right if _covers(a, b) or _covers(b, a)]


def _show(path: RepoPath) -> str:
    return "/".join(path) or "."


def _conflicts(a: Card, b: Card) -> list[str]:
    """两张卡能否同时在跑：任一方的写范围不得触及另一方的验收范围，互斥资源不得相同。"""
    issues: list[str] = []
    if "merge_fix" in (a.kind, b.kind):
        issues.append(f"卡 {a.id} 与 {b.id}：merge_fix 卡必须独跑")
    for writer, reader in ((a, b), (b, a)):
        issues.extend(
            f"卡 {writer.id} 写 {_show(w)}，与卡 {reader.id} 的验收范围 {_show(r)} 重叠"
            for w, r in _overlaps(writer.allowed_paths, reader.verify_scope)
        )
    if shared := sorted(a.mutex_groups & b.mutex_groups):
        issues.append(f"卡 {a.id} 与 {b.id} 争用互斥资源 {shared}")
    return issues


def _find_cycle(graph: dict[str, set[str]]) -> list[str] | None:
    """返回一条依赖环（首尾相同），无环则为 None。"""
    done: set[str] = set()
    for root in sorted(graph):
        if root in done:
            continue
        path = [root]
        pending = [iter(sorted(graph[root]))]
        while pending:
            nxt = next(pending[-1], None)
            if nxt is None:
                done.add(path.pop())
                pending.pop()
            elif nxt in path:
                return [*path[path.index(nxt) :], nxt]
            elif nxt not in done:
                path.append(nxt)
                pending.append(iter(sorted(graph[nxt])))
    return None


def _check_dependencies(plan: Plan) -> list[str]:
    issues: list[str] = []
    live = {c.id: c for c in plan.cards.values() if c.status != "REPLACED"}
    for card in live.values():
        for dep in card.depends_on:
            if dep not in plan.cards:
                issues.append(f"卡 {card.id} 依赖不存在的卡 {dep}")
            elif dep not in live and card.status in ("TODO", "IN_PROGRESS"):
                issues.append(
                    f"卡 {card.id} 仍依赖已拆分或放弃的卡 {dep}，须改为依赖其子卡或移除该依赖"
                )

    card_graph = {c.id: {d for d in c.depends_on if d in live} for c in live.values()}
    if cycle := _find_cycle(card_graph):
        return [*issues, f"卡级依赖成环：{' → '.join(cycle)}"]

    def node(card: Card) -> str:
        is_core = card.batch in plan.core_batches
        return f"批次 {card.batch}" if is_core else f"卡 {card.id}"

    # merge_fix 卡不等待前置批合拢，其依赖不构成停摆
    batch_graph: dict[str, set[str]] = {node(c): set() for c in live.values()}
    for card in live.values():
        if card.kind == "merge_fix":
            continue
        targets = {node(live[d]) for d in card_graph[card.id]}
        batch_graph[node(card)] |= targets - {node(card)}
    if cycle := _find_cycle(batch_graph):
        issues.append(f"批次级依赖成环，会永久停摆：{' → '.join(cycle)}")
    return issues


def _unmet_dependencies(plan: Plan, card: Card) -> list[str]:
    issues: list[str] = []
    unmerged = plan.core_batches - plan.merged_batches
    for dep_id in card.depends_on:
        dep = plan.cards.get(dep_id)
        if dep is None:
            continue
        if dep.status != "DONE":
            issues.append(f"卡 {card.id} 的前置卡 {dep.id} 状态为 {dep.status}")
        # merge_fix 用于完成合拢本身，等待合拢会形成死锁
        elif (
            card.kind == "normal" and dep.batch != card.batch and dep.batch in unmerged
        ):
            issues.append(f"卡 {card.id} 依赖的核心批 {dep.batch} 尚未合拢")
    return issues


def _check_batches(plan: Plan) -> list[str]:
    issues: list[str] = []
    if unknown := sorted(plan.merged_batches - plan.core_batches):
        issues.append(f"merged_batches 含非核心批次 {unknown}")
    # 全部 REPLACED 的核心批永远等不到合拢，流程无法收尾
    live_batches = {c.batch for c in plan.cards.values() if c.status != "REPLACED"}
    if empty := sorted(plan.core_batches - live_batches):
        issues.append(
            f"core_batches 中的 {empty} 没有任何卡或已全部 REPLACED，"
            "请核对批次名或将其移出 core_batches"
        )
    issues.extend(
        f"核心批 {c.batch} 已合拢，卡 {c.id} 须归入其他批次"
        for c in plan.cards.values()
        if c.kind == "normal"
        and c.batch in plan.merged_batches
        and c.status in ("TODO", "IN_PROGRESS")
    )
    return issues


def _check_delivery_tier(card: Card) -> list[str]:
    if card.delivery_tier != "full_module":
        return []
    metrics = card.exit_metrics
    if not metrics:
        return [
            (
                f"卡 {card.id} 声明 delivery_tier='full_module'，但缺少 exit_metrics 硬指标"
                "（须含 forbid_scaffold=true 及至少 1 项正整数或 true 布尔硬指标）"
            )
        ]
    issues: list[str] = []
    if metrics.get("forbid_scaffold") is not True:
        issues.append(
            f"卡 {card.id} 为 full_module，exit_metrics.forbid_scaffold 必须为 true"
        )
    substantive = 0
    for key, value in sorted(metrics.items()):
        if key == "forbid_scaffold":
            continue
        if isinstance(value, bool):
            if value:
                substantive += 1
            else:
                issues.append(
                    f"卡 {card.id} 为 full_module，exit_metrics.{key} 不得为 false"
                )
        elif isinstance(value, int):
            if value >= 1:
                substantive += 1
            else:
                issues.append(
                    f"卡 {card.id} 为 full_module，exit_metrics.{key} 须为正整数"
                )
    if substantive == 0:
        issues.append(
            f"卡 {card.id} 为 full_module，exit_metrics 除 forbid_scaffold 外"
            "须至少包含 1 项正整数或 true 布尔硬指标"
        )
    return issues


def check_plan(plan: Plan) -> list[str]:
    issues = _check_dependencies(plan)
    if not 0 <= plan.merge_fix_attempts <= MAX_MERGE_FIX_ATTEMPTS:
        issues.append(f"merge_fix_attempts 超出 0..{MAX_MERGE_FIX_ATTEMPTS}")
    issues.extend(_check_batches(plan))

    for card in plan.cards.values():
        if card.status not in ("TODO", "IN_PROGRESS"):
            continue
        if not card.allowed_paths:
            issues.append(f"卡 {card.id} 的 allowed_paths 为空")
        for path in card.allowed_paths:
            if not any(_covers(scope, path) for scope in card.verify_scope):
                issues.append(
                    f"卡 {card.id} 的 verify_scope 未覆盖写范围 {_show(path)}"
                )
        issues.extend(
            f"卡 {card.id} 写 {_show(a)}，触碰他人改动 {_show(b)}"
            for a, b in _overlaps(card.allowed_paths, plan.avoid_paths)
        )
        issues.extend(_check_delivery_tier(card))

    running = plan.running()
    if len(running) > plan.max_concurrency:
        issues.append(f"在跑 {len(running)} 张，超过并发上限 {plan.max_concurrency}")
    for idx, card in enumerate(running):
        if card.kind == "merge_fix" and plan.merge_gate != "frozen":
            issues.append(
                f"在跑卡 {card.id} 为 merge_fix，但 merge_gate 为 {plan.merge_gate}（须为 frozen）"
            )
        issues.extend(_unmet_dependencies(plan, card))
        for other in running[idx + 1 :]:
            issues.extend(_conflicts(card, other))
    return issues


def _check_gate(plan: Plan, card: Card) -> list[str]:
    if card.kind == "merge_fix":
        if plan.merge_gate != "frozen":
            return [f"卡 {card.id} 为 merge_fix，仅在 merge_gate == frozen 时发车"]
        return []
    if plan.merge_gate != "open":
        return [f"merge_gate 为 {plan.merge_gate}，禁止 normal 卡 {card.id} 发车"]
    for batch in sorted(plan.core_batches - plan.merged_batches):
        members = [
            c.status
            for c in plan.cards.values()
            if c.batch == batch and c.status != "REPLACED"
        ]
        if members and set(members) == {"DONE"}:
            return [f"核心批 {batch} 已全部 DONE，须先执行合拢门禁再发车"]
    return []


def check_start(plan: Plan, card_id: str) -> list[str]:
    """校验单张卡能否从 TODO 转入 IN_PROGRESS；调用前须已通过 check_plan。"""
    card = plan.cards.get(card_id)
    if card is None:
        return [f"待发车的卡 {card_id} 不存在"]
    if card.status != "TODO":
        return [f"卡 {card.id} 状态为 {card.status}，只有 TODO 可发车"]

    issues = _check_gate(plan, card) + _unmet_dependencies(plan, card)
    running = plan.running()
    if len(running) >= plan.max_concurrency:
        issues.append(f"已达并发上限 {plan.max_concurrency}，卡 {card.id} 须等待")
    for other in running:
        issues.extend(_conflicts(card, other))
    return issues


def lint(plan: Plan, start_ids: list[str]) -> list[str]:
    issues = check_plan(plan)
    if issues:
        return issues
    for card_id in start_ids:
        blocked = check_start(plan, card_id)
        if blocked:
            issues.extend(blocked)
            continue
        started = replace(plan.cards[card_id], status="IN_PROGRESS")
        plan = replace(plan, cards={**plan.cards, card_id: started})
    return issues


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="代码编写台账校验与发车预检")
    parser.add_argument(
        "--plan",
        default=".tmp/task_plan.json",
        help="台账路径（默认 .tmp/task_plan.json）",
    )
    parser.add_argument(
        "--start", nargs="+", default=[], metavar="ID", help="按顺序预检待发车的卡"
    )
    args = parser.parse_args(argv)
    try:
        plan = parse_plan(json.loads(Path(args.plan).read_text(encoding="utf-8")))
    except (OSError, ValueError) as exc:
        print(f"错误：无法读取台账 {args.plan}: {exc}", file=sys.stderr)
        return 2
    except PlanError as exc:
        print(f"台账字段不合法：{exc}")
        return 1

    issues = lint(plan, args.start)
    scope = f"，预检发车 {args.start}" if args.start else ""
    print(f"校验完成：{len(plan.cards)} 张卡{scope}，检出 {len(issues)} 项问题。")
    for issue in issues:
        print(f"- {issue}")
    return 1 if issues else 0


if __name__ == "__main__":
    raise SystemExit(main())
