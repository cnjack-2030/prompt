"""plan_lint.py 单元测试（仅依赖 Python 3 标准库）。"""

from __future__ import annotations

import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
import plan_lint


def card(card_id: str, path: str, **overrides: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "id": card_id,
        "kind": "normal",
        "batch": "feature",
        "depends_on": [],
        "allowed_paths": [path],
        "verify_scope": [path],
        "mutex_groups": [],
        "status": "TODO",
    }
    return {**base, **overrides}


def plan(*cards: dict[str, Any], **state: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "avoid_paths": [],
        "core_batches": [],
        "merged_batches": [],
        "merge_gate": "open",
        "merge_fix_attempts": 0,
        "max_concurrency": 5,
    }
    return {"plan_state": {**base, **state}, "task_items": list(cards)}


def run_lint(data: Any, *start: str) -> tuple[int, str]:
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "plan.json"
        path.write_text(json.dumps(data), encoding="utf-8")
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            args = ["--plan", str(path)]
            code = plan_lint.main([*args, "--start", *start] if start else args)
        return code, out.getvalue()


class PlanLintTests(unittest.TestCase):
    def assert_blocked(self, hint: str, data: Any, *start: str) -> None:
        code, output = run_lint(data, *start)
        self.assertEqual(code, 1, output)
        self.assertIn(hint, output)

    def assert_passes(self, data: Any, *start: str) -> None:
        code, output = run_lint(data, *start)
        self.assertEqual(code, 0, output)

    def test_disjoint_cards_sharing_readonly_dependency_can_start(self) -> None:
        a = card("A", "src/a", verify_scope=["src/a", "src/lib"])
        b = card("B", "src/b", verify_scope=["src/b", "src/lib"])
        self.assert_passes(plan(a, b), "A", "B")

    def test_write_into_other_verify_scope_blocked_in_both_orders(self) -> None:
        reader = card("A", "src/a", verify_scope=["src/a", "src/lib"])
        writer = card("L", "src/lib/core.rs")
        self.assert_blocked("重叠", plan(reader, writer), "A", "L")
        self.assert_blocked("重叠", plan(reader, writer), "L", "A")

    def test_path_overlap_uses_components_not_string_prefix(self) -> None:
        self.assert_passes(plan(card("A", "src/a"), card("B", "src/ab")), "A", "B")
        self.assert_blocked(
            "重叠", plan(card("A", "./src/"), card("B", "src/b")), "A", "B"
        )
        self.assert_blocked("重叠", plan(card("A", "."), card("B", "docs")), "A", "B")

    def test_bracketed_route_file_names_are_literal_paths(self) -> None:
        a, b = card("A", "pages/[id].vue"), card("B", "pages/index.vue")
        self.assert_passes(plan(a, b), "A", "B")

    def test_running_cards_already_overlapping_detected(self) -> None:
        a = card("A", "src/a", status="IN_PROGRESS")
        b = card("B", "src/a/x.rs", status="IN_PROGRESS")
        self.assert_blocked("重叠", plan(a, b))

    def test_mutex_groups_and_concurrency_limit(self) -> None:
        a = card("A", "a", mutex_groups=["db", "port"])
        b = card("B", "b", mutex_groups=["port"])
        self.assert_blocked("互斥资源", plan(a, b), "A", "B")
        two = plan(card("A", "a"), card("B", "b"), max_concurrency=1)
        self.assert_passes(two, "A")
        self.assert_blocked("并发上限", two, "A", "B")
        running = [card(i, i, status="IN_PROGRESS") for i in ("a", "b")]
        self.assert_blocked("并发上限", plan(*running, max_concurrency=1))

    def test_core_batch_declarations_match_cards(self) -> None:
        self.assert_blocked("非核心批次", plan(card("A", "a"), merged_batches=["x"]))
        typo = plan(card("A", "a", batch="Core"), core_batches=["core"])
        self.assert_blocked("没有任何卡", typo)
        old = card("C", "c", batch="core", status="REPLACED")
        sub_card = card("C1", "c1", batch="core")
        emptied = plan(old, card("A", "a"), core_batches=["core"])
        self.assert_blocked("REPLACED", emptied)
        self.assert_passes(plan(old, sub_card, core_batches=["core"]), "C1")

        merged = {"core_batches": ["core"], "merged_batches": ["core"]}
        done = card("C", "c", batch="core", status="DONE")
        late = card("P", "p", batch="core")
        self.assert_blocked("已合拢", plan(done, late, **merged))
        # 收尾合拢的修复卡可沿用已合拢批次名
        fix = card("F", "f", kind="merge_fix", batch="core")
        self.assert_passes(plan(done, fix, **merged, merge_gate="frozen"), "F")

    def test_avoid_paths_and_verify_scope_coverage(self) -> None:
        touched = plan(card("A", "src"), avoid_paths=["src/mine.rs"])
        self.assert_blocked("他人改动", touched)
        self.assert_blocked("未覆盖", plan(card("A", "src/a", verify_scope=["src/b"])))

    def test_card_and_batch_cycles(self) -> None:
        a = card("A", "a", depends_on=["B"])
        b = card("B", "b", depends_on=["A"])
        self.assert_blocked("卡级依赖成环", plan(a, b))

        # 卡级无环，但两个核心批互等对方整批合拢
        cards = (
            card("A1", "a1", batch="c1", depends_on=["B1"]),
            card("A2", "a2", batch="c1"),
            card("B1", "b1", batch="c2"),
            card("B2", "b2", batch="c2", depends_on=["A2"]),
        )
        self.assert_passes(plan(*cards))
        self.assert_blocked("批次级依赖成环", plan(*cards, core_batches=["c1", "c2"]))
        self.assert_passes(plan(*cards, core_batches=["c1"]))

    def test_merge_fix_dependency_does_not_count_as_batch_wait(self) -> None:
        cards = (
            card("A", "a", batch="c1", status="DONE"),
            card("B", "b", batch="c2", depends_on=["A"]),
            card("F", "f", kind="merge_fix", batch="c1", depends_on=["C"]),
            card("C", "c", batch="c2", status="DONE"),
        )
        state = {"core_batches": ["c1", "c2"], "merge_gate": "frozen"}
        self.assert_passes(plan(*cards, **state), "F")

    def test_dependency_state_and_cross_batch_gate(self) -> None:
        todo = card("C", "c", batch="core")
        waiting = card("A", "a", depends_on=["C"])
        core = {"core_batches": ["core"]}
        self.assert_blocked("状态为 TODO", plan(todo, waiting, **core), "A")

        done = card("C", "c", batch="core", status="DONE")
        same = card("D", "d", batch="core", depends_on=["C"])
        cross = card("A", "a", depends_on=["C"])
        self.assert_passes(plan(done, same, cross, **core), "D")
        self.assert_blocked("尚未合拢", plan(done, same, cross, **core), "A")
        self.assert_blocked("先执行合拢门禁", plan(done, cross, **core), "A")
        self.assert_passes(plan(done, cross, **core, merged_batches=["core"]), "A")

    def test_running_card_with_unmet_dependency_detected(self) -> None:
        running = card("A", "a", depends_on=["C"], status="IN_PROGRESS")
        self.assert_blocked("状态为 TODO", plan(card("C", "c"), running))
        done = card("C", "c", batch="core", status="DONE")
        same = card("D", "d", batch="core")
        self.assert_blocked(
            "尚未合拢", plan(done, same, running, core_batches=["core"])
        )

    def test_dependency_on_missing_or_replaced_card(self) -> None:
        self.assert_blocked("不存在", plan(card("A", "a", depends_on=["X"])))
        old = card("O", "o", status="REPLACED")
        self.assert_blocked("子卡", plan(old, card("A", "a", depends_on=["O"])))

    def test_running_card_missing_and_unmet_deps_reports_both(self) -> None:
        todo = card("C", "c")
        running = card("A", "a", depends_on=["X", "C"], status="IN_PROGRESS")
        code, out = run_lint(plan(todo, running))
        self.assertEqual(code, 1)
        self.assertIn("不存在", out)
        self.assertIn("状态为 TODO", out)

    def test_merge_fix_runs_alone_and_only_when_frozen(self) -> None:
        fix = card("F", "f", kind="merge_fix")
        busy = card("A", "a", status="IN_PROGRESS")
        self.assert_passes(plan(fix, merge_gate="frozen"), "F")
        done = card("C", "c", batch="core", status="DONE")
        after_core = {**fix, "batch": "fix", "depends_on": ["C"]}
        frozen_core = plan(done, after_core, core_batches=["core"], merge_gate="frozen")
        self.assert_passes(frozen_core, "F")
        self.assert_blocked("frozen", plan(fix), "F")
        self.assert_blocked("独跑", plan(fix, busy, merge_gate="frozen"), "F")
        self.assert_blocked(
            "禁止 normal", plan(card("B", "b"), merge_gate="frozen"), "B"
        )
        # 冻结期间在跑卡允许返修，静态校验不拦截
        self.assert_passes(plan(busy, merge_gate="frozen"))
        # 非 frozen 门禁下残留 IN_PROGRESS 的 merge_fix 卡必须被静态校验拦截
        running_fix = card("F", "f", kind="merge_fix", status="IN_PROGRESS")
        self.assert_blocked("frozen", plan(running_fix, merge_gate="open"))
        self.assert_blocked("frozen", plan(running_fix, merge_gate="suspended"))

    def test_invalid_fields_rejected(self) -> None:
        for name, data in {
            "通配符": plan(card("A", "src/*.rs")),
            "上级目录": plan(card("A", "../x")),
            "绝对路径": plan(card("A", "/etc")),
            "非法状态": plan(card("A", "a", status="DOING")),
            "重复 id": plan(card("A", "a"), card("A", "b")),
            "布尔当整数": plan(card("A", "a"), max_concurrency=True),
            "空卡 id": plan(card("  ", "a")),
            "空批次名": plan(card("A", "a", batch="")),
            "空写范围": plan(card("A", "a", allowed_paths=[])),
            "修复次数超限": plan(card("A", "a"), merge_fix_attempts=3),
            "缺字段": {"plan_state": {}, "task_items": []},
        }.items():
            with self.subTest(name):
                self.assertEqual(run_lint(data)[0], 1)

    def test_start_requires_existing_todo_card(self) -> None:
        self.assert_blocked("不存在", plan(card("A", "a")), "X")
        self.assert_blocked("只有 TODO", plan(card("A", "a", status="DONE")), "A")

    def test_unreadable_plan_returns_exit_code_2(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            broken = Path(tmp) / "broken.json"
            broken.write_text("{", encoding="utf-8")
            for path in (broken, Path(tmp) / "missing.json"):
                with contextlib.redirect_stderr(io.StringIO()):
                    self.assertEqual(plan_lint.main(["--plan", str(path)]), 2)

    def test_delivery_tier_and_exit_metrics_enforced(self) -> None:
        # 旧台账无 delivery_tier / exit_metrics 仍正常通过
        self.assert_passes(plan(card("LEGACY", "src/legacy")), "LEGACY")
        # skeleton / vertical_slice 允许省略或放宽指标
        sk = card(
            "SK",
            "src/sk",
            delivery_tier="skeleton",
            exit_metrics={"forbid_scaffold": False, "routes_min": 0},
        )
        vs = card("VS", "src/vs", delivery_tier="vertical_slice")
        self.assert_passes(plan(sk, vs), "SK", "VS")
        # 通用 full_module（后端与非后端指标形态）均可通过
        full_backend = card(
            "FM_BE",
            "src/be",
            delivery_tier="full_module",
            exit_metrics={
                "forbid_scaffold": True,
                "routes_min": 5,
                "tables_min": 2,
                "bootstrap_wired": True,
            },
        )
        full_cli = card(
            "FM_CLI",
            "src/cli",
            delivery_tier="full_module",
            exit_metrics={
                "forbid_scaffold": True,
                "subcommands_min": 2,
                "e2e_verified": True,
            },
        )
        self.assert_passes(plan(full_backend, full_cli), "FM_BE", "FM_CLI")
        # 已 DONE 的历史卡不因缺指标阻断新卡发车
        done_old = card("OLD", "src/old", status="DONE", delivery_tier="full_module")
        self.assert_passes(plan(done_old, card("NEW", "src/new")), "NEW")

        # 反向拦截：缺指标 / 禁骨架为 false / 无实质项 / 0 值 / 布尔 false
        self.assert_blocked(
            "缺少 exit_metrics",
            plan(card("FM_NONE", "src/a", delivery_tier="full_module")),
        )
        self.assert_blocked(
            "缺少 exit_metrics",
            plan(
                card("FM_EMPTY", "src/a", delivery_tier="full_module", exit_metrics={})
            ),
        )
        self.assert_blocked(
            "forbid_scaffold 必须为 true",
            plan(
                card(
                    "FM_SCAF",
                    "src/b",
                    delivery_tier="full_module",
                    exit_metrics={"forbid_scaffold": False, "routes_min": 3},
                )
            ),
        )
        self.assert_blocked(
            "至少包含 1 项",
            plan(
                card(
                    "FM_ONLY_FLAG",
                    "src/c",
                    delivery_tier="full_module",
                    exit_metrics={"forbid_scaffold": True},
                )
            ),
        )
        self.assert_blocked(
            "须为正整数",
            plan(
                card(
                    "FM_ZERO",
                    "src/d",
                    delivery_tier="full_module",
                    exit_metrics={"forbid_scaffold": True, "routes_min": 0},
                )
            ),
        )
        self.assert_blocked(
            "不得为 false",
            plan(
                card(
                    "FM_FALSE",
                    "src/e",
                    delivery_tier="full_module",
                    exit_metrics={
                        "forbid_scaffold": True,
                        "routes_min": 1,
                        "e2e_verified": False,
                    },
                )
            ),
        )

    def test_delivery_tier_invalid_types_rejected(self) -> None:
        for name, data in {
            "非法层级": plan(card("A", "a", delivery_tier="almost_done")),
            "指标非字典": plan(card("A", "a", exit_metrics=["routes_min"])),
            "空指标键": plan(card("A", "a", exit_metrics={" ": 1})),
            "禁骨架非布尔": plan(card("A", "a", exit_metrics={"forbid_scaffold": 1})),
            "负整数指标": plan(card("A", "a", exit_metrics={"routes_min": -1})),
            "字符串指标": plan(card("A", "a", exit_metrics={"done": "ok"})),
        }.items():
            with self.subTest(name):
                self.assertEqual(run_lint(data)[0], 1)


if __name__ == "__main__":
    unittest.main()
