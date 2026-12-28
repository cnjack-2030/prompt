"""arch_lint.py 公开 CLI 行为、跨语言边界拦截与合成反例回归测试。"""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent / "arch_lint.py"


def _run_cli(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(SCRIPT), *args],
        capture_output=True,
        text=True,
        check=False,
    )


def _write_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


class ArchLintTests(unittest.TestCase):
    def test_missing_default_config_skips_cleanly_unless_required(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            proc = _run_cli("--root", td, "--json")
            self.assertEqual(proc.returncode, 0)
            report = json.loads(proc.stdout)
            self.assertIsNone(report["config"])
            self.assertEqual(report["issue_count"], 0)

            req_proc = _run_cli("--root", td, "--require-config")
            self.assertEqual(req_proc.returncode, 2)

            explicit_proc = _run_cli("--root", td, "--config", "custom.json")
            self.assertEqual(explicit_proc.returncode, 2)

    def test_ts_vue_import_boundary_and_sibling_isolation_ignore_comments_and_strings(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _write_json(
                root / ".arch-rules.json",
                {
                    "version": 1,
                    "import_rules": [
                        {
                            "id": "renderer-no-main",
                            "from": ["src/renderer/**"],
                            "forbid": ["src/main/**", "@main/**"],
                            "hint": "渲染层请经 src/shared/ipc.ts 调用主进程能力",
                        },
                        {
                            "id": "feature-isolation",
                            "from": ["src/features/**"],
                            "forbid_cross_sibling": "src/features/*",
                            "hint": "功能目录禁止横向互导，请将共享契约下沉至 src/shared/",
                        },
                    ],
                },
            )
            (root / "src/renderer/pages").mkdir(parents=True)
            (root / "src/renderer/pages/Home.vue").write_text(
                """
<!-- <script>import ghost from '../../main/ghost'</script> -->
<template><div>hello</div></template>
<script setup lang="ts">
// import db from '../../main/db'
const fake = "import bad from '../../main/secret'"
const tpl = `escaped \\` import fake2 from '../../main/tpl'`
const re = /foo"bar/g
const decoy = "export something without semicolon"
export function helper() { return 1 }
import { openDb } from '../../main/db'
import { ok } from '../../shared/ipc'
</script>
""".lstrip(),
                encoding="utf-8",
            )
            (root / "src/features/billing").mkdir(parents=True)
            (root / "src/features/billing/service.ts").write_text(
                """
import { localHelper } from './helper';
import auth from '../auth';
import { token } from '../auth/token';
""".lstrip(),
                encoding="utf-8",
            )

            proc = _run_cli("--root", str(root), "--json")
            self.assertEqual(proc.returncode, 1)
            report = json.loads(proc.stdout)
            self.assertEqual(report["issue_count"], 3)
            by_rule = [(i["rule"], i["path"], i["line"]) for i in report["issues"]]
            self.assertEqual(
                by_rule,
                [
                    ("feature-isolation", "src/features/billing/service.ts", 2),
                    ("feature-isolation", "src/features/billing/service.ts", 3),
                    ("renderer-no-main", "src/renderer/pages/Home.vue", 10),
                ],
            )
            self.assertTrue(all("hint" in i and i["hint"] for i in report["issues"]))

    def test_rust_and_python_and_go_import_boundaries(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _write_json(
                root / ".arch-rules.json",
                {
                    "version": 1,
                    "import_rules": [
                        {
                            "id": "rust-domain-no-infra",
                            "from": ["crates/core/src/domain/**"],
                            "forbid": [
                                "crates/core/src/infra/**",
                                "crate::infra::**",
                            ],
                            "exclude_tests": True,
                            "hint": "领域层仅依赖 port trait，禁止直接依赖 infra",
                        },
                        {
                            "id": "py-domain-no-db",
                            "from": ["app/domain/**"],
                            "forbid": ["app/infra/**"],
                            "hint": "Python 领域层请经 app/ports 抽象访问基础设施",
                        },
                        {
                            "id": "go-domain-no-sql",
                            "from": ["internal/domain/**"],
                            "forbid": ["database/sql"],
                            "hint": "Go 领域层禁止直接导入 database/sql，请使用 repository 接口",
                        },
                    ],
                },
            )
            (root / "crates/core/src/domain").mkdir(parents=True)
            (root / "crates/core/src/domain/order.rs").write_text(
                """
// use crate::infra::pool;
use super::payment::Money;
use crate::infra::{
    db::Conn,
    cache::Redis,
};
use super::super::infra::legacy;

#[cfg(test)]
mod tests {
    use crate::infra::mock_db;
}
""".lstrip(),
                encoding="utf-8",
            )
            (root / "app/domain").mkdir(parents=True)
            (root / "app/domain/billing.py").write_text(
                """
# from ..infra import db
from ..infra import db
from app import infra
from .types import Invoice
""".lstrip(),
                encoding="utf-8",
            )
            (root / "internal/domain").mkdir(parents=True)
            (root / "internal/domain/user.go").write_text(
                """
package domain

import (
    "fmt"
    "database/sql"
)
const doc = `import "database/sql"`
""".lstrip(),
                encoding="utf-8",
            )

            proc = _run_cli("--root", str(root), "--json")
            self.assertEqual(proc.returncode, 1)
            report = json.loads(proc.stdout)
            rules = [i["rule"] for i in report["issues"]]
            self.assertEqual(rules.count("rust-domain-no-infra"), 3)
            self.assertEqual(rules.count("py-domain-no-db"), 2)
            self.assertEqual(rules.count("go-domain-no-sql"), 1)

    def test_pattern_rules_exclude_comments_strings_and_tests(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _write_json(
                root / ".arch-rules.json",
                {
                    "version": 1,
                    "pattern_rules": [
                        {
                            "id": "ban-use-effect",
                            "paths": ["src/**/*.{ts,tsx}"],
                            "regex": "\\buseEffect\\s*\\(",
                            "exclude_tests": True,
                            "exclude_comments_and_strings": True,
                            "hint": "请使用声明式状态原语替代 useEffect",
                        },
                        {
                            "id": "ban-rust-unwrap",
                            "paths": ["src/**/*.rs"],
                            "regex": "\\.unwrap\\s*\\(",
                            "exclude_tests": True,
                            "exclude_comments_and_strings": True,
                            "hint": "生产代码禁止 unwrap()，请使用 ? 或显式错误映射",
                        },
                        {
                            "id": "ban-internal-url",
                            "paths": ["src/**/*.rs"],
                            "regex": "http://internal",
                            "exclude_tests": True,
                            "exclude_comments_and_strings": False,
                            "hint": "生产代码禁止硬编码内网地址，请改为配置注入",
                        },
                    ],
                },
            )
            (root / "src").mkdir()
            (root / "src/App.tsx").write_text(
                """
// useEffect(() => {}, [])
const msg = "do not call useEffect()";
export function App() {
  return <div><span>don't</span>{useEffect(() => {}, [])}<span>b</span></div>;
}
""".lstrip(),
                encoding="utf-8",
            )
            (root / "src/App.test.tsx").write_text(
                "useEffect(() => {}, []);\n", encoding="utf-8"
            )
            (root / "src/lib.rs").write_text(
                """
pub fn bad(v: Option<i32>) -> i32 {
    let _quote = '"';
    let _esc_quote = '\\"';
    let _hex_quote = '\\x22';
    let _raw = r#"ignore "quote" and trailing\\ and x.unwrap()"#;
    let _s = "x.unwrap()";
    v.unwrap()
}

#[cfg(test)] mod inline_tests { fn ok_inline() { Some(1).unwrap(); } }
pub fn after_inline_test(v: Option<i32>) -> i32 {
    v.unwrap()
}

#[cfg(test)]
mod tests {
    const UNBALANCED: &str = "}}}}}";
    const TEST_URL: &str = "http://internal/mock";

    #[test]
    fn ok_in_test() {
        assert_eq!(Some(1).unwrap(), 1);
    }
}

pub const PROD_URL: &str = "http://internal/prod";
""".lstrip(),
                encoding="utf-8",
            )

            proc = _run_cli("--root", str(root), "--json")
            self.assertEqual(proc.returncode, 1)
            report = json.loads(proc.stdout)
            self.assertEqual(report["issue_count"], 4)
            found = [(i["rule"], i["path"], i["line"]) for i in report["issues"]]
            self.assertEqual(
                found,
                [
                    ("ban-use-effect", "src/App.tsx", 4),
                    ("ban-rust-unwrap", "src/lib.rs", 7),
                    ("ban-rust-unwrap", "src/lib.rs", 12),
                    ("ban-internal-url", "src/lib.rs", 26),
                ],
            )

    def test_root_guards_enforce_line_and_branch_caps(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _write_json(
                root / ".arch-rules.json",
                {
                    "version": 1,
                    "root_guards": [
                        {
                            "id": "route-root-cap",
                            "paths": ["src/routes/index.ts"],
                            "max_lines": 5,
                            "max_branches": 2,
                            "hint": "禁止在共享路由总表堆分支，请放到 src/features/<name>/entrypoint.ts",
                        }
                    ],
                },
            )
            (root / "src/routes").mkdir(parents=True)
            (root / "src/routes/index.ts").write_text(
                """
// if comment ignored
export function route(k: string) {
  if (k === 'a') return 1;
  if (k === 'b') return 2;
  if (k === 'c') return 3;
  return 0;
}
""".lstrip(),
                encoding="utf-8",
            )

            proc = _run_cli("--root", str(root), "--json")
            self.assertEqual(proc.returncode, 1)
            report = json.loads(proc.stdout)
            self.assertEqual(report["issue_count"], 2)
            msgs = " | ".join(i["message"] for i in report["issues"])
            self.assertIn("超出行数上限", msgs)
            self.assertIn("分支数超出上限", msgs)

    def test_narrow_exceptions_and_expiration_and_stale_detection(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "src").mkdir()
            (root / "src/legacy.ts").write_text(
                "useEffect(() => {});\n", encoding="utf-8"
            )
            _write_json(
                root / ".arch-rules.json",
                {
                    "version": 1,
                    "pattern_rules": [
                        {
                            "id": "ban-use-effect",
                            "paths": ["src/**/*.ts"],
                            "regex": "\\buseEffect\\s*\\(",
                            "hint": "请使用声明式订阅原语",
                        }
                    ],
                    "exceptions": [
                        {
                            "rule": "ban-use-effect",
                            "path": "src/legacy.ts",
                            "reason": "ADR-01 第三方 SDK 生命周期桥接",
                            "expires": "2027-02-01",
                        },
                        {
                            "rule": "ban-use-effect",
                            "path": "src/deleted.ts",
                            "reason": "已删除文件的残留豁免",
                        },
                    ],
                },
            )

            # 到期日前：legacy.ts 放行，但 deleted.ts 触发僵死豁免告警
            proc_before = _run_cli(
                "--root", str(root), "--today", "2027-01-15", "--json"
            )
            self.assertEqual(proc_before.returncode, 1)
            rep_before = json.loads(proc_before.stdout)
            self.assertEqual(
                [i["rule"] for i in rep_before["issues"]], ["arch-exception-stale"]
            )

            # 到期日后：豁免失效且 legacy.ts 自身违规与过期告警双双触发
            proc_after = _run_cli(
                "--root", str(root), "--today", "2027-03-01", "--json"
            )
            self.assertEqual(proc_after.returncode, 1)
            rep_after = json.loads(proc_after.stdout)
            rules_after = sorted(i["rule"] for i in rep_after["issues"])
            self.assertEqual(
                rules_after,
                ["arch-exception-expired", "arch-exception-stale", "ban-use-effect"],
            )

    def test_config_validation_rejects_missing_hint_and_wide_exception(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            # 缺 hint 必拒
            _write_json(
                root / ".arch-rules.json",
                {
                    "version": 1,
                    "pattern_rules": [
                        {"id": "no-hint", "paths": ["src/**"], "regex": "eval\\("}
                    ],
                },
            )
            self.assertEqual(_run_cli("--root", str(root)).returncode, 2)

            # 全仓宽豁免 ** 必拒
            _write_json(
                root / ".arch-rules.json",
                {
                    "version": 1,
                    "pattern_rules": [
                        {
                            "id": "no-eval",
                            "paths": ["src/**"],
                            "regex": "eval\\(",
                            "hint": "禁止 eval",
                        }
                    ],
                    "exceptions": [
                        {"rule": "no-eval", "path": "**", "reason": "偷懒全仓豁免"}
                    ],
                },
            )
            self.assertEqual(_run_cli("--root", str(root)).returncode, 2)

    def test_paths_and_git_changed_only_scope_filters(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            subprocess.run(["git", "init"], cwd=root, check=True, capture_output=True)
            subprocess.run(
                ["git", "config", "user.email", "test@example.com"],
                cwd=root,
                check=True,
            )
            subprocess.run(["git", "config", "user.name", "Test"], cwd=root, check=True)
            _write_json(
                root / ".arch-rules.json",
                {
                    "version": 1,
                    "pattern_rules": [
                        {
                            "id": "ban-eval",
                            "paths": ["src/**/*.js"],
                            "regex": "\\beval\\s*\\(",
                            "hint": "禁止使用 eval()",
                        }
                    ],
                },
            )
            (root / "src").mkdir()
            (root / "src/old.js").write_text("eval('legacy');\n", encoding="utf-8")
            subprocess.run(["git", "add", "."], cwd=root, check=True)
            subprocess.run(
                ["git", "commit", "-m", "init"],
                cwd=root,
                check=True,
                capture_output=True,
            )
            (root / "src/clean.js").write_text(
                "export const x = 1;\n", encoding="utf-8"
            )

            # --changed-only 只扫新变更文件 clean.js -> 通过
            proc_changed = _run_cli("--root", str(root), "--changed-only", "--json")
            self.assertEqual(proc_changed.returncode, 0)

            # 含空格文件名在 --changed-only 下不得被 Git 引号转义静默漏检
            (root / "src/my bad file.js").write_text(
                "eval('space');\n", encoding="utf-8"
            )
            proc_space = _run_cli("--root", str(root), "--changed-only", "--json")
            self.assertEqual(proc_space.returncode, 1)
            self.assertEqual(
                [i["path"] for i in json.loads(proc_space.stdout)["issues"]],
                ["src/my bad file.js"],
            )

            # 点开头隐藏目录（如 .config/）不被误剥前导点、不误杀同名普通目录 config/，且 --paths 剪枝 node_modules
            _write_json(
                root / ".arch-rules.json",
                {
                    "version": 1,
                    "pattern_rules": [
                        {
                            "id": "ban-dot-eval",
                            "paths": ["**/.config/**/*.js", "src/**/*.js"],
                            "regex": "\\beval\\s*\\(",
                            "hint": "禁止使用 eval()",
                        }
                    ],
                },
            )
            (root / ".config").mkdir()
            (root / ".config/boot.js").write_text("eval('dot');\n", encoding="utf-8")
            (root / "config").mkdir()
            (root / "config/ok.js").write_text("eval('plain_dir');\n", encoding="utf-8")
            (root / "src/node_modules").mkdir()
            (root / "src/node_modules/ignored.js").write_text(
                "eval('vendor');\n", encoding="utf-8"
            )
            proc_dot = _run_cli(
                "--root", str(root), "--paths", ".config", "config", "src", "--json"
            )
            self.assertEqual(proc_dot.returncode, 1)
            dot_paths = sorted(i["path"] for i in json.loads(proc_dot.stdout)["issues"])
            self.assertEqual(
                dot_paths, [".config/boot.js", "src/my bad file.js", "src/old.js"]
            )

            # --paths 定向扫描 old.js -> 命中
            proc_paths = _run_cli(
                "--root", str(root), "--paths", "src/old.js", "--json"
            )
            self.assertEqual(proc_paths.returncode, 1)
            self.assertEqual(json.loads(proc_paths.stdout)["issue_count"], 1)

            # 路径越界必拒
            self.assertEqual(
                _run_cli("--root", str(root), "--config", "../outside.json").returncode,
                2,
            )
            self.assertEqual(
                _run_cli("--root", str(root), "--paths", "../outside.py").returncode,
                2,
            )

    def test_repo_own_arch_rules_pass_and_catch_counterexamples(self) -> None:
        repo_root = Path(__file__).resolve().parent.parent
        # 本仓库基线全量零告警通过
        proc_real = _run_cli("--root", str(repo_root), "--require-config", "--json")
        self.assertEqual(proc_real.returncode, 0, proc_real.stdout + proc_real.stderr)

        # 用本仓库真实 .arch-rules.json 验证 3 条规则均可拦截合成反例
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / ".arch-rules.json").write_text(
                (repo_root / ".arch-rules.json").read_text(encoding="utf-8"),
                encoding="utf-8",
            )
            (root / "scripts/arch_lint_lib").mkdir(parents=True)
            (root / "scripts/arch_lint_lib/bad.py").write_text(
                "from .. import arch_lint\n"
                "from ..code_lint_lib import parsers\n"
                "eval('1+1')\n",
                encoding="utf-8",
            )
            proc_bad = _run_cli("--root", str(root), "--require-config", "--json")
            self.assertEqual(proc_bad.returncode, 1)
            rules = sorted(i["rule"] for i in json.loads(proc_bad.stdout)["issues"])
            self.assertEqual(
                rules,
                [
                    "script-libs-no-cross-sibling",
                    "script-libs-no-reverse-cli-import",
                    "scripts-ban-dynamic-exec",
                ],
            )


if __name__ == "__main__":
    unittest.main()
