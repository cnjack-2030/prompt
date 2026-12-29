"""flow_ctl.py 公开 CLI 行为、并发快照回退与脱敏遥测回归测试。"""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent / "flow_ctl.py"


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


def _init_repo(repo: Path, *, branch: str = "main") -> None:
    repo.mkdir(parents=True, exist_ok=True)
    _git(repo, "init", "-b", branch)
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "user.name", "Test User")
    (repo / ".gitignore").write_text(".tmp/\n", encoding="utf-8")
    (repo / "src" / "a").mkdir(parents=True)
    (repo / "src" / "b").mkdir(parents=True)
    (repo / "src" / "a" / "mod.py").write_text("VALUE = 1\n", encoding="utf-8")
    (repo / "src" / "a" / "keep.py").write_text("KEEP = True\n", encoding="utf-8")
    (repo / "src" / "b" / "mod.py").write_text("B = 1\n", encoding="utf-8")
    (repo / "other.txt").write_text("other-v1\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "chore: init baseline")


class FlowCtlTests(unittest.TestCase):
    def test_doctor_validates_modes_branches_and_autonomy_prerequisites(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td) / "demo"
            _init_repo(repo)

            ok_main = _run_cli(
                "doctor",
                "--repo",
                str(repo),
                "--mode",
                "main",
                "--level",
                "L0",
                "--json",
            )
            self.assertEqual(ok_main.returncode, 0, ok_main.stdout + ok_main.stderr)

            # L1 不能在 main 模式运行，且缺少本地等价 CI 入口
            bad_l1 = _run_cli(
                "doctor",
                "--repo",
                str(repo),
                "--mode",
                "main",
                "--level",
                "L1",
                "--json",
            )
            self.assertEqual(bad_l1.returncode, 1)
            rules_l1 = {i["rule"] for i in json.loads(bad_l1.stdout)["issues"]}
            self.assertIn("autonomy-requires-branch", rules_l1)
            self.assertIn("missing-local-verify-gate", rules_l1)

            # 切出专用分支、补本地验证脚本后，尚无架构边界时 L2 阻断，但 --arch-boundary native 放行
            _git(repo, "checkout", "-b", "autopilot/20261229-demo")
            (repo / "scripts").mkdir()
            (repo / "scripts" / "verify_gate.sh").write_text(
                "#!/usr/bin/env bash\necho ok\n", encoding="utf-8"
            )
            _git(repo, "add", "scripts/verify_gate.sh")
            _git(repo, "commit", "-m", "chore: add local gate")

            no_arch = _run_cli(
                "doctor",
                "--repo",
                str(repo),
                "--mode",
                "branch",
                "--level",
                "L2",
                "--json",
            )
            self.assertEqual(no_arch.returncode, 1)
            self.assertIn(
                "missing-arch-boundary",
                {i["rule"] for i in json.loads(no_arch.stdout)["issues"]},
            )

            ok_native = _run_cli(
                "doctor",
                "--repo",
                str(repo),
                "--mode",
                "branch",
                "--level",
                "L2",
                "--arch-boundary",
                "native",
                "--json",
            )
            self.assertEqual(
                ok_native.returncode, 0, ok_native.stdout + ok_native.stderr
            )
            self.assertEqual(
                json.loads(ok_native.stdout)["arch_boundary"], "native:explicit"
            )

            # Rust workspace 可在 auto 模式下自动识别为原生架构边界，无需 .arch-rules.json
            (repo / "Cargo.toml").write_text(
                '[workspace]\nmembers = ["crates/*"]\n', encoding="utf-8"
            )
            _git(repo, "add", "Cargo.toml")
            _git(repo, "commit", "-m", "chore: add rust workspace")
            ok_rust = _run_cli(
                "doctor",
                "--repo",
                str(repo),
                "--mode",
                "branch",
                "--level",
                "L2",
                "--json",
            )
            self.assertEqual(ok_rust.returncode, 0, ok_rust.stdout + ok_rust.stderr)
            self.assertEqual(
                json.loads(ok_rust.stdout)["arch_boundary"], "rust_workspace"
            )

            # 补 .arch-rules.json 后 arch_lint 模式同样通过
            (repo / ".arch-rules.json").write_text('{"version": 1}\n', encoding="utf-8")
            _git(repo, "add", ".arch-rules.json")
            _git(repo, "commit", "-m", "chore: add arch rules")

            ok_l2 = _run_cli(
                "doctor",
                "--repo",
                str(repo),
                "--mode",
                "branch",
                "--level",
                "L2",
                "--arch-boundary",
                "arch_lint",
                "--expected-branch",
                "autopilot/20261229-demo",
                "--json",
            )
            self.assertEqual(ok_l2.returncode, 0, ok_l2.stdout + ok_l2.stderr)

            # 暂存区非空必须拦截
            (repo / "other.txt").write_text("staged-change\n", encoding="utf-8")
            _git(repo, "add", "other.txt")
            bad_staged = _run_cli(
                "doctor",
                "--repo",
                str(repo),
                "--mode",
                "branch",
                "--level",
                "L2",
                "--json",
            )
            self.assertEqual(bad_staged.returncode, 1)
            self.assertIn(
                "staged-not-empty",
                {i["rule"] for i in json.loads(bad_staged.stdout)["issues"]},
            )

    def test_init_captures_avoid_paths_and_verify_workspace_blocks_out_of_scope(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td) / "demo"
            _init_repo(repo)
            # 模拟他人未提交改动（含未跟踪文件）
            (repo / "other.txt").write_text("colleague-edit\n", encoding="utf-8")
            (repo / "colleague_new.txt").write_text("untracked\n", encoding="utf-8")

            init_proc = _run_cli(
                "init", "--repo", str(repo), "--stages", "code,audit", "--json"
            )
            self.assertEqual(
                init_proc.returncode, 0, init_proc.stdout + init_proc.stderr
            )
            state = json.loads(init_proc.stdout)
            self.assertEqual(state["avoid_paths"], ["colleague_new.txt", "other.txt"])

            # 未完结状态禁止再次 init 静默覆盖
            reinit = _run_cli("init", "--repo", str(repo), "--stages", "code")
            self.assertEqual(reinit.returncode, 1)

            # 允许范围内修改通过 verify-workspace
            (repo / "src" / "a" / "mod.py").write_text("VALUE = 2\n", encoding="utf-8")
            ok_verify = _run_cli(
                "verify-workspace", "--repo", str(repo), "--allowed", "src/a", "--json"
            )
            self.assertEqual(ok_verify.returncode, 0, ok_verify.stdout)

            # 范围外修改被拦截
            (repo / "src" / "b" / "mod.py").write_text("B = 999\n", encoding="utf-8")
            bad_scope = _run_cli(
                "verify-workspace", "--repo", str(repo), "--allowed", "src/a", "--json"
            )
            self.assertEqual(bad_scope.returncode, 1)
            self.assertEqual(
                json.loads(bad_scope.stdout)["out_of_scope"], ["src/b/mod.py"]
            )

            # 触碰他人改动 avoid_paths 被拦截，且禁止不加 --ack-external 刷新快照
            (repo / "other.txt").write_text("clobbered\n", encoding="utf-8")
            bad_avoid = _run_cli(
                "verify-workspace", "--repo", str(repo), "--allowed", "src/a", "--json"
            )
            self.assertEqual(bad_avoid.returncode, 1)
            self.assertEqual(
                json.loads(bad_avoid.stdout)["avoid_touched"], ["other.txt"]
            )
            bad_refresh = _run_cli("refresh-snapshot", "--repo", str(repo))
            self.assertEqual(bad_refresh.returncode, 1)

    def test_concurrent_backups_and_exact_rollback_preserve_other_changes(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td) / "demo"
            _init_repo(repo)
            (repo / "other.txt").write_text("colleague-untouched\n", encoding="utf-8")

            self.assertEqual(
                _run_cli("init", "--repo", str(repo), "--stages", "code").returncode, 0
            )

            # 禁止备份触碰 avoid_paths
            touch_avoid = _run_cli(
                "backup", "--repo", str(repo), "--id", "bad", "--path", "other.txt"
            )
            self.assertEqual(touch_avoid.returncode, 1)

            # 两个不相交并发卡同时建立快照
            b1 = _run_cli(
                "backup",
                "--repo",
                str(repo),
                "--id",
                "card-a",
                "--path",
                "src/a",
                "--json",
            )
            b2 = _run_cli(
                "backup",
                "--repo",
                str(repo),
                "--id",
                "card-b",
                "--path",
                "src/b",
                "--json",
            )
            self.assertEqual(b1.returncode, 0, b1.stderr)
            self.assertEqual(b2.returncode, 0, b2.stderr)

            # 与已有活跃快照重叠必须拒绝
            overlap = _run_cli(
                "backup",
                "--repo",
                str(repo),
                "--id",
                "card-dup",
                "--path",
                "src/a/mod.py",
            )
            self.assertEqual(overlap.returncode, 1)

            # 模拟卡 A 修改原文件、删除原文件并新建嵌套子目录文件；同时卡 B 也有进行中改动
            (repo / "src" / "a" / "mod.py").write_text(
                "BROKEN = True\n", encoding="utf-8"
            )
            (repo / "src" / "a" / "keep.py").unlink()
            (repo / "src" / "a" / "nested" / "sub").mkdir(parents=True)
            (repo / "src" / "a" / "nested" / "sub" / "temp.py").write_text(
                "TEMP = 1\n", encoding="utf-8"
            )
            (repo / "src" / "b" / "mod.py").write_text("B = 2\n", encoding="utf-8")

            # 回退卡 A：原文件恢复、新建文件与空目录彻底清理、卡 B 与他人改动完整保留
            rb = _run_cli("rollback", "--repo", str(repo), "--id", "card-a", "--json")
            self.assertEqual(rb.returncode, 0, rb.stdout + rb.stderr)
            rb_data = json.loads(rb.stdout)
            self.assertEqual(rb_data["removed_new_files"], ["src/a/nested/sub/temp.py"])
            self.assertEqual(
                (repo / "src" / "a" / "mod.py").read_text(encoding="utf-8"),
                "VALUE = 1\n",
            )
            self.assertEqual(
                (repo / "src" / "a" / "keep.py").read_text(encoding="utf-8"),
                "KEEP = True\n",
            )
            self.assertFalse((repo / "src" / "a" / "nested").exists())
            self.assertEqual(
                (repo / "src" / "b" / "mod.py").read_text(encoding="utf-8"), "B = 2\n"
            )
            self.assertEqual(
                (repo / "other.txt").read_text(encoding="utf-8"),
                "colleague-untouched\n",
            )

            # 释放卡 B 快照
            drop = _run_cli(
                "drop-backup", "--repo", str(repo), "--id", "card-b", "--json"
            )
            self.assertEqual(drop.returncode, 0, drop.stderr)

    def test_stage_lifecycle_approval_queue_finish_and_reinit_archive(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td) / "demo"
            _init_repo(repo)
            self.assertEqual(
                _run_cli(
                    "init", "--repo", str(repo), "--stages", "align,code,evolve"
                ).returncode,
                0,
            )

            self.assertEqual(
                _run_cli(
                    "stage",
                    "--repo",
                    str(repo),
                    "--name",
                    "align",
                    "--status",
                    "IN_PROGRESS",
                ).returncode,
                0,
            )
            # 另一阶段 IN_PROGRESS 时禁止再开启并发阶段
            dual_stage = _run_cli(
                "stage",
                "--repo",
                str(repo),
                "--name",
                "code",
                "--status",
                "IN_PROGRESS",
            )
            self.assertEqual(dual_stage.returncode, 1)

            self.assertEqual(
                _run_cli(
                    "stage",
                    "--repo",
                    str(repo),
                    "--name",
                    "align",
                    "--status",
                    "DONE",
                    "--artifact",
                    ".arch-rules.json",
                ).returncode,
                0,
            )
            self.assertEqual(
                _run_cli(
                    "stage", "--repo", str(repo), "--name", "code", "--status", "DONE"
                ).returncode,
                0,
            )
            self.assertEqual(
                _run_cli(
                    "stage",
                    "--repo",
                    str(repo),
                    "--name",
                    "evolve",
                    "--status",
                    "SKIPPED",
                ).returncode,
                0,
            )

            # 追加高危审批项后禁止 finish
            qa = _run_cli(
                "queue",
                "add",
                "--repo",
                str(repo),
                "--stage",
                "code",
                "--category",
                "dependency",
                "--target",
                "Cargo.toml",
                "--summary",
                "引入依赖 foo",
                "--reason",
                "触发依赖变更红线",
                "--recommendation",
                "先复用标准库",
                "--json",
            )
            self.assertEqual(qa.returncode, 0, qa.stderr)
            apr_id = json.loads(qa.stdout)["id"]
            self.assertEqual(_run_cli("finish", "--repo", str(repo)).returncode, 1)

            # 登记缺陷并裁决审批项后允许 finish，并输出脱敏简报
            self.assertEqual(
                _run_cli(
                    "defect",
                    "--repo",
                    str(repo),
                    "--kind",
                    "recurring_defect",
                    "--item",
                    "缺事务边界",
                ).returncode,
                0,
            )
            self.assertEqual(
                _run_cli(
                    "queue",
                    "resolve",
                    "--repo",
                    str(repo),
                    "--id",
                    apr_id,
                    "--status",
                    "REJECTED",
                    "--resolution",
                    "不引入依赖",
                ).returncode,
                0,
            )
            self.assertEqual(_run_cli("finish", "--repo", str(repo)).returncode, 0)

            brief = _run_cli(
                "brief", "--repo", str(repo), "--out", ".tmp/flow_brief.md"
            )
            self.assertEqual(brief.returncode, 0, brief.stderr)
            brief_text = (repo / ".tmp" / "flow_brief.md").read_text(encoding="utf-8")
            self.assertIn("缺事务边界", brief_text)
            self.assertIn("DONE", brief_text)

            # 完结后再次 init 会自动归档旧台账
            reinit = _run_cli(
                "init", "--repo", str(repo), "--stages", "audit", "--json"
            )
            self.assertEqual(reinit.returncode, 0, reinit.stdout + reinit.stderr)
            archived_rel = json.loads(reinit.stdout)["archived_previous"]
            self.assertIsNotNone(archived_rel)
            self.assertTrue((repo / archived_rel).is_file())

    def test_telemetry_aggregates_ledgers_git_and_redacted_agent_logs(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td) / "demo"
            _init_repo(repo)
            (repo / "src" / "a" / "mod.py").write_text("VALUE = 2\n", encoding="utf-8")
            _git(repo, "add", "src/a/mod.py")
            _git(repo, "commit", "-m", "fix(a): 修复边界校验")

            (repo / ".tmp").mkdir(exist_ok=True)
            (repo / ".tmp" / "flow_state.json").write_text(
                json.dumps(
                    {
                        "version": 1,
                        "recurring_defects": ["错误吞没"],
                        "hardening_candidates": ["禁止 print"],
                        "stage_states": {"code": {"status": "DONE", "attempts": 3}},
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            (repo / ".tmp" / "task_plan.json").write_text(
                json.dumps(
                    {
                        "plan_state": {"recurring_defects": ["错误吞没", "跨层导入"]},
                        "task_items": [
                            {"id": "C1", "status": "BLOCKED", "fail_count": 2}
                        ],
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )

            log_dir = Path(td) / "agent_logs"
            log_dir.mkdir()
            (log_dir / "session.jsonl").write_text(
                "\n".join(
                    [
                        json.dumps(
                            {
                                "tool_name": "run_command",
                                "duration_ms": 4200,
                                "exit_code": 1,
                                "secret": "SUPER_SECRET_TOKEN_DO_NOT_LEAK",
                            }
                        ),
                        json.dumps(
                            {
                                "tool_name": "run_command",
                                "duration_ms": 1800,
                                "exit_code": 0,
                            }
                        ),
                        json.dumps(
                            {"tool_name": "read_file", "duration_ms": 15, "ok": True}
                        ),
                    ]
                )
                + "\n",
                encoding="utf-8",
            )

            proc = _run_cli(
                "telemetry",
                "--repo",
                str(repo),
                "--since-days",
                "30",
                "--agent-log",
                str(log_dir),
                "--json",
            )
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            self.assertNotIn("SUPER_SECRET_TOKEN_DO_NOT_LEAK", proc.stdout)
            report = json.loads(proc.stdout)
            self.assertEqual(report["ledgers"]["ledger_count"], 2)
            self.assertEqual(report["ledgers"]["blocked_items"], 1)
            self.assertEqual(report["ledgers"]["total_retries"], 4)
            self.assertEqual(
                set(report["ledgers"]["recurring_defects"]), {"错误吞没", "跨层导入"}
            )
            self.assertEqual(report["git"]["fix_or_revert_count"], 1)
            self.assertEqual(report["agent_logs"]["tools"][0]["tool"], "run_command")
            self.assertEqual(report["agent_logs"]["tools"][0]["total_ms"], 6000.0)
            self.assertEqual(report["agent_logs"]["tools"][0]["failures"], 1)

    def test_rollback_and_drop_backup_preserve_cross_scope_detection_and_security_guards(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td) / "demo"
            _init_repo(repo)
            (repo / "src" / "c").mkdir(parents=True)
            (repo / "src" / "c" / "mod.py").write_text("C = 1\n", encoding="utf-8")
            _git(repo, "add", "src/c/mod.py")
            _git(repo, "commit", "-m", "chore: add module c")
            (repo / "other.txt").write_text("colleague-v2\n", encoding="utf-8")

            self.assertEqual(
                _run_cli("init", "--repo", str(repo), "--stages", "code").returncode, 0
            )

            # backup_id 允许点号（如 v1.2），拒绝控制字符与 ..
            ok_dot = _run_cli(
                "backup",
                "--repo",
                str(repo),
                "--id",
                "v1.2",
                "--path",
                "src/a",
                "src/b",
            )
            self.assertEqual(ok_dot.returncode, 0, ok_dot.stderr)
            self.assertEqual(
                _run_cli("drop-backup", "--repo", str(repo), "--id", "v1.2").returncode,
                0,
            )
            self.assertEqual(
                _run_cli(
                    "backup", "--repo", str(repo), "--id", "bad\tid", "--path", "src/a"
                ).returncode,
                2,
            )
            self.assertEqual(
                _run_cli(
                    "backup", "--repo", str(repo), "--id", "a..b", "--path", "src/a"
                ).returncode,
                2,
            )

            # 备份尚不存在的新文件路径，新建文件并回滚时须连同新建空父目录一并清理
            self.assertEqual(
                _run_cli(
                    "backup",
                    "--repo",
                    str(repo),
                    "--id",
                    "new-file",
                    "--path",
                    "src/new_dir/sub/item.py",
                ).returncode,
                0,
            )
            (repo / "src" / "new_dir" / "sub").mkdir(parents=True)
            (repo / "src" / "new_dir" / "sub" / "item.py").write_text(
                "NEW = 1\n", encoding="utf-8"
            )
            self.assertEqual(
                _run_cli(
                    "rollback", "--repo", str(repo), "--id", "new-file"
                ).returncode,
                0,
            )
            self.assertFalse((repo / "src" / "new_dir").exists())

            # 并发双卡下发生范围外越界写，单卡 rollback 与 drop-backup 绝不得洗白越界修改
            self.assertEqual(
                _run_cli(
                    "backup", "--repo", str(repo), "--id", "card-a", "--path", "src/a"
                ).returncode,
                0,
            )
            self.assertEqual(
                _run_cli(
                    "backup", "--repo", str(repo), "--id", "card-b", "--path", "src/b"
                ).returncode,
                0,
            )
            (repo / "src" / "a" / "mod.py").write_text("BROKEN = 1\n", encoding="utf-8")
            (repo / "src" / "c" / "mod.py").write_text(
                "C = ILLEGAL\n", encoding="utf-8"
            )
            self.assertEqual(
                _run_cli("rollback", "--repo", str(repo), "--id", "card-a").returncode,
                0,
            )
            ver_after_rb = _run_cli(
                "verify-workspace",
                "--repo",
                str(repo),
                "--allowed",
                "src/b",
                "--allow-active-backups",
                "--json",
            )
            self.assertEqual(ver_after_rb.returncode, 1)
            self.assertEqual(
                json.loads(ver_after_rb.stdout)["out_of_scope"], ["src/c/mod.py"]
            )

            self.assertEqual(
                _run_cli(
                    "drop-backup", "--repo", str(repo), "--id", "card-b"
                ).returncode,
                0,
            )
            ver_after_drop = _run_cli(
                "verify-workspace", "--repo", str(repo), "--allowed", "src/b", "--json"
            )
            self.assertEqual(ver_after_drop.returncode, 1)
            self.assertEqual(
                json.loads(ver_after_drop.stdout)["out_of_scope"], ["src/c/mod.py"]
            )

            # brief --out 禁止写到仓库外部或 .tmp/ 以外受控路径
            evil_out = Path(td) / "escape.md"
            self.assertEqual(
                _run_cli(
                    "brief", "--repo", str(repo), "--out", str(evil_out)
                ).returncode,
                2,
            )
            self.assertFalse(evil_out.exists())
            self.assertEqual(
                _run_cli(
                    "brief", "--repo", str(repo), "--out", "src/evil.md"
                ).returncode,
                2,
            )

            # avoid_paths 受损时 finish 必须拒绝
            self.assertEqual(
                _run_cli(
                    "stage", "--repo", str(repo), "--name", "code", "--status", "DONE"
                ).returncode,
                0,
            )
            (repo / "other.txt").write_text("tampered\n", encoding="utf-8")
            self.assertEqual(_run_cli("finish", "--repo", str(repo)).returncode, 1)

            # 嵌套 message.content(tool_use) 日志提取且不泄露参数
            nested_log = Path(td) / "nested.jsonl"
            nested_log.write_text(
                json.dumps(
                    {
                        "message": {
                            "content": [
                                {
                                    "type": "tool_use",
                                    "name": "batch_search",
                                    "duration_ms": 250,
                                    "input": {"token": "NESTED_SECRET_XYZ"},
                                }
                            ]
                        }
                    }
                )
                + "\n",
                encoding="utf-8",
            )
            tel = _run_cli(
                "telemetry",
                "--repo",
                str(repo),
                "--agent-log",
                str(nested_log),
                "--json",
            )
            self.assertEqual(tel.returncode, 0, tel.stderr)
            self.assertNotIn("NESTED_SECRET_XYZ", tel.stdout)
            tools = json.loads(tel.stdout)["agent_logs"]["tools"]
            self.assertEqual(tools[0]["tool"], "batch_search")
            self.assertEqual(tools[0]["total_ms"], 250.0)


if __name__ == "__main__":
    unittest.main()
