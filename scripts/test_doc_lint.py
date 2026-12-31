"""doc_lint.py 单元测试（仅依赖 Python 3 标准库）。"""

from __future__ import annotations

import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import doc_lint


def run_lint(args: list[str]) -> tuple[int, dict]:
    stdout = io.StringIO()
    with contextlib.redirect_stdout(stdout):
        code = doc_lint.main([*args, "--json"])
    return code, json.loads(stdout.getvalue())


def write_file(base: Path, rel_path: str, content: str) -> None:
    target = base / rel_path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8")


class DocLintTests(unittest.TestCase):
    def test_clean_docs_tree_passes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            write_file(
                root,
                "README.md",
                "# 项目入口\n\n- [文档总览](docs/README.md)\n",
            )
            write_file(
                root,
                "docs/README.md",
                "# 文档总览\n\n- [需求](requirements/README.md)\n",
            )
            write_file(
                root,
                "docs/requirements/README.md",
                "# 需求索引\n\n- [认证流程](认证流程.md#登录规则)\n",
            )
            write_file(
                root,
                "docs/requirements/认证流程.md",
                "# 认证流程\n\n## 登录规则\n\n- 使用会话鉴权。\n",
            )

            code, report = run_lint(["--root", str(root)])
            self.assertEqual(code, 0)
            self.assertEqual(report["doc_count"], 4)
            self.assertEqual(report["issue_count"], 0)

    def test_docs_tree_ignores_hidden_and_build_dirs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            write_file(root, "README.md", "# 根\n\n- [索引](docs/README.md)\n")
            write_file(root, "docs/README.md", "# 索引\n")
            write_file(root, "docs/.obsidian/scratch.md", "# 私有笔记\n")
            write_file(root, "docs/node_modules/pkg/README.md", "# 依赖说明\n")
            write_file(root, "build/output.md", "# 产物\n")

            code, report = run_lint(["--root", str(root)])
            self.assertEqual(code, 0)
            self.assertEqual(report["doc_count"], 2)
            self.assertEqual(report["issue_count"], 0)

    def test_broken_link_anchor_and_orphan_detected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            write_file(
                root,
                "README.md",
                "# 根\n\n- [文档](docs/README.md)\n",
            )
            write_file(
                root,
                "docs/README.md",
                "# 文档\n\n- [缺失](missing.md)\n- [坏锚点](a.md#不存在)\n",
            )
            write_file(root, "docs/a.md", "# 标题\n")
            write_file(root, "docs/orphan.md", "# 孤立\n")

            code, report = run_lint(["--root", str(root)])
            self.assertEqual(code, 1)
            rules = {item["rule"] for item in report["issues"]}
            self.assertIn("broken-link", rules)
            self.assertIn("broken-anchor", rules)
            self.assertIn("orphan-doc", rules)

    def test_link_to_non_docs_markdown_checks_anchor_ignoring_fences(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            write_file(
                root,
                "README.md",
                "# 根\n\n- [文档](docs/README.md)\n- [代理真锚点](AGENTS.md#真实标题)\n- [代理假锚点](AGENTS.md#围栏假标题)\n",
            )
            write_file(root, "docs/README.md", "# 文档\n")
            write_file(
                root,
                "AGENTS.md",
                "# 约定\n\n```markdown\n## 围栏假标题\n```\n\n## 真实标题\n",
            )

            code, report = run_lint(["--root", str(root)])
            self.assertEqual(code, 1)
            self.assertEqual(len(report["issues"]), 1)
            self.assertEqual(report["issues"][0]["rule"], "broken-anchor")
            self.assertIn("围栏假标题", report["issues"][0]["message"])

    def test_naming_and_missing_dir_index_detected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            write_file(root, "README.md", "# 根\n\n- [文档](docs/README.md)\n")
            write_file(
                root, "docs/README.md", "# 文档\n\n- [坏名](BadDir/带 空格.md)\n"
            )
            write_file(root, "docs/BadDir/带 空格.md", "# 正文\n")

            code, report = run_lint(["--root", str(root)])
            self.assertEqual(code, 1)
            rules = {item["rule"] for item in report["issues"]}
            self.assertIn("filename-space", rules)
            self.assertIn("dir-naming", rules)
            self.assertIn("missing-dir-readme", rules)

    def test_intermediate_dir_without_own_docs_still_needs_index(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            write_file(root, "README.md", "# 根\n\n- [文档](docs/README.md)\n")
            write_file(root, "docs/README.md", "# 文档\n\n- [乙](a/b/README.md)\n")
            write_file(root, "docs/a/b/README.md", "# 乙\n")
            _, report = run_lint(["--root", str(root)])
            self.assertEqual(
                [(i["rule"], i["path"]) for i in report["issues"]],
                [("missing-dir-readme", "docs/a")],
            )

    def test_table_cells_handle_escaped_and_multi_backtick_pipes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            write_file(
                root,
                "README.md",
                (
                    "# 表格\n\n"
                    "| 字段 | 示例 | 备注 |\n"
                    "| --- | --- | --- |\n"
                    r"| 枚举 | `A \| B \| C \| D \| E \| F` | 正常 |" + "\n"
                    "| 联合 | `int | str | bool | None | float | bytes` | 正常 |\n"
                    "| 双反引号 | ``a|b|c|d|e|f|g`` | 正常 |\n"
                    r"| 尾反斜杠 | `C:\` | 正常 |" + "\n"
                ),
            )

            code, report = run_lint(["--root", str(root)])
            self.assertEqual(code, 0, report)
            self.assertEqual(
                doc_lint.split_table_cells(r"| 尾反斜杠 | `C:\` | 正常 |"),
                ["尾反斜杠", r"`C:\`", "正常"],
            )
            self.assertEqual(
                doc_lint.split_table_cells("| 双反引号 | ``a|b|c|d|e|f`` | 正常 |"),
                ["双反引号", "``a|b|c|d|e|f``", "正常"],
            )

    def test_wide_table_counts_visible_inline_code_width(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            long_code = "`" + "very_long_identifier_" * 6 + "`"
            write_file(
                root,
                "README.md",
                f"# 宽表\n\n| 字段 | 说明 |\n| --- | --- |\n| {long_code} | {long_code} |\n",
            )

            code, report = run_lint(["--root", str(root), "--max-table-width", "100"])
            self.assertEqual(code, 1)
            self.assertEqual([i["rule"] for i in report["issues"]], ["wide-table"])

    def test_borderless_gfm_wide_table_detected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            write_file(
                root,
                "README.md",
                (
                    "# 无框表\n\n"
                    "c1 | c2 | c3 | c4 | c5 | c6 | c7\n"
                    "--- | --- | --- | --- | --- | --- | ---\n"
                    "a | b | c | d | e | f | g\n"
                ),
            )

            code, report = run_lint(["--root", str(root)])
            self.assertEqual(code, 1)
            self.assertEqual(
                [i["rule"] for i in report["issues"]], ["wide-table", "wide-table"]
            )

    def test_multi_backtick_inline_code_ignores_inner_backticks_and_fake_links(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            write_file(
                root,
                "README.md",
                (
                    "# 代码段\n\n"
                    "- 示例：`` `code` [fake](missing.md) `` 搭配 [有效](#节-1)\n\n"
                    "## 节\n\n"
                    "## 节\n"
                ),
            )

            code, report = run_lint(["--root", str(root)])
            self.assertEqual(code, 0, report)

    def test_link_boundaries_query_and_docs_index_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            write_file(root, "assets/pic.png", "png")
            write_file(
                root,
                "docs/README.md",
                (
                    "# 索引\n\n"
                    "- [图](../assets/pic.png?raw=1)\n"
                    "- [查询锚点](?raw=1#索引)\n"
                    "- [绝对](/etc/hosts)\n"
                    "- [越界](../../outside.md)\n"
                ),
            )
            write_file(root, "docs/orphan.md", "# 孤立\n")

            code, report = run_lint(["--root", str(root)])
            self.assertEqual(code, 1)
            rules = {item["rule"] for item in report["issues"]}
            self.assertEqual(
                rules, {"absolute-link", "link-outside-repo", "orphan-doc"}
            )

    def test_prose_fence_and_nested_long_line_checks(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            long_prose = "这是一段连续散文描述。" * 30
            write_file(
                root,
                "README.md",
                (
                    f"# 规范反例\n\n"
                    f"{long_prose}\n\n"
                    "- 本条用于验证长度足够且含多层嵌套括号与分号的紧凑长句"
                    "（外层补充说明（内层细节）；并且附带额外分支规则导致单行过密不易扫读）。\n\n"
                    "- 短括号（如（A）；B）不应误报。\n\n"
                    "```yaml\n"
                    "unclosed: true\n"
                ),
            )

            code, report = run_lint(["--root", str(root)])
            self.assertEqual(code, 1)
            rules = [item["rule"] for item in report["issues"]]
            self.assertIn("long-prose", rules)
            self.assertIn("unclosed-fence", rules)
            self.assertEqual(rules.count("nested-long-line"), 1)

    def test_wide_multi_semicolon_line_and_custom_threshold(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            line = (
                "- "
                + "这是一条非常长的并列说明" * 4
                + "；"
                + "第二段并列说明内容" * 4
                + "；结尾。"
            )
            write_file(root, "README.md", f"# 长行\n\n{line}\n")

            code, report = run_lint(["--root", str(root), "--max-line-width", "120"])
            self.assertEqual(code, 1)
            self.assertEqual(
                [i["rule"] for i in report["issues"]], ["nested-long-line"]
            )

            code_relaxed, report_relaxed = run_lint(
                ["--root", str(root), "--max-line-width", "300"]
            )
            self.assertEqual(code_relaxed, 0, report_relaxed)

    def test_indented_fence_inside_list_ignored_for_links_and_headings(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            write_file(
                root,
                "README.md",
                (
                    "# 列表嵌套代码块\n\n"
                    "1. 示例：\n\n"
                    "    ```markdown\n"
                    "    ## 代码块假标题\n"
                    "    [假链接](not_exists.md)\n"
                    "    ```\n\n"
                    "- [有效锚点](#列表嵌套代码块)\n"
                ),
            )

            code, report = run_lint(["--root", str(root)])
            self.assertEqual(code, 0, report)

    def test_invalid_threshold_returns_exit_code_2(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            for flag in (
                "--max-table-cols",
                "--max-table-width",
                "--max-prose-chars",
                "--max-line-width",
                "--max-list-width",
                "--max-list-prose-width",
            ):
                stderr = io.StringIO()
                with contextlib.redirect_stderr(stderr):
                    code = doc_lint.main(["--root", tmp, flag, "0"])
                self.assertEqual(code, 2)
                self.assertIn(flag, stderr.getvalue())

    def test_inline_triple_backticks_not_treated_as_unclosed_fence(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            write_file(
                root,
                "README.md",
                "# 标题\n\n```inline_code```\n\n- [断链](missing.md)\n",
            )

            code, report = run_lint(["--root", str(root)])
            self.assertEqual(code, 1)
            self.assertEqual([i["rule"] for i in report["issues"]], ["broken-link"])

    def test_dot_prefixed_and_outside_docs_dir_handling(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            write_file(root, "docs/README.md", "# 文档\n")
            write_file(root, "docs/orphan.md", "# 孤立\n")

            code, report = run_lint(["--root", str(root), "--docs-dir", "./docs/"])
            self.assertEqual(code, 1)
            self.assertEqual([i["rule"] for i in report["issues"]], ["orphan-doc"])

            # 以 docs 为根，使越界目录真实存在，区别于“目录不存在”
            stderr = io.StringIO()
            with contextlib.redirect_stderr(stderr):
                outside_code = doc_lint.main(
                    ["--root", str(root / "docs"), "--docs-dir", ".."]
                )
            self.assertEqual(outside_code, 2)
            self.assertIn("--docs-dir", stderr.getvalue())

    def test_all_md_still_validates_docs_naming_and_uppercase_schemes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            write_file(
                root,
                "README.md",
                "# 根\n\n- [外链](HTTPS://example.com)\n- [文档](docs/README.md)\n",
            )
            write_file(root, "docs/README.md", "# 文档\n\n- [坏目录](BadDir/a.md)\n")
            write_file(root, "docs/BadDir/a.md", "# 正文\n")

            code, report = run_lint(["--root", str(root), "--all-md"])
            self.assertEqual(code, 1)
            rules = {item["rule"] for item in report["issues"]}
            self.assertEqual(rules, {"dir-naming", "missing-dir-readme"})

    def test_symlink_outside_repo_reported_without_crash(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, tempfile.TemporaryDirectory() as ext:
            root = Path(tmp)
            outside = Path(ext) / "secret.md"
            outside.write_text("# 外部\n", encoding="utf-8")
            write_file(root, "README.md", "# 根\n\n- [文档](docs/README.md)\n")
            write_file(root, "docs/README.md", "# 文档\n\n- [子目录](sub/)\n")
            (root / "docs" / "escape.md").symlink_to(outside)
            (root / "docs" / "sub").mkdir(parents=True, exist_ok=True)
            (root / "docs" / "sub" / "README.md").symlink_to(outside)

            code, report = run_lint(["--root", str(root)])
            self.assertEqual(code, 1)
            self.assertTrue(
                all(i["rule"] == "link-outside-repo" for i in report["issues"])
            )
            self.assertEqual(len(report["issues"]), 3)

    def test_dead_symlinks_and_md_named_dirs_do_not_stop_the_scan(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            index = "# 文档\n\n- [缺](missing.md)\n- [专题](topic.md/a.md)\n"
            write_file(root, "docs/README.md", index)
            write_file(root, "docs/topic.md/README.md", "# 专题\n\n- [甲](a.md)\n")
            write_file(root, "docs/topic.md/a.md", "# 甲\n\n- [索引](README.md)\n")
            (root / "README.md").symlink_to("removed.md")
            (root / "docs" / "dead.md").symlink_to("removed.md")
            (root / "docs" / "loop.md").symlink_to("loop.md")

            for args in ([], ["--all-md"]):
                code, report = run_lint(["--root", str(root), *args])
                self.assertEqual(code, 1)
                self.assertEqual(report["doc_count"], 3)
                broken = [
                    (i["path"], i["line"])
                    for i in report["issues"]
                    if i["rule"] == "broken-link"
                ]
                self.assertEqual(
                    broken,
                    [
                        ("README.md", 1),
                        ("docs/README.md", 3),
                        ("docs/dead.md", 1),
                        ("docs/loop.md", 1),
                    ],
                )

    def test_link_to_md_named_dir_or_null_byte_path_does_not_crash(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "topic.md").mkdir()
            write_file(root, "README.md", "[甲](topic.md#a)\n\n[乙](a%00b.md)\n")
            code, report = run_lint(["--root", str(root)])
            self.assertEqual(code, 1)
            self.assertEqual(
                [(i["rule"], i["line"]) for i in report["issues"]],
                [("broken-link", 3)],
            )

    def assert_rules(self, cases: dict[str, tuple[str, list[str]]]) -> None:
        """逐例写入 README.md 正文并断言检出规则；仓内固定存在 b.md、b(1).md。"""
        for name, (body, expected) in cases.items():
            with self.subTest(name), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                nav = "\n- [乙](b.md)\n- [丙](b(1).md)\n"
                write_file(root, "README.md", body + nav)
                write_file(root, "b.md", "# 乙\n")
                write_file(root, "b(1).md", "# 丙\n")
                _, report = run_lint(["--root", str(root)])
                self.assertEqual([i["rule"] for i in report["issues"]], expected)

    def test_reference_html_and_nested_links_are_checked(self) -> None:
        self.assert_rules(
            {
                "引用式": ("见 [甲][a]\n\n[a]: missing.md\n", ["broken-link"]),
                "HTML": ('<img src="missing.png">\n', ["broken-link"]),
                "徽章外层": ("[![图](b.md)](missing.md)\n", ["broken-link"]),
                "未转义空格": ("[甲](my file.md)\n", ["broken-link"]),
                "脚注": ("文[^1]\n\n[^1]: 说明\n", []),
                "转义方括号": ("\\[甲\\](missing.md)\n", []),
            }
        )

    def test_reference_navigation_requires_usage(self) -> None:
        for body, expected in (
            ("见 [甲][a]\n\n[a]: b.md\n", []),
            ("[![图](pic.png)](b.md)\n", []),
            ("[a]: b.md\n", ["orphan-doc"]),
            ("![图](b.md)\n", ["orphan-doc"]),
        ):
            with self.subTest(body), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                write_file(root, "README.md", f"# 根\n\n{body}")
                write_file(root, "b.md", "# 乙\n")
                write_file(root, "pic.png", "png")
                _, report = run_lint(["--root", str(root)])
                self.assertEqual([i["rule"] for i in report["issues"]], expected)

    def test_comments_fences_and_front_matter_boundaries(self) -> None:
        bad = "[甲](missing.md)"
        self.assert_rules(
            {
                "多行注释": (f"<!--\n{bad}\n-->\n", []),
                "注释后同行": (f"<!-- 注 --> {bad}\n", ["broken-link"]),
                "行内代码注释符": (f"`<!--` {bad}\n", ["broken-link"]),
                "围栏内注释符": (f"```\n<!--\n```\n\n{bad}\n", ["broken-link"]),
                "未闭合注释": (
                    "正文\n\n<!-- 注\n",
                    ["unclosed-comment", "orphan-doc", "orphan-doc"],
                ),
                "引用块围栏": (f"> ```\n> {bad}\n> ```\n", []),
                "引用结束即闭合": (f"> ```\n> 码\n\n{bad}\n", ["broken-link"]),
                "列表项围栏": (f"- ```\n  {bad}\n  ```\n", []),
                "front matter": (f"---\nname: x\ndesc: {'长' * 300}\n---\n", []),
                "开头分隔线": (f"---\n\n{bad}\n\n---\n", ["broken-link"]),
            }
        )

    def test_heading_and_html_anchor_forms(self) -> None:
        self.assert_rules(
            {
                "Setext": ("标题\n====\n\n[甲](#标题)\n", []),
                "缩进": (" ## 标题\n\n[甲](#标题)\n", []),
                "下划线强调": ("# _斜体_ 标题\n\n[甲](#斜体-标题)\n", []),
                "蛇形命名": ("# snake_case_name\n\n[甲](#snake_case_name)\n", []),
                "代码泛型": ("# `Vec<T>` 用法\n\n[甲](#vect-用法)\n", []),
                "HTML 锚点": ('<a id="k"></a>\n\n[甲](#k)\n', []),
                "空锚点回顶部": ('[甲](#) [甲](b.md#) <a href="#">顶</a>\n', []),
                "页内坏锚点": ("[甲](#无)\n", ["broken-anchor"]),
            }
        )

    def test_long_list_line_hard_limit(self) -> None:
        item = "- " + "说明" * 80 + "；结尾。\n"
        self.assert_rules({"单分号超长列表行": (item, ["long-list-line"])})

    def test_pseudo_list_prose_multi_sentence_and_multi_parens_detected(self) -> None:
        pseudo_prose = (
            "- **自动裁决与自主解决**：任务范围内，事实可定论或推演收敛出明确更优解，"
            "不改变已确认需求与设计、不破坏公开契约、无重大价值权衡且不属于确认事项时，"
            "直接自动裁决落地并验证，不逐项请示，同时在交付时说明事实依据、关键取舍、改法与验证结果。\n"
        )
        multi_sentence = (
            "- 第一件事先从源码、上游已确认文档、提交历史与实验输出核实事实，确保结论有据可查且没有隐含副作用。"
            "第二件事再结合产品目标、用户实际使用场景、易用性与实现维护代价收敛出最简方案后统一落地。\n"
        )
        multi_parens = (
            "- 事实无法定论或确认事项有多种做法（含仍拿不准是否改变需求或设计）时，"
            "先做完不受影响的工作（流程规定立即停报的除外），再基于上述推演合并给出"
            "（篇幅与影响相称），并列出选项与推荐理由。\n"
        )
        # 正常对照：长行内代码撑宽但纯文本不超 220、短多句、短三括号与开头两句引言均不误报
        code_heavy = (
            "- 运行 `python3 scripts/module_gate.py --repo . --docs docs/design/server "
            "--module demo-account --tier full_module --json` 核对路由、数据表与反骨架占位。\n"
        )
        short_multi_sent = "- 仅做只读检查。不改项目文件。\n"
        short_three_parens = "- 范围（甲）、边界（乙）与输出（丙）保持一致。\n"
        short_intro = "本节概述核心目标。适用于常规维护与发布前核查。\n\n"
        single_quote_end = (
            "- 确认全部前置条件均已满足并且无未决风险、无外部环境污染、无越权改动、"
            "无遗漏边界用例，按既有流程执行完整验证后统一输出结果，确保系统最终对外显式报告“本次任务已经完整执行并验收通过。”\n"
        )
        single_bold_end = (
            "- 确认全部前置条件均已满足并且无未决风险、无外部环境污染、无越权改动、"
            "无遗漏边界用例，按既有流程执行完整验证后统一输出结果，**必须满足全部验收口径、边界覆盖、异常恢复与回滚演练要求。**\n"
        )
        self.assert_rules(
            {
                "伪列表纯散文超宽": (pseudo_prose, ["long-list-line"]),
                "列表多句完整叙述": (multi_sentence, ["nested-long-line"]),
                "列表三对并列括号超密": (multi_parens, ["nested-long-line"]),
                "长命令代码不误杀": (code_heavy, []),
                "短多句不误杀": (short_multi_sent, []),
                "短三括号不误杀": (short_three_parens, []),
                "简短两句引言不误杀": (short_intro, []),
                "行尾引号内单句不误杀": (single_quote_end, []),
                "行尾粗体内单句不误杀": (single_bold_end, []),
            }
        )
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            write_file(root, "README.md", f"# 阈值放宽\n\n{pseudo_prose}")
            code, report = run_lint(
                ["--root", str(root), "--max-list-prose-width", "300"]
            )
            self.assertEqual(code, 0, report)

    def test_docs_topics_named_like_ignored_dirs_are_checked(self) -> None:
        for name in ("build", "worktrees"):
            with self.subTest(name), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                write_file(root, "README.md", "# 根\n\n- [文档](docs/README.md)\n")
                index = f"# 文档\n\n- [主题]({name}/README.md)\n"
                bad = "# 主题\n\n- [缺](missing.md)\n"
                write_file(root, "docs/README.md", index)
                write_file(root, f"docs/{name}/README.md", bad)
                write_file(root, f"{name}/scratch.md", bad)
                for args in ([], ["--all-md"]):
                    _, report = run_lint(["--root", str(root), *args])
                    self.assertEqual(
                        [(i["rule"], i["path"]) for i in report["issues"]],
                        [("broken-link", f"docs/{name}/README.md")],
                    )

    def test_all_md_covers_agent_text_without_orphan_noise(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            write_file(root, "README.md", "# 根\n")
            write_file(root, "docs/README.md", "# 文档\n")
            write_file(root, "AGENTS.md", "# 规范\n")
            write_file(
                root,
                ".claude/skills/a/SKILL.md",
                "---\nname: a\ndescription: Verify agent text scanning in hidden dir.\n---\n\n# 技能\n\n[缺](no.md)\n",
            )
            write_file(root, ".claude/worktrees/w/x.md", "[缺](no.md)\n")
            _, report = run_lint(["--root", str(root), "--all-md"])
            self.assertEqual(
                [(i["rule"], i["path"]) for i in report["issues"]],
                [
                    ("broken-link", ".claude/skills/a/SKILL.md"),
                    ("orphan-doc", "docs/README.md"),
                ],
            )

    def test_empty_scan_and_missing_docs_dir_return_exit_code_2(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            for args, hint in (([], "未找到"), (["--docs-dir", "doc"], "--docs-dir")):
                stderr = io.StringIO()
                with contextlib.redirect_stderr(stderr):
                    code = doc_lint.main(["--root", tmp, *args])
                self.assertEqual(code, 2)
                self.assertIn(hint, stderr.getvalue())

    def test_invalid_encoding_reported_with_path(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "README.md").write_bytes("# 标题\n".encode("gbk"))
            code, report = run_lint(["--root", str(root)])
            self.assertEqual(code, 1)
            self.assertEqual(
                [(i["rule"], i["path"]) for i in report["issues"]],
                [("invalid-encoding", "README.md")],
            )

    def test_skill_frontmatter_contract_validates_fields_and_length(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            write_file(root, "README.md", "# 根\n\n- [技能](skills/README.md)\n")
            write_file(
                root,
                "skills/README.md",
                "# 技能\n\n- [ok](ok-skill/SKILL.md)\n"
                "- [nofm](no-fm/SKILL.md)\n"
                "- [mismatch](dir-a/SKILL.md)\n"
                "- [long](long-desc/SKILL.md)\n"
                "- [badbool](bad-bool/SKILL.md)\n",
            )
            write_file(
                root,
                "skills/ok-skill/SKILL.md",
                "---\nname: ok-skill\ndescription: >-\n  Verify database schema migrations safely.\n"
                "metadata:\n  author: local\n---\n\n# Ok\n",
            )
            write_file(root, "skills/no-fm/SKILL.md", "# 缺头\n")
            write_file(
                root,
                "skills/dir-a/SKILL.md",
                "---\nname: Bad_Name\ndescription: Handle cache warmup.\n---\n\n# 错名\n",
            )
            write_file(
                root,
                "skills/long-desc/SKILL.md",
                f"---\nname: long-desc\ndescription: {'x' * 1025}\n---\n\n# 超长\n",
            )
            write_file(
                root,
                "skills/bad-bool/SKILL.md",
                "---\nname: bad-bool\ndescription: Run billing audit.\n"
                "disable-model-invocation: yes\n---\n\n# 非法布尔\n",
            )
            code, report = run_lint(["--root", str(root), "--all-md"])
            self.assertEqual(code, 1)
            got = [(i["rule"], i["path"]) for i in report["issues"]]
            self.assertIn(("skill-frontmatter", "skills/no-fm/SKILL.md"), got)
            self.assertIn(("skill-name-format", "skills/dir-a/SKILL.md"), got)
            self.assertIn(("skill-name-mismatch", "skills/dir-a/SKILL.md"), got)
            self.assertIn(
                ("skill-description-too-long", "skills/long-desc/SKILL.md"), got
            )
            self.assertIn(("skill-frontmatter", "skills/bad-bool/SKILL.md"), got)
            self.assertNotIn("skills/ok-skill/SKILL.md", [p for _, p in got])

    def test_skill_trigger_overlap_detects_collision_and_respects_exclusions(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            write_file(root, "README.md", "# 根\n\n- [技能](skills/README.md)\n")
            write_file(
                root,
                "skills/README.md",
                "# 技能\n\n- [a](verify-web/SKILL.md)\n- [b](check-web/SKILL.md)\n"
                "- [c](manual-web/SKILL.md)\n",
            )
            write_file(
                root,
                "skills/verify-web/SKILL.md",
                "---\nname: verify-web\n"
                "description: Verify runtime browser layout, network waterfall, and isolated container flows.\n"
                "---\n\n# A\n",
            )
            write_file(
                root,
                "skills/check-web/SKILL.md",
                "---\nname: check-web\n"
                "description: Verify runtime browser layout, network waterfall, and isolated container tests.\n"
                "---\n\n# B\n",
            )
            write_file(
                root,
                "skills/manual-web/SKILL.md",
                "---\nname: manual-web\n"
                "description: Verify runtime browser layout, network waterfall, and isolated container flows.\n"
                "disable-model-invocation: true\n---\n\n# C\n",
            )
            code, report = run_lint(["--root", str(root), "--all-md"])
            self.assertEqual(code, 1)
            overlap_paths = [
                i["path"]
                for i in report["issues"]
                if i["rule"] == "skill-trigger-overlap"
            ]
            self.assertEqual(overlap_paths, ["skills/verify-web/SKILL.md"])

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            write_file(root, "README.md", "# 根\n\n- [技能](skills/README.md)\n")
            write_file(
                root,
                "skills/README.md",
                "# 技能\n\n- [a](runtime-check/SKILL.md)\n- [b](schema-lint/SKILL.md)\n",
            )
            write_file(
                root,
                "skills/runtime-check/SKILL.md",
                "---\nname: runtime-check\n"
                "description: Execute browser integration tests and container smoke checks. "
                "Do not use for database schema migration linting or SQL query review.\n"
                "---\n\n# A\n",
            )
            write_file(
                root,
                "skills/schema-lint/SKILL.md",
                "---\nname: schema-lint\n"
                "description: Review database schema migration linting and SQL query plans. "
                "Do not use for browser integration tests or container smoke checks.\n"
                "---\n\n# B\n",
            )
            code, report = run_lint(["--root", str(root), "--all-md"])
            self.assertEqual(code, 0, report)


if __name__ == "__main__":
    unittest.main()
