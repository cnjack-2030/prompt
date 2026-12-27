"""code_lint.py 单元测试（仅依赖 Python 3 标准库）。"""

from __future__ import annotations

import contextlib
import io
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
import code_lint


def write_files(root: Path, mapping: dict[str, str]) -> None:
    for rel, content in mapping.items():
        target = root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")


def run_cli(root: Path, *extra: str) -> tuple[int, str]:
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
        code = code_lint.main(["--root", str(root), *extra])
    return code, buf.getvalue()


def run_json(root: Path, *extra: str) -> tuple[int, dict[str, Any]]:
    code, out = run_cli(root, "--json", *extra)
    return code, json.loads(out)


class CodeLintTests(unittest.TestCase):
    def test_clean_polyglot_repo_and_generated_exemption(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            write_files(
                root,
                {
                    "src/core.rs": "pub fn add(a: i32, b: i32) -> i32 { a + b }\n",
                    "src/web/Card.vue": "<template><div>ok</div></template>\n",
                    "src/tests/core_tests.rs": "#[test]\nfn adds_numbers() { assert_eq!(1 + 1, 2); }\n",
                    "scripts/build.sh": "#!/usr/bin/env bash\nset -euo pipefail\necho ok\n",
                    "src/generated/types.ts": "export const x = 1;\n" * 2000,
                    "src/api/client.gen.ts": "export const y = 2;\n" * 2000,
                    "src/schema/auto.rs": (
                        "// DO NOT EDIT - auto-generated\n"
                        + "pub const A: i32 = 1;\n" * 2000
                    ),
                    "node_modules/pkg/big.js": "const a = 1;\n" * 3000,
                },
            )
            code, report = run_json(root)
            self.assertEqual(code, 0, report)
            self.assertEqual(report["issue_count"], 0)
            self.assertEqual(report["counts"]["skipped_gen"], 3)
            self.assertEqual(report["scanned_files"], 4)

    def test_category_line_limits_enforced_independently(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            write_files(
                root,
                {
                    "src/engine.rs": "pub fn f() {}\n" * 12,
                    "src/Panel.vue": "<template><div/></template>\n" * 9,
                    "src/tests/engine_tests.rs": "fn helper() {}\n" * 16,
                    "scripts/deploy.sh": "echo ok\n" * 11,
                },
            )
            code, report = run_json(
                root,
                "--max-prod-lines",
                "10",
                "--max-ui-lines",
                "8",
                "--max-test-lines",
                "15",
                "--max-script-lines",
                "10",
            )
            self.assertEqual(code, 1)
            by_path = {i["path"]: i["rule"] for i in report["issues"]}
            self.assertEqual(
                by_path,
                {
                    "scripts/deploy.sh": "file-too-long",
                    "src/Panel.vue": "file-too-long",
                    "src/engine.rs": "file-too-long",
                    "src/tests/engine_tests.rs": "file-too-long",
                },
            )

    def test_rust_and_go_test_fn_limits_ignore_braces_in_strings_and_comments(
        self,
    ) -> None:
        rust_body = "\n".join(
            [
                "#[tokio::test]",
                "async fn handles_braces() {",
                '    let s = r#"} } }"#;',
                "    let c = '}';",
                "    /* nested /* } */ comment */",
                *("    let _x = 1;" for _ in range(10)),
                "}",
                "#[test]",
                "fn short_ok() { assert!(true); }",
            ]
        )
        go_body = "\n".join(
            [
                "package demo",
                "func TestLongCase(t *testing.T) {",
                '    _ = "}"',
                *("    _ = 1" for _ in range(10)),
                "}",
            ]
        )
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            write_files(
                root,
                {
                    "crates/a/src/tests/demo_tests.rs": rust_body + "\n",
                    "pkg/demo_test.go": go_body + "\n",
                },
            )
            code, report = run_json(root, "--max-test-fn-lines", "10")
            self.assertEqual(code, 1)
            hits = [(i["path"], i["rule"]) for i in report["issues"]]
            self.assertEqual(
                hits,
                [
                    ("crates/a/src/tests/demo_tests.rs", "test-fn-too-long"),
                    ("pkg/demo_test.go", "test-fn-too-long"),
                ],
            )

    def test_python_and_js_test_fns_and_e2e_threshold(self) -> None:
        py_test = "\n".join(
            [
                "def test_oversized_python():",
                *("    x = 1" for _ in range(12)),
                "",
                "def helper_not_a_test():",
                *("    y = 2" for _ in range(20)),
            ]
        )
        ts_test = "\n".join(
            [
                "const re = /abc/;",
                "re.test('abc');",
                "it('handles normal flow', () => {",
                *("  const v = 1;" for _ in range(12)),
                "});",
            ]
        )
        e2e_test = "\n".join(
            [
                "#[test]",
                "fn e2e_checkout_pipeline() {",
                *("    let _s = 1;" for _ in range(14)),
                "}",
            ]
        )
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            write_files(
                root,
                {
                    "tests/test_billing.py": py_test + "\n",
                    "web/tests/billing.test.ts": ts_test + "\n",
                    "tests/e2e_checkout.rs": e2e_test + "\n",
                },
            )
            code, report = run_json(
                root, "--max-test-fn-lines", "10", "--max-e2e-fn-lines", "20"
            )
            self.assertEqual(code, 1)
            paths = [i["path"] for i in report["issues"]]
            self.assertEqual(
                paths, ["tests/test_billing.py", "web/tests/billing.test.ts"]
            )

    def test_bad_split_and_process_tag_names_without_false_positives(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            write_files(
                root,
                {
                    "src/part2_vault.rs": "pub fn ok() {}\n",
                    "src/partition.rs": "pub fn ok() {}\n",
                    "web/tests/audit-fixes.test.ts": "it('二审 P1-1：校验登录', () => {});\n",
                    "web/tests/concurrencyAndAudit.test.ts": "it('audit log stays immutable', () => {});\n",
                    "src/tests/domain_tests.rs": (
                        "#[test]\n"
                        "fn test_review2_regressions_billing() {}\n"
                        "#[test]\n"
                        "fn p0_iap_guard() {}\n"
                        "#[test]\n"
                        "fn snapshot_round_trips_and_p256_preview_ok() {}\n"
                        "#[test]\n"
                        "fn agent_tool_round_flushes_context() {}\n"
                    ),
                },
            )
            code, report = run_json(root)
            self.assertEqual(code, 1)
            hits = {(i["rule"], i["path"], i["line"]) for i in report["issues"]}
            self.assertEqual(
                hits,
                {
                    ("bad-split-filename", "src/part2_vault.rs", 1),
                    ("bad-split-filename", "web/tests/audit-fixes.test.ts", 1),
                    ("process-tag-test-name", "web/tests/audit-fixes.test.ts", 1),
                    ("process-tag-test-name", "src/tests/domain_tests.rs", 1),
                    ("process-tag-test-name", "src/tests/domain_tests.rs", 3),
                },
            )

    def test_process_tag_comments_ignore_strings_and_docstrings(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            write_files(
                root,
                {
                    "src/demo.py": '"""# 第1轮审查 docstring 不算注释"""\nS = "# 三审 P1 回归"\n# 三审 P1 回归\n',
                    "src/tests/demo_tests.rs": 'const S: &str = "// 第2轮审查";\n// P2 回归：保护字段\n',
                },
            )
            code, report = run_json(root)
            self.assertEqual(code, 1)
            hits = [(i["path"], i["line"], i["rule"]) for i in report["issues"]]
            self.assertEqual(
                hits,
                [
                    ("src/demo.py", 3, "process-tag-comment"),
                    ("src/tests/demo_tests.rs", 2, "process-tag-comment"),
                ],
            )
            code_off, report_off = run_json(root, "--no-comment-tags")
            self.assertEqual(code_off, 0, report_off)

    def test_partial_paths_changed_only_and_diff_base_scope(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            write_files(
                root,
                {
                    "src/a.rs": "pub fn a() {}\n" * 15,
                    "src/b.rs": "pub fn b() {}\n" * 3,
                },
            )
            subprocess.run(["git", "init", "-q"], cwd=root, check=True)
            subprocess.run(
                ["git", "config", "user.email", "t@example.com"], cwd=root, check=True
            )
            subprocess.run(["git", "config", "user.name", "t"], cwd=root, check=True)
            subprocess.run(["git", "add", "."], cwd=root, check=True)
            subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=root, check=True)
            base_rev = subprocess.check_output(
                ["git", "rev-parse", "HEAD"], cwd=root, text=True
            ).strip()

            # 全仓零豁免拦截既有超限文件 src/a.rs；--paths 只检 src/b.rs 时通过
            code_all, rep_all = run_json(root, "--max-prod-lines", "10")
            self.assertEqual(code_all, 1)
            self.assertEqual([i["path"] for i in rep_all["issues"]], ["src/a.rs"])

            code_b, rep_b = run_json(
                root, "--max-prod-lines", "10", "--paths", "src/b.rs"
            )
            self.assertEqual(code_b, 0, rep_b)

            # 新提交引入超限 src/d.rs，--diff-base 仅拦截新变更文件
            write_files(root, {"src/d.rs": "pub fn d() {}\n" * 12})
            subprocess.run(["git", "add", "src/d.rs"], cwd=root, check=True)
            subprocess.run(["git", "commit", "-q", "-m", "add d"], cwd=root, check=True)
            code_diff, rep_diff = run_json(
                root, "--max-prod-lines", "10", "--diff-base", base_rev
            )
            self.assertEqual(code_diff, 1)
            self.assertEqual([i["path"] for i in rep_diff["issues"]], ["src/d.rs"])

            # 工作区新增违规文件时 --changed-only 只报工作区变更
            write_files(root, {"src/c.rs": "pub fn c() {}\n" * 12})
            code_chg, rep_chg = run_json(
                root, "--max-prod-lines", "10", "--changed-only"
            )
            self.assertEqual(code_chg, 1)
            self.assertEqual([i["path"] for i in rep_chg["issues"]], ["src/c.rs"])

    def test_invalid_arguments_and_outside_paths_return_exit_code_2(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            write_files(root, {"src/a.rs": "pub fn a() {}\n"})
            for bad_args in (
                ("--max-prod-lines", "0"),
                ("--paths", "../outside"),
                ("--paths", "src/missing.rs"),
                ("--diff-base", "nonexistent-git-ref"),
            ):
                code, _ = run_cli(root, *bad_args)
                self.assertEqual(code, 2, bad_args)

            # 非 git 仓跑 --changed-only 须返回退出码 2 且保留 git 诊断信息
            nongit_code, nongit_out = run_cli(root, "--changed-only")
            self.assertEqual(nongit_code, 2)
            self.assertIn("not a git repository", nongit_out.lower())

            # --exclude 支持反斜杠与 ./ 前缀路径归一化
            write_files(root, {"sub/big.py": "x = 1\n" * 15})
            ex_code, ex_report = run_json(
                root, "--max-prod-lines", "10", "--exclude", "sub\\"
            )
            self.assertEqual(ex_code, 0, ex_report)
            ex_code2, ex_report2 = run_json(
                root, "--max-prod-lines", "10", "--exclude", "./sub/"
            )
            self.assertEqual(ex_code2, 0, ex_report2)

    def test_rust_multiline_attrs_array_sig_and_multiline_strings(self) -> None:
        rust_src = "\n".join(
            [
                "#[tokio::test(",
                '    flavor = "multi_thread"',
                ")]",
                "async fn multi_attr_long() {",
                *("    let _a = 1;" for _ in range(11)),
                "}",
                "#[test]",
                "fn array_sig_long(_buf: [u8; 32]) {",
                *("    let _b = 1;" for _ in range(11)),
                "}",
                "#[test]",
                "fn multiline_str_long() {",
                '    let _s = "line1',
                "}",
                'line2";',
                *("    let _c = 1;" for _ in range(11)),
                "}",
            ]
        )
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            write_files(root, {"tests/rust_edge_tests.rs": rust_src + "\n"})
            code, report = run_json(root, "--max-test-fn-lines", "10")
            self.assertEqual(code, 1)
            msgs = [i["message"] for i in report["issues"]]
            self.assertEqual(len(msgs), 3, report)
            for name in ("multi_attr_long", "array_sig_long", "multiline_str_long"):
                self.assertTrue(any(name in m for m in msgs), msgs)

    def test_js_regex_nested_each_template_and_case_insensitive_titles(self) -> None:
        ts_src = "\n".join(
            [
                "describe('suite', () => {",
                "  it('short with regex', () => { const r = /https?:\\/\\//; expect(r).toBeTruthy(); });",
                *("  const pad = 1;" for _ in range(10)),
                "});",
                "it.each(getItems())('nested each case', () => {",
                "  const tpl = `outer ${`}`}`;",
                "  const rx = /a\\/*b/;",
                *("  const v = 1;" for _ in range(10)),
                "});",
                "it('ROUND 2 FIX billing', () => {});",
                "it('review2 regression', () => {});",
                "it('p0: guard check', () => {});",
            ]
        )
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            write_files(root, {"web/tests/billing.test.ts": ts_src + "\n"})
            code, report = run_json(root, "--max-test-fn-lines", "10")
            self.assertEqual(code, 1)
            hits = [(i["rule"], i["line"]) for i in report["issues"]]
            self.assertEqual(
                hits,
                [
                    ("test-fn-too-long", 14),
                    ("process-tag-test-name", 28),
                    ("process-tag-test-name", 29),
                    ("process-tag-test-name", 30),
                ],
            )

    def test_review_domain_test_filenames_allowed_while_numbered_blocked(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            write_files(
                root,
                {
                    "tests/review.test.ts": "it('submits review', () => {});\n",
                    "tests/product_review_tests.rs": "#[test]\nfn submits_review() {}\n",
                    "tests/p256_verify_tests.rs": "#[test]\nfn verifies_p256() {}\n",
                    "tests/review2.test.ts": "it('ok', () => {});\n",
                    "tests/review_fixes.rs": "#[test]\nfn ok() {}\n",
                    "tests/p0_billing.rs": "#[test]\nfn ok() {}\n",
                    "tests/test_p1_auth.py": "def test_ok(): pass\n",
                },
            )
            code, report = run_json(root)
            self.assertEqual(code, 1)
            self.assertEqual(
                [i["path"] for i in report["issues"]],
                [
                    "tests/p0_billing.rs",
                    "tests/review2.test.ts",
                    "tests/review_fixes.rs",
                    "tests/test_p1_auth.py",
                ],
            )

    def test_vue_multiline_html_comments_and_sql_block_comments(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            write_files(
                root,
                {
                    "src/View.vue": (
                        "<script setup lang='ts'>\n"
                        'const tpl = "<!-- 三审 P1 修复 -->";\n'
                        "</script>\n"
                        "<template>\n"
                        "<!--\n"
                        "  三审 P1 回归补丁\n"
                        "-->\n"
                        "<div>ok</div>\n"
                        "</template>\n"
                    ),
                    "src/migrate.sql": (
                        "INSERT INTO notes VALUES ('-- 三审 P1 修复');\n"
                        "/*\n"
                        "  三审 P1 回归补丁\n"
                        "*/\n"
                    ),
                },
            )
            code, report = run_json(root)
            self.assertEqual(code, 1)
            hits = [(i["path"], i["line"], i["rule"]) for i in report["issues"]]
            self.assertEqual(
                hits,
                [
                    ("src/View.vue", 6, "process-tag-comment"),
                    ("src/migrate.sql", 3, "process-tag-comment"),
                ],
            )

    def test_lua_long_strings_shell_hash_and_js_tagged_each_or_comment_title(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            write_files(
                root,
                {
                    "src/msg.lua": (
                        "local a = [[\n  -- 三审 P1 修复\n]]\n"
                        "local b = [=[ -- 第2轮审查 ]=]\n"
                        "--[=[\n  二审 P1 回归\n]=]\n"
                    ),
                    "scripts/deploy.sh": (
                        'len=${#arr[@]}; msg="三审 P1 修复"\n'
                        'echo a\\#b "第2轮审查"\n'
                        "echo ok # 三审 P1 修复\n"
                    ),
                    "web/tests/table.test.ts": (
                        "test.each`\n  a | b\n  1 | 2\n`('tagged table', () => {\n"
                        + "  const v = 1;\n" * 10
                        + "});\n"
                        + "it(/* desc */ '二审 P1 回归', () => {});\n"
                    ),
                },
            )
            code, report = run_json(root, "--max-test-fn-lines", "10")
            self.assertEqual(code, 1)
            hits = [(i["path"], i["line"], i["rule"]) for i in report["issues"]]
            self.assertEqual(
                hits,
                [
                    ("scripts/deploy.sh", 3, "process-tag-comment"),
                    ("src/msg.lua", 6, "process-tag-comment"),
                    ("web/tests/table.test.ts", 1, "test-fn-too-long"),
                    ("web/tests/table.test.ts", 16, "process-tag-test-name"),
                ],
            )

    def test_git_changed_only_handles_quotepath_and_subdir_root(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
            subprocess.run(
                ["git", "config", "core.quotepath", "true"], cwd=repo, check=True
            )
            write_files(
                repo,
                {
                    "sub/支付模块.py": "x = 1\n" * 15,
                    "other/ignored_outside_sub.py": "y = 1\n" * 15,
                },
            )
            code, report = run_json(
                repo / "sub", "--changed-only", "--max-prod-lines", "10"
            )
            self.assertEqual(code, 1, report)
            self.assertEqual([i["path"] for i in report["issues"]], ["支付模块.py"])

    def test_module_mode_and_file_location_import(self) -> None:
        script_path = Path(__file__).resolve().parent / "code_lint.py"
        repo_root = script_path.parent.parent
        proc = subprocess.run(
            [sys.executable, "-m", "scripts.code_lint", "--help"],
            cwd=repo_root,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        loader_code = (
            "import importlib.util, sys; "
            "spec = importlib.util.spec_from_file_location('cl_iso', sys.argv[1]); "
            "mod = importlib.util.module_from_spec(spec); "
            "sys.modules[spec.name] = mod; "
            "spec.loader.exec_module(mod); "
            "assert callable(mod.inspect_repo)"
        )
        with tempfile.TemporaryDirectory() as tmp:
            iso_proc = subprocess.run(
                [sys.executable, "-c", loader_code, str(script_path)],
                cwd=tmp,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(iso_proc.returncode, 0, iso_proc.stderr)


if __name__ == "__main__":
    unittest.main()
