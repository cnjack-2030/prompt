"""contract_lint.py 公开 CLI 行为与合成反例回归测试。"""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent / "contract_lint.py"


def _run_cli(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(SCRIPT), *args],
        capture_output=True,
        text=True,
        check=False,
    )


class ContractLintTests(unittest.TestCase):
    def test_rust_double_option_requires_deserialize_with_on_deserialize_structs(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "src").mkdir()
            (root / "src" / "dto.rs").write_text(
                """
use serde::Deserialize;

#[derive(Debug, Deserialize)]
pub struct BadPatchReq {
    pub title: Option<String>,
    pub expires_at: Option<Option<String>>,
}

#[derive(Debug, Deserialize)]
pub struct GoodPatchReq {
    #[serde(default, deserialize_with = "deserialize_double_option")]
    pub expires_at: Option<Option<String>>,
    #[serde(skip_deserializing)]
    pub internal_cache: Option<Option<i64>>,
}

// 非 Deserialize 内部结构体允许使用 Option<Option<T>>
#[derive(Debug, Clone)]
pub struct InternalPatchPlan {
    pub retry_after: Option<Option<i64>>,
}
""".lstrip(),
                encoding="utf-8",
            )

            proc = _run_cli("--root", str(root), "--json")
            self.assertEqual(proc.returncode, 1)
            report = json.loads(proc.stdout)
            self.assertEqual(report["issue_count"], 1)
            issue = report["issues"][0]
            self.assertEqual(issue["rule"], "rust-patch-double-option")
            self.assertIn("BadPatchReq.expires_at", issue["message"])
            self.assertIn("deserialize_double_option", issue["hint"])

    def test_openapi_duplicate_toschema_detected_and_disambiguated_by_as(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "src" / "mod_a").mkdir(parents=True)
            (root / "src" / "mod_b").mkdir(parents=True)
            (root / "src" / "mod_a" / "dto.rs").write_text(
                """
#[derive(Debug, ToSchema)]
pub struct ItemResp {
    pub id: String,
}

#[derive(Debug, ToSchema)]
#[schema(as = mod_a::SafeResp)]
pub struct SafeResp {
    pub id: String,
}

#[cfg(test)]
mod tests {
    #[derive(ToSchema)]
    pub struct ItemResp {
        pub mock: bool,
    }
}
""".lstrip(),
                encoding="utf-8",
            )
            (root / "src" / "mod_b" / "dto.rs").write_text(
                """
#[derive(Debug, utoipa::ToSchema)]
pub struct ItemResp {
    pub code: i32,
}

#[derive(Debug, ToSchema)]
#[schema(as = mod_b::SafeResp)]
pub struct SafeResp {
    pub code: i32,
}
""".lstrip(),
                encoding="utf-8",
            )

            # 全仓扫描精准拦截两个生产 ItemResp，放行 #[schema(as = ...)] 与 #[cfg(test)]
            proc = _run_cli("--root", str(root), "--json")
            self.assertEqual(proc.returncode, 1)
            report = json.loads(proc.stdout)
            self.assertEqual(report["issue_count"], 2)
            self.assertTrue(
                all(i["rule"] == "openapi-duplicate-schema" for i in report["issues"])
            )
            paths = {i["path"] for i in report["issues"]}
            self.assertEqual(paths, {"src/mod_a/dto.rs", "src/mod_b/dto.rs"})

            # 局部 --paths 扫描仍做全仓交叉比对，精准报告目标侧碰撞
            proc_scoped = _run_cli(
                "--root", str(root), "--paths", "src/mod_b/dto.rs", "--json"
            )
            self.assertEqual(proc_scoped.returncode, 1)
            scoped_report = json.loads(proc_scoped.stdout)
            self.assertEqual(scoped_report["issue_count"], 1)
            self.assertEqual(scoped_report["issues"][0]["path"], "src/mod_b/dto.rs")

    def test_shell_silent_infra_env_and_hardcoded_docker_in_scripts(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "scripts").mkdir()
            (root / "deploy").mkdir()

            # 反例 1：静默吞错跳过容器 env 加载
            (root / "scripts" / "verify_bad.sh").write_text(
                """#!/usr/bin/env bash
set -euo pipefail
if env_out="$(./scripts/apple-container-test.sh env 2>/dev/null)"; then
  eval "$env_out"
fi
cargo test
""",
                encoding="utf-8",
            )
            # 反例 2：scripts/ 下未做平台适配直接硬编码 docker compose
            (root / "scripts" / "local_up_bad.sh").write_text(
                """#!/usr/bin/env bash
set -euo pipefail
docker compose up -d
""",
                encoding="utf-8",
            )
            # 正例 1：scripts/ 下有 uname 平台适配
            (root / "scripts" / "local_up_good.sh").write_text(
                """#!/usr/bin/env bash
set -euo pipefail
if [[ "$(uname -s)" == "Darwin" ]]; then
  container run -d postgres:18
else
  docker compose up -d
fi
""",
                encoding="utf-8",
            )
            # 正例 2：deploy/ 属 Linux 服务器运维脚本不误报
            (root / "deploy" / "deploy.sh").write_text(
                """#!/usr/bin/env bash
docker compose -f docker-compose.yml up -d
""",
                encoding="utf-8",
            )

            proc = _run_cli("--root", str(root), "--json")
            self.assertEqual(proc.returncode, 1)
            report = json.loads(proc.stdout)
            found = {(i["rule"], i["path"]) for i in report["issues"]}
            self.assertEqual(
                found,
                {
                    ("shell-silent-infra-env", "scripts/verify_bad.sh"),
                    ("shell-macos-hardcoded-docker", "scripts/local_up_bad.sh"),
                },
            )

    def test_clean_repo_passes_and_invalid_cli_returns_2(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "src").mkdir()
            (root / "src" / "lib.rs").write_text(
                "#[derive(Debug, Deserialize)]\npub struct Req { pub name: Option<String> }\n",
                encoding="utf-8",
            )
            proc_ok = _run_cli("--root", str(root), "--json")
            self.assertEqual(proc_ok.returncode, 0, proc_ok.stdout + proc_ok.stderr)

            proc_mutex = _run_cli(
                "--root", str(root), "--paths", "src", "--changed-only"
            )
            self.assertEqual(proc_mutex.returncode, 2)

            proc_escape = _run_cli("--root", str(root), "--paths", "../outside")
            self.assertEqual(proc_escape.returncode, 2)

    def test_rust_nested_block_comments_bracket_attrs_and_multiline_fields(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "src").mkdir()
            (root / "src" / "edge.rs").write_text(
                """
/*
#[derive(ToSchema, Deserialize)]
pub struct IgnoredInComment {
    /* nested comment */
    pub x: Option<Option<String>>,
}
*/

#[derive(Debug, Deserialize, ToSchema)]
#[schema(example = json!(["a"]), as = edge::BracketSafe)]
pub struct BracketSafe {
    #[serde(rename = "[k]", deserialize_with = "deserialize_double_option")]
    pub wrapped:
        Option<
            Option<String>,
        >,
    pub missing_deser:
        Option<
            Option<i64>,
        >,
}
""".lstrip(),
                encoding="utf-8",
            )
            (root / "src" / "other.rs").write_text(
                """
#[derive(Debug, ToSchema)]
#[schema(as = other::BracketSafe)]
pub struct BracketSafe {
    pub id: i64,
}
""".lstrip(),
                encoding="utf-8",
            )

            proc = _run_cli("--root", str(root), "--json")
            self.assertEqual(proc.returncode, 1)
            report = json.loads(proc.stdout)
            self.assertEqual(report["issue_count"], 1, report)
            issue = report["issues"][0]
            self.assertEqual(issue["rule"], "rust-patch-double-option")
            self.assertIn("BracketSafe.missing_deser", issue["message"])

    def test_shell_heredoc_ignored_and_or_true_silent_env_caught(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "scripts").mkdir()
            (root / "scripts" / "heredoc_ok.sh").write_text(
                """#!/usr/bin/env bash
set -euo pipefail
cat <<'EOF'
docker compose up -d
EOF
""",
                encoding="utf-8",
            )
            (root / "scripts" / "or_true_bad.sh").write_text(
                """#!/usr/bin/env bash
set -euo pipefail
env_out="$(./scripts/apple-container-test.sh env 2>/dev/null || true)"
eval "$env_out"
""",
                encoding="utf-8",
            )

            proc = _run_cli("--root", str(root), "--json")
            self.assertEqual(proc.returncode, 1)
            report = json.loads(proc.stdout)
            self.assertEqual(
                [(i["rule"], i["path"]) for i in report["issues"]],
                [("shell-silent-infra-env", "scripts/or_true_bad.sh")],
            )

    def test_git_changed_only_handles_non_ascii_and_subdir_root(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td) / "repo"
            sub = repo / "subpkg"
            (sub / "src").mkdir(parents=True)
            subprocess.run(
                ["git", "-C", str(repo), "init"], check=True, capture_output=True
            )
            subprocess.run(
                ["git", "-C", str(repo), "config", "user.email", "t@example.com"],
                check=True,
                capture_output=True,
            )
            subprocess.run(
                ["git", "-C", str(repo), "config", "user.name", "Tester"],
                check=True,
                capture_output=True,
            )
            (sub / "src" / "契约.rs").write_text(
                "#[derive(Deserialize)]\npub struct PatchReq {\n    pub v: Option<Option<String>>,\n}\n",
                encoding="utf-8",
            )

            proc = _run_cli("--root", str(sub), "--changed-only", "--json")
            self.assertEqual(proc.returncode, 1)
            report = json.loads(proc.stdout)
            self.assertEqual(report["issue_count"], 1, report)
            self.assertEqual(report["issues"][0]["path"], "src/契约.rs")

    def test_symlink_loop_does_not_duplicate_schema_scans(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            (root / "src").mkdir()
            (root / "src" / "loop").symlink_to(root)
            (root / "src" / "dto.rs").write_text(
                "#[derive(ToSchema)]\npub struct UniqueDto { pub id: i64 }\n",
                encoding="utf-8",
            )
            proc = _run_cli("--root", str(root), "--json")
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            report = json.loads(proc.stdout)
            self.assertEqual(report["scanned_rust_files"], 1)
            self.assertEqual(report["schema_declarations"], 1)

    def test_rust_char_quote_literal_single_line_struct_and_commented_platform_guard(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "src").mkdir()
            (root / "scripts").mkdir()
            # 含字符字面量 '"' 与 b'"' 后紧跟注释掉的 ToSchema，以及单行 Deserialize 结构体
            (root / "src" / "lexer.rs").write_text(
                """
pub fn is_quote(ch: char, byte: u8) -> bool {
    ch == '"' || byte == b'"'
}
/*
#[derive(ToSchema)]
pub struct FakeCommentedSchema { pub id: i64 }
*/
#[derive(Deserialize)]
pub struct InlinePatch { pub note: Option<Option<String>> }
""".lstrip(),
                encoding="utf-8",
            )
            # 注释中的 Darwin / container 不得放行下方真实硬编码 docker compose
            (root / "scripts" / "comment_only_guard.sh").write_text(
                """#!/usr/bin/env bash
# TODO: 后续适配 Darwin 与 container run
docker compose up -d
""",
                encoding="utf-8",
            )

            proc = _run_cli("--root", str(root), "--json")
            self.assertEqual(proc.returncode, 1)
            report = json.loads(proc.stdout)
            self.assertEqual(report["schema_declarations"], 0, report)
            found = {(i["rule"], i["path"]) for i in report["issues"]}
            self.assertEqual(
                found,
                {
                    ("rust-patch-double-option", "src/lexer.rs"),
                    ("shell-macos-hardcoded-docker", "scripts/comment_only_guard.sh"),
                },
            )

    def test_cfg_attr_toschema_inline_comma_attr_inline_shell_comment_and_bad_utf8(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "src").mkdir()
            (root / "scripts").mkdir()
            # 非 UTF-8 文件不得导致崩溃
            (root / "src" / "binary_fixture.rs").write_bytes(b"\xff\xfe\x00bad")
            # 单行内联结构体含带逗号的 serde 属性应精准放行，缺属性的多字段单行应检出
            (root / "src" / "inline.rs").write_text(
                """
#[derive(Deserialize)]
pub struct GoodInline { #[serde(default, deserialize_with = "d")] pub x: Option<Option<String>> }
#[derive(Deserialize)]
pub struct BadInline { #[serde(default)] pub a: i32, pub x: Option<Option<String>> }
""".lstrip(),
                encoding="utf-8",
            )
            # cfg_attr(..., derive(ToSchema)) 与普通 ToSchema 同名冲突应被检出，且 doc 字符串中的 derive 不误报
            (root / "src" / "cfg_a.rs").write_text(
                '#[cfg_attr(feature = "openapi", derive(ToSchema))]\npub struct CfgDup { pub a: i32 }\n'
                '#[doc = "derive(ToSchema)"]\npub struct DocOnly { pub b: i32 }\n',
                encoding="utf-8",
            )
            (root / "src" / "cfg_b.rs").write_text(
                "#[derive(ToSchema)]\npub struct CfgDup { pub b: i32 }\n",
                encoding="utf-8",
            )
            # 行尾内联注释里的 Darwin 不得放行硬编码 docker
            (root / "scripts" / "inline_comment.sh").write_text(
                "#!/usr/bin/env bash\ndocker compose up -d # TODO Darwin\n",
                encoding="utf-8",
            )

            proc = _run_cli("--root", str(root), "--json")
            self.assertEqual(proc.returncode, 1)
            report = json.loads(proc.stdout)
            self.assertEqual(report["schema_declarations"], 2, report)
            found = {(i["rule"], i["path"]) for i in report["issues"]}
            self.assertEqual(
                found,
                {
                    ("rust-patch-double-option", "src/inline.rs"),
                    ("openapi-duplicate-schema", "src/cfg_a.rs"),
                    ("openapi-duplicate-schema", "src/cfg_b.rs"),
                    ("shell-macos-hardcoded-docker", "scripts/inline_comment.sh"),
                },
            )

    def test_cfg_test_single_line_item_and_schema_description_string_isolated(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "src").mkdir()
            # #[cfg(test)] 修饰单行测试结构体须跳过且不得误吞下一行生产结构体
            (root / "src" / "a.rs").write_text(
                """
#[cfg(test)]
#[derive(ToSchema)]
pub struct TestOnlyDto { pub id: i64 }

#[derive(ToSchema)]
pub struct RealProdDto {
    pub id: i64,
}
""".lstrip(),
                encoding="utf-8",
            )
            # description 字符串中含 "as = Fake" 不得污染 Schema 名，而真实 RealProdDto 碰撞应检出
            (root / "src" / "b.rs").write_text(
                """
#[derive(ToSchema)]
#[schema(description = "acts as = Fake")]
pub struct RealNameA { pub id: i64 }

#[derive(ToSchema)]
pub struct Fake { pub id: i64 }

#[derive(ToSchema)]
pub struct TestOnlyDto { pub prod: bool }

#[derive(ToSchema)]
pub struct RealProdDto { pub other: bool }
""".lstrip(),
                encoding="utf-8",
            )

            proc = _run_cli("--root", str(root), "--json")
            self.assertEqual(proc.returncode, 1)
            report = json.loads(proc.stdout)
            self.assertEqual(report["schema_declarations"], 5, report)
            self.assertEqual(report["issue_count"], 2, report)
            self.assertTrue(
                all("RealProdDto" in i["message"] for i in report["issues"]), report
            )

    def test_shell_quoted_heredoc_and_here_string_do_not_swallow_and_raw_string_braces_isolated(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "scripts").mkdir()
            (root / "src").mkdir()
            # 引号内 <<EOF 与 <<< here-string 不得误开启 heredoc 吞掉后续命令
            (root / "scripts" / "quoted_hd.sh").write_text(
                '#!/usr/bin/env bash\necho "hint: cat <<EOF"\ngrep -q foo <<< bar || true\ndocker compose up -d\n',
                encoding="utf-8",
            )
            # #[cfg(test)] 内跨行原始字符串含奇数双引号与 } 不得破坏块深度
            (root / "src" / "raw_brace.rs").write_text(
                """
#[cfg(test)]
mod tests {
    const S: &str = r#"odd " brace }
    still inside raw string } }
    "#;
    #[derive(ToSchema)]
    pub struct OnlyInTest { pub a: i32 }
}

#[derive(ToSchema)]
pub struct OnlyInTest { pub prod: i32 }
""".lstrip(),
                encoding="utf-8",
            )

            proc = _run_cli("--root", str(root), "--json")
            self.assertEqual(proc.returncode, 1)
            report = json.loads(proc.stdout)
            self.assertEqual(report["schema_declarations"], 1, report)
            self.assertEqual(
                [(i["rule"], i["path"]) for i in report["issues"]],
                [("shell-macos-hardcoded-docker", "scripts/quoted_hd.sh")],
            )


if __name__ == "__main__":
    unittest.main()
