"""sync_workspace_rules.py 公开 CLI 行为与边界回归测试。"""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent / "sync_workspace_rules.py"


def _run_cli(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(SCRIPT), *args],
        capture_output=True,
        text=True,
        check=False,
    )


def _git(repo: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        check=True,
    )


def _init_git_repo(repo: Path) -> None:
    _git(repo, "init")
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "user.name", "Test User")


class SyncWorkspaceRulesTests(unittest.TestCase):
    def _create_source(self, base: Path) -> Path:
        src = base / "source_prompt"
        src.mkdir()
        (src / "AGENTS.md").write_text(
            "# 代理工作规范\n\n## 安全与授权\n\n- 禁止伪选择题。\n\n## 技术栈与语言规范\n\n- Linux 用 docker，macOS 用 container。\n",
            encoding="utf-8",
        )
        return src

    def test_clean_aligned_target_returns_zero(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            src = self._create_source(base)
            target = base / "aligned_repo"
            target.mkdir()
            (target / "AGENTS.md").write_text(
                (src / "AGENTS.md").read_text(encoding="utf-8")
                + "\n<!-- project-custom-start -->\n## 项目定制\n- 专属规则\n<!-- project-custom-end -->\n",
                encoding="utf-8",
            )
            (target / "README.md").write_text("# Aligned\n", encoding="utf-8")
            (target / "Cargo.toml").write_text(
                "[package]\nname = 'a'\n", encoding="utf-8"
            )
            (target / ".github" / "workflows").mkdir(parents=True)
            (target / ".github" / "workflows" / "ci.yml").write_text(
                "jobs:\n  lint:\n    steps:\n      - run: python3 doc_lint.py\n      - run: python3 code_lint.py\n",
                encoding="utf-8",
            )
            (target / "deploy").mkdir()
            (target / "deploy" / "docker-compose.yml").write_text(
                "services:\n  pg:\n    image: postgres:18\n", encoding="utf-8"
            )
            (target / "scripts").mkdir()
            (target / "scripts" / "verify_gate.sh").write_text(
                "#!/usr/bin/env bash\nset -euo pipefail\necho ok\n", encoding="utf-8"
            )
            (target / "scripts" / "apple-container-test.sh").write_text(
                "#!/usr/bin/env bash\ncontainer system status\n", encoding="utf-8"
            )

            proc = _run_cli("--source", str(src), "--target", str(target), "--json")
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            report = json.loads(proc.stdout)
            self.assertEqual(report["finding_count"], 0)
            self.assertTrue(report["targets"][0]["agents"]["in_sync"])

    def test_detects_agents_drift_ci_gaps_container_gap_and_retro_debt(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            src = self._create_source(base)
            target = base / "drifted_repo"
            target.mkdir()
            (target / "AGENTS.md").write_text(
                "# 代理工作规范\n\n## 安全与授权\n\n- 旧规则。\n",
                encoding="utf-8",
            )
            (target / "docs").mkdir()
            (target / "Cargo.toml").write_text(
                "[package]\nname = 'b'\n", encoding="utf-8"
            )
            (target / ".github" / "workflows").mkdir(parents=True)
            (target / ".github" / "workflows" / "ci.yml").write_text(
                "jobs:\n  test:\n    steps:\n      - run: cargo test\n",
                encoding="utf-8",
            )
            (target / "deploy").mkdir()
            (target / "deploy" / "docker-compose.yml").write_text(
                "services:\n  pg:\n    image: postgres:18\n", encoding="utf-8"
            )
            (target / ".tmp" / "archive" / "r1").mkdir(parents=True)
            (target / ".tmp" / "archive" / "r1" / "task_plan.json").write_text(
                json.dumps(
                    {
                        "plan_state": {
                            "recurring_defects": ["重复缺陷 A", "重复缺陷 B"]
                        },
                        "task_items": [],
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )

            proc = _run_cli("--source", str(src), "--target", str(target), "--json")
            self.assertEqual(proc.returncode, 1)
            report = json.loads(proc.stdout)
            rules = {item["rule"] for item in report["findings"]}
            self.assertIn("agents-drift", rules)
            self.assertIn("ci-missing-doc-lint", rules)
            self.assertIn("ci-missing-code-lint", rules)
            self.assertIn("missing-local-verify-gate", rules)
            self.assertIn("missing-macos-container-adapter", rules)
            self.assertIn("unhardened-recurring-defects", rules)

    def test_apply_agents_preserves_custom_block_and_creates_backup(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            src = self._create_source(base)
            target = base / "sync_target"
            target.mkdir()
            _init_git_repo(target)
            old_agents = (
                "# 代理工作规范\n\n## 安全与授权\n\n- 旧内容。\n\n"
                "<!-- project-custom-start -->\n## 业务专属 A\n- 不可丢 A\n<!-- project-custom-end -->\n\n"
                "<!-- project-custom-start -->\n## 业务专属 B\n- 不可丢 B\n<!-- project-custom-end -->\n"
            )
            (target / "AGENTS.md").write_text(old_agents, encoding="utf-8")
            _git(target, "add", "AGENTS.md")
            _git(target, "commit", "-m", "init")

            proc = _run_cli(
                "--source",
                str(src),
                "--target",
                str(target),
                "--apply-agents",
                "--json",
            )
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            report = json.loads(proc.stdout)
            agents_info = report["targets"][0]["agents"]
            self.assertTrue(agents_info["applied"])
            self.assertTrue(agents_info["in_sync"])
            backup = target / agents_info["backup_path"]
            self.assertTrue(backup.is_file())
            self.assertEqual(backup.read_text(encoding="utf-8"), old_agents)

            new_text = (target / "AGENTS.md").read_text(encoding="utf-8")
            self.assertIn("禁止伪选择题", new_text)
            self.assertIn("## 业务专属 A\n- 不可丢 A", new_text)
            self.assertIn("## 业务专属 B\n- 不可丢 B", new_text)

    def test_apply_agents_refuses_dirty_file_and_unmarked_custom_sections(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            src = self._create_source(base)
            target = base / "dirty_target"
            target.mkdir()
            _init_git_repo(target)
            (target / "AGENTS.md").write_text(
                "# 代理工作规范\n\n## 安全与授权\n\n- v1\n", encoding="utf-8"
            )
            _git(target, "add", "AGENTS.md")
            _git(target, "commit", "-m", "init")

            # 未提交改动必须拒绝覆盖
            (target / "AGENTS.md").write_text(
                "# 代理工作规范\n\n## 安全与授权\n\n- 本地未提交\n", encoding="utf-8"
            )
            proc_dirty = _run_cli(
                "--source",
                str(src),
                "--target",
                str(target),
                "--apply-agents",
                "--json",
            )
            self.assertEqual(proc_dirty.returncode, 1)
            rules_dirty = {f["rule"] for f in json.loads(proc_dirty.stdout)["findings"]}
            self.assertIn("agents-dirty-refused", rules_dirty)

            # 提交含未标记专属章节的 AGENTS.md，无 --force-replace 时拒绝覆盖
            (target / "AGENTS.md").write_text(
                "# 代理工作规范\n\n## 本地未标记章节\n\n- 专属\n", encoding="utf-8"
            )
            _git(target, "add", "AGENTS.md")
            _git(target, "commit", "-m", "add custom")
            proc_conflict = _run_cli(
                "--source",
                str(src),
                "--target",
                str(target),
                "--apply-agents",
                "--json",
            )
            self.assertEqual(proc_conflict.returncode, 1)
            rules_conflict = {
                f["rule"] for f in json.loads(proc_conflict.stdout)["findings"]
            }
            self.assertIn("agents-custom-conflict", rules_conflict)

            # 加 --force-replace 后允许受控替换
            proc_force = _run_cli(
                "--source",
                str(src),
                "--target",
                str(target),
                "--apply-agents",
                "--force-replace",
                "--json",
            )
            self.assertEqual(
                proc_force.returncode, 0, proc_force.stdout + proc_force.stderr
            )

    def test_apply_agents_creates_missing_agents_and_skips_ignored_compose_dirs(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            src = self._create_source(base)
            target = base / "fresh_repo"
            (target / "node_modules" / "pkg").mkdir(parents=True)
            (target / "node_modules" / "pkg" / "docker-compose.yml").write_text(
                "services: {}\n", encoding="utf-8"
            )

            proc_check = _run_cli(
                "--source", str(src), "--target", str(target), "--json"
            )
            self.assertEqual(proc_check.returncode, 1)
            report_check = json.loads(proc_check.stdout)
            self.assertEqual(
                [f["rule"] for f in report_check["findings"]], ["agents-missing"]
            )
            self.assertEqual(
                report_check["targets"][0]["ci_and_runtime"]["compose_count"], 0
            )

            proc_apply = _run_cli(
                "--source",
                str(src),
                "--target",
                str(target),
                "--apply-agents",
                "--json",
            )
            self.assertEqual(
                proc_apply.returncode, 0, proc_apply.stdout + proc_apply.stderr
            )
            report_apply = json.loads(proc_apply.stdout)
            self.assertTrue(report_apply["targets"][0]["agents"]["created"])
            self.assertTrue((target / "AGENTS.md").is_file())

            # 非 dict 的损坏 task_plan.json 与行尾内联注释的 CI lint 不得崩溃或制造假绿灯
            (target / ".tmp").mkdir(exist_ok=True)
            (target / ".tmp" / "task_plan.json").write_text("[]", encoding="utf-8")
            (target / ".github" / "workflows").mkdir(parents=True)
            (target / ".github" / "workflows" / "ci.yml").write_text(
                "jobs:\n  lint:\n    steps:\n      - run: echo ok # doc_lint.py code_lint.py\n",
                encoding="utf-8",
            )
            (target / "README.md").write_text("# Fresh\n", encoding="utf-8")
            (target / "scripts").mkdir()
            (target / "scripts" / "verify_gate.sh").write_text(
                "#!/usr/bin/env bash\n# TODO: apple-container\necho ok\n",
                encoding="utf-8",
            )
            # 目录循环符号链接不会重复计入 Compose 文件
            (target / "deploy").mkdir()
            (target / "deploy" / "docker-compose.yml").write_text(
                "services: {}\n", encoding="utf-8"
            )
            (target / "deploy" / "loop").symlink_to(target)
            proc_loop = _run_cli(
                "--source", str(src), "--target", str(target), "--json"
            )
            report_loop = json.loads(proc_loop.stdout)
            self.assertEqual(
                report_loop["targets"][0]["ci_and_runtime"]["compose_count"], 1
            )
            loop_rules = {f["rule"] for f in report_loop["findings"]}
            self.assertIn("ci-missing-doc-lint", loop_rules)
            self.assertIn("ci-missing-code-lint", loop_rules)
            self.assertIn("missing-macos-container-adapter", loop_rules)
            self.assertNotIn("ci-missing-arch-lint", loop_rules)

            # 存在 .arch-rules.json 但 CI 未接入 arch_lint.py 时触发 ci-missing-arch-lint
            (target / ".arch-rules.json").write_text(
                '{"version": 1}\n', encoding="utf-8"
            )
            proc_arch = _run_cli(
                "--source", str(src), "--target", str(target), "--json"
            )
            arch_rules = {f["rule"] for f in json.loads(proc_arch.stdout)["findings"]}
            self.assertIn("ci-missing-arch-lint", arch_rules)

    def test_invalid_arguments_return_exit_code_2(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            src = self._create_source(base)
            missing = base / "does_not_exist"
            proc_missing = _run_cli("--source", str(src), "--target", str(missing))
            self.assertEqual(proc_missing.returncode, 2)

            proc_bad_flag = _run_cli(
                "--source", str(src), "--target", str(src), "--force-replace"
            )
            self.assertEqual(proc_bad_flag.returncode, 2)

            # 非 UTF-8 损坏 AGENTS.md 返回清晰 agents-unreadable 而不崩溃
            bad_target = base / "bad_utf8_agents"
            bad_target.mkdir()
            (bad_target / "AGENTS.md").write_bytes(b"\xff\xfe\x00invalid")
            proc_bad_agents = _run_cli(
                "--source",
                str(src),
                "--target",
                str(bad_target),
                "--show-diff",
                "--json",
            )
            self.assertEqual(proc_bad_agents.returncode, 1)
            rules = [f["rule"] for f in json.loads(proc_bad_agents.stdout)["findings"]]
            self.assertIn("agents-unreadable", rules)

    def test_recognizes_flow_state_recurring_defects_and_evolve_done(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            src = self._create_source(base)
            target = base / "flow_repo"
            target.mkdir()
            (target / "AGENTS.md").write_text(
                (src / "AGENTS.md").read_text(encoding="utf-8"), encoding="utf-8"
            )
            (target / ".tmp").mkdir()
            state_path = target / ".tmp" / "flow_state.json"
            state_path.write_text(
                json.dumps(
                    {
                        "version": 1,
                        "recurring_defects": ["缺边界校验"],
                        "stage_states": {"evolve": {"status": "PENDING"}},
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )

            proc_unhardened = _run_cli(
                "--source", str(src), "--target", str(target), "--json"
            )
            self.assertEqual(proc_unhardened.returncode, 1)
            self.assertIn(
                "unhardened-recurring-defects",
                {f["rule"] for f in json.loads(proc_unhardened.stdout)["findings"]},
            )

            state_path.write_text(
                json.dumps(
                    {
                        "version": 1,
                        "recurring_defects": ["缺边界校验"],
                        "stage_states": {"evolve": {"status": "DONE"}},
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            proc_done = _run_cli(
                "--source", str(src), "--target", str(target), "--json"
            )
            self.assertEqual(
                proc_done.returncode, 0, proc_done.stdout + proc_done.stderr
            )

            # 旧归档的 evolve=DONE 绝不得掩盖新 flow_state.json 中未硬化的新缺陷
            archive_run = target / ".tmp" / "flow_archive" / "run-old"
            archive_run.mkdir(parents=True)
            (archive_run / "flow_state.json").write_text(
                state_path.read_text(encoding="utf-8"), encoding="utf-8"
            )
            state_path.write_text(
                json.dumps(
                    {
                        "version": 1,
                        "recurring_defects": ["新一轮未硬化缺陷"],
                        "stage_states": {"evolve": {"status": "PENDING"}},
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            proc_new = _run_cli("--source", str(src), "--target", str(target), "--json")
            self.assertEqual(proc_new.returncode, 1)
            self.assertIn(
                "unhardened-recurring-defects",
                {f["rule"] for f in json.loads(proc_new.stdout)["findings"]},
            )


if __name__ == "__main__":
    unittest.main()
