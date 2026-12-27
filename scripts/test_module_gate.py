"""module_gate.py 单元测试（仅依赖 Python 3 标准库）。"""

from __future__ import annotations

import contextlib
import io
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import module_gate


def _write(root: Path, rel: str, content: str) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def _run_gate(*args: str) -> tuple[int, str]:
    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
        code = module_gate.main(list(args))
    return code, out.getvalue()


class ModuleGateTests(unittest.TestCase):
    def test_zero_config_openapi_auto_prefixes_and_transitive_wiring(self) -> None:
        """零配置全链路：OpenAPI 自动推导前缀 + Cargo.toml/源码引用传递闭包识别挂载与孤立 crate。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write(
                root, "docs/requirements/安全账号.md", "# 安全账号\n- R18 登录认证\n"
            )
            _write(
                root,
                "docs/design/server/接口矩阵.md",
                (
                    "# 接口矩阵\n"
                    "承接 [安全账号](../../requirements/安全账号.md)。\n"
                    "- `POST /app/v1/account/login`\n"
                    "- `GET /admin/v1/accounts`\n"
                    "- 范围：`/admin/v1/*`、`/app/v1/*`\n"
                ),
            )
            _write(
                root,
                "docs/design/server/数据模型.md",
                "CREATE TABLE accounts (id UUID PRIMARY KEY);\n",
            )
            _write(
                root,
                "contracts/openapi.json",
                json.dumps(
                    {
                        "openapi": "3.1.0",
                        "paths": {
                            "/app/v1/account/login": {"post": {}},
                            "/admin/v1/accounts": {"get": {}},
                            "/healthz": {"get": {}},
                        },
                    }
                ),
            )
            # 组合根引用 demo_account，demo_account 间接引用 demo_utils；日志字符串与局部变量不得误判挂载
            _write(
                root,
                "src/server/app/src/bootstrap.rs",
                (
                    "use demo_account::AccountService;\n"
                    "// use demo_orphan::Orphan;\n"
                    'pub fn log_only() { let demo_orphan = "demo_orphan disabled"; let _ = demo_orphan; }\n'
                ),
            )
            _write(
                root,
                "src/server/crates/account/Cargo.toml",
                '[package]\nname = "demo-account"\n[dependencies]\ndemo-utils = { path = "../utils" }\n',
            )
            _write(
                root,
                "src/server/crates/account/src/lib.rs",
                "pub async fn login() { demo_utils::hash(); }\n",
            )
            _write(
                root,
                "src/server/crates/account/src/migrations.rs",
                'const SQL: &str = "CREATE TABLE accounts (id UUID PRIMARY KEY);";\n',
            )
            _write(
                root, "src/server/crates/account/tests/it.rs", "#[test] fn ok() {}\n"
            )
            _write(
                root,
                "src/server/crates/utils/Cargo.toml",
                '[package]\nname = "demo-utils"\n',
            )
            _write(root, "src/server/crates/utils/src/lib.rs", "pub fn hash() {}\n")

            code, out = _run_gate(
                "--repo", str(root), "--tier", "full_module", "--json"
            )
            self.assertEqual(code, 0, out)
            payload = json.loads(out)
            self.assertEqual(payload["status"], "PASS")
            self.assertEqual(payload["routes"]["prefixes"], ["/admin/v1", "/app/v1"])
            self.assertTrue(payload["bootstrap"]["enabled"])
            self.assertEqual(payload["bootstrap"]["wired_count"], 2)
            self.assertEqual(payload["bootstrap"]["unwired"], [])

            # 新增一个组合根不可达的孤立 crate（注释里的 use demo_orphan 不算数）
            _write(
                root,
                "src/server/crates/orphan/Cargo.toml",
                '[package]\nname = "demo-orphan"\n',
            )
            _write(root, "src/server/crates/orphan/src/lib.rs", "pub async fn x() {}\n")
            fail_code, fail_out = _run_gate(
                "--repo", str(root), "--tier", "full_module"
            )
            self.assertEqual(fail_code, 1, fail_out)
            self.assertIn("UNWIRED_MODULES", fail_out)
            self.assertIn("orphan", fail_out)

            # 按单 crate + 设计子目录局部过滤通过
            mod_code, mod_out = _run_gate(
                "--repo",
                str(root),
                "--docs",
                str(root / "docs/design/server"),
                "--module",
                "demo-account",
                "--tier",
                "full_module",
            )
            self.assertEqual(mod_code, 0, mod_out)

    def test_doc_route_extensions_braces_emphasis_and_wildcard_matching(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write(
                root,
                "docs/design/routes.md",
                (
                    "- `GET /api/v1/admin/audit-logs/export.csv`\n"
                    "- `GET /api/v1/ent/finance/exports/summary.xlsx`\n"
                    "- `GET /api/v1/ent/finance/exports/statement/{statement_id}.xlsx`\n"
                    "- 运维：`/api/v1/admin/{models,compute}/*`、`/api/v1/ent/{mod}/*`\n"
                    "- 逗号分隔：/api/v1/ent/finance/accounts, /api/v1/ent/finance/rules.\n"
                    "- 冒号与强调：/api/v1/ent/finance/colon: 说明、**POST /api/v1/ent/finance/bold**、*GET /api/v1/ent/finance/italic*\n"
                ),
            )
            concrete, wildcards = module_gate.extract_doc_routes(
                root / "docs/design", ("/api/v1",)
            )
            self.assertEqual(
                concrete,
                {
                    "/api/v1/admin/audit-logs/export.csv",
                    "/api/v1/ent/finance/exports/summary.xlsx",
                    "/api/v1/ent/finance/exports/statement/{}.xlsx",
                    "/api/v1/ent/finance/accounts",
                    "/api/v1/ent/finance/rules",
                    "/api/v1/ent/finance/colon",
                    "/api/v1/ent/finance/bold",
                    "/api/v1/ent/finance/italic",
                },
            )
            self.assertEqual(
                wildcards,
                {
                    "/api/v1/admin/models/*",
                    "/api/v1/admin/compute/*",
                    "/api/v1/ent/{}/*",
                },
            )
            code_routes = {
                "/api/v1/admin/audit-logs/export.csv",
                "/api/v1/ent/finance/exports/summary.xlsx",
                "/api/v1/ent/finance/exports/statement/{}",
                "/api/v1/ent/finance/accounts",
                "/api/v1/ent/finance/rules",
                "/api/v1/ent/finance/colon",
                "/api/v1/ent/finance/bold",
                "/api/v1/ent/finance/italic",
                "/api/v1/admin/models/gc-plan",
                "/api/v1/admin/compute/nodes",
            }
            for doc_r in concrete | wildcards:
                self.assertTrue(
                    module_gate._route_is_covered(doc_r, code_routes),
                    f"预期覆盖失败: {doc_r}",
                )
            self.assertFalse(
                module_gate._route_is_covered(
                    "/api/v1/ent/finance/exports/summary.xlsx",
                    {"/api/v1/ent/finance/exports/{}"},
                )
            )
            self.assertFalse(
                module_gate._route_is_covered("/api/v1/ai/{}/*", code_routes)
            )

    def test_axum_nest_multi_level_and_comment_or_char_literal_isolation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write(
                root,
                "src/server/crates/mod_a/src/module.rs",
                'pub const PREFIXES: &[&str] = &["/api/v1/fake-literal"];\n',
            )
            _write(
                root,
                "src/server/crates/mod_a/src/http.rs",
                """
                fn is_quote(c: char) -> bool { c == '"' }
                // 注释里的 .route("/api/v1/commented", get(h)) 不应计入
                /* 块注释 .route("/api/v1/blocked", get(h)) */
                pub const DOC_HINT: &str = r#"example: .route("/api/v1/in-raw-str", get(h))"#;
                pub const FAKE_FN: &str = "fn fake() { Router::new().route(\"/api/v1/in-str-fn\", get(h)) }";
                pub const C_RAW: &core::ffi::CStr = cr#"// not comment, .route("/api/v1/in-c-raw", get(h)) todo!()"#;
                pub fn router() -> Router {
                    Router::new()
                        .route("/api/v1/items", get(list_items))
                        .nest(
                            "/api/v1/exports",
                            Router::new()
                                .route("/summary.xlsx", get(export_summary))
                                .nest("/vouchers", voucher_routes()),
                        )
                }

                fn voucher_routes() -> Router {
                    Router::new()
                        .route("/", get(list_vouchers))
                        .route("/preview", post(preview_vouchers))
                }
                """,
            )
            routes, empty_handlers = module_gate.extract_axum_routes(root)
            self.assertEqual(
                routes,
                {
                    "/api/v1/items",
                    "/api/v1/exports/summary.xlsx",
                    "/api/v1/exports/vouchers",
                    "/api/v1/exports/vouchers/preview",
                },
            )
            self.assertEqual(empty_handlers, [])
            self.assertNotIn("/api/v1/fake-literal", routes)
            self.assertNotIn("/api/v1/commented", routes)
            self.assertNotIn("/api/v1/blocked", routes)
            self.assertNotIn("/api/v1/in-raw-str", routes)
            self.assertNotIn("/api/v1/in-str-fn", routes)
            self.assertNotIn("/api/v1/in-c-raw", routes)
            self.assertEqual(
                module_gate.scan_antipatterns(root)["counts"]["todo!()"], 0
            )

    def test_unimplemented_doc_prefix_commented_sql_and_antipatterns_blocked(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write(
                root,
                "docs/design/api.md",
                (
                    "- `GET /app/v1/ok`\n"
                    "- `GET /admin/v1/missing`\n"
                    "- 外部示例：https://example.com/api/v1/external\n"
                ),
            )
            _write(
                root,
                "contracts/openapi.json",
                json.dumps({"paths": {"/app/v1/ok": {}}}),
            )
            rep = module_gate.evaluate_gate(
                root, root / "docs/design", None, "full_module", None
            )
            self.assertEqual(rep.status, "MISSING_IMPL")
            self.assertEqual(rep.routes["prefixes"], ["/admin/v1", "/app/v1"])
            self.assertEqual(rep.routes["missing_concrete"], ["/admin/v1/missing"])

            # 注释掉的 .rs/.sql 建表不得计入
            _write(
                root,
                "src/server/migrations.rs",
                "// CREATE TABLE ghost_rs (id INT);\n/* CREATE TABLE ghost_blk (id INT); */\n",
            )
            _write(
                root,
                "src/server/v1.sql",
                "-- CREATE TABLE ghost_sql (id INT);\nCREATE TABLE real_tbl (id INT);\n",
            )
            self.assertEqual(module_gate.extract_code_tables(root), {"real_tbl"})

            # 注释与字符串字面量中的 todo!() 不误报，真实 todo!() 与 Scaffold 必须阻断
            _write(
                root,
                "src/server/http.rs",
                (
                    "// 禁止 todo!()\n"
                    'pub const HINT: &str = "do not leave todo!() in prod";\n'
                    "pub async fn ok() { let _ = 1; }\n"
                ),
            )
            self.assertEqual(
                module_gate.scan_antipatterns(root)["counts"]["todo!()"], 0
            )
            _write(
                root,
                "src/server/http.rs",
                "pub async fn bad() { todo!() }\n",
            )
            _write(root, "src/web/View.vue", "<template>Scaffold</template>\n")
            fail_code, fail_out = _run_gate(
                "--repo", str(root), "--tier", "full_module"
            )
            self.assertEqual(fail_code, 1, fail_out)
            self.assertIn("TODO_MACRO", fail_out)
            self.assertIn("SCAFFOLD_REMAINING", fail_out)
            skel_code, skel_out = _run_gate("--repo", str(root), "--tier", "skeleton")
            self.assertEqual(skel_code, 0, skel_out)
            self.assertIn("SKELETON ONLY", skel_out)

    def test_single_crate_repo_tests_detected_and_missing_tests_blocked(self) -> None:
        """单仓项目识别根 tests/，且全仓无任何测试时必须阻断而非假绿灯。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write(root, "docs/requirements/用户管理.md", "# 用户管理\n- USR-01 注册\n")
            _write(
                root,
                "docs/design/用户管理设计.md",
                "- `GET /api/v1/users`\nCREATE TABLE users (id UUID);\n",
            )
            _write(
                root,
                "src/http.rs",
                "pub async fn list() { let _ = 1; }\n"
                'fn r() { Router::new().route("/api/v1/users", get(list)); }\n',
            )
            _write(root, "src/migrations.sql", "CREATE TABLE users (id UUID);\n")

            no_test_code, no_test_out = _run_gate(
                "--repo", str(root), "--tier", "full_module"
            )
            self.assertEqual(no_test_code, 1, no_test_out)
            self.assertIn("REQ_GAP", no_test_out)
            self.assertIn("缺真测试", no_test_out)

            _write(root, "tests/api_test.rs", "#[test] fn ok() {}\n")
            ok_code, ok_out = _run_gate("--repo", str(root), "--tier", "full_module")
            self.assertEqual(ok_code, 0, ok_out)

    def test_invalid_paths_or_unknown_module_return_exit_code_2(self) -> None:
        code, _ = _run_gate(
            "--repo", "/nonexistent/rust-axum-missing-dir", "--tier", "full_module"
        )
        self.assertEqual(code, 2)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write(root, "docs/design/a.md", "# A\n")
            _write(root, "src/server/crates/m/Cargo.toml", '[package]\nname = "m"\n')
            # 只传 --module 不传 --docs 须返回 2 防口径错位
            no_docs, _ = _run_gate(
                "--repo", str(root), "--module", "m", "--tier", "full_module"
            )
            self.assertEqual(no_docs, 2)
            # 传了 --docs 但 --module 不存在须返回 2
            bad_mod, _ = _run_gate(
                "--repo",
                str(root),
                "--docs",
                str(root / "docs/design"),
                "--module",
                "nonexistent",
                "--tier",
                "full_module",
            )
            self.assertEqual(bad_mod, 2)

    def test_percent_encoded_req_links_and_parent_dir_isolation(self) -> None:
        """URL 编码中文需求链接与畸形 %00 链接安全解析；父目录含 db 不误扫普通 .rs 建表。"""
        with tempfile.TemporaryDirectory(prefix="db_parent_") as tmp:
            root = Path(tmp) / "repo"
            _write(root, "docs/requirements/安全账号.md", "# 安全账号\n- R01 登录\n")
            _write(
                root,
                "docs/design/server/auth.md",
                (
                    "承接 [安全账号](../../requirements/%E5%AE%89%E5%85%A8%E8%B4%A6%E5%8F%B7.md?v=1)。\n"
                    "[忽略空字节](bad%00.md)\n"
                    "CREATE TABLE real_accounts (id UUID);\n"
                ),
            )
            _write(
                root,
                "src/normal.rs",
                'pub const EXAMPLE: &str = "CREATE TABLE fake_from_normal (id INT);";\n',
            )
            _write(
                root, "src/migrations.sql", "CREATE TABLE real_accounts (id UUID);\n"
            )
            _write(
                root,
                "src/server/app/src/main.rs",
                "use m::run;\nfn main() { run(); }\n",
            )
            _write(root, "src/server/crates/m/Cargo.toml", '[package]\nname = "m"\n')
            _write(root, "src/server/crates/m/src/lib.rs", "pub fn run() {}\n")
            _write(root, "tests/it.rs", "#[test] fn ok() {}\n")

            self.assertEqual(module_gate.extract_code_tables(root), {"real_accounts"})
            code, out = _run_gate(
                "--repo", str(root), "--tier", "full_module", "--json"
            )
            self.assertEqual(code, 0, out)
            payload = json.loads(out)
            self.assertEqual(payload["requirements"]["req_gaps"], [])

            # 指定设计子目录跳过全仓组合根时如实标明原因，而非误报非多 crate 布局
            sub_code, sub_out = _run_gate(
                "--repo",
                str(root),
                "--docs",
                str(root / "docs/design/server"),
                "--tier",
                "full_module",
            )
            self.assertEqual(sub_code, 0, sub_out)
            self.assertIn("设计子目录模式跳过全仓组合根", sub_out)

            # Rust 字符串反斜杠续行不得吞换行符或导致后续 todo!() 行号错位
            _write(
                root,
                "src/server/crates/m/src/lib.rs",
                'pub const S: &str = "line1\\\n    line2";\npub fn run() { todo!() }\n',
            )
            anti = module_gate.scan_antipatterns(root)
            self.assertEqual(anti["counts"]["todo!()"], 1)
            self.assertEqual(anti["samples"]["todo!()"][0]["line"], 3)

    def test_split_openapi_contracts_per_audience_merged(self) -> None:
        """按端面拆分的 contracts/openapi-*.json 能自动聚合路由与前缀。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write(
                root,
                "docs/design/routes.md",
                "- `POST /app/v1/sessions`\n- `GET /console/v1/orgs`\n- `GET /admin/v1/audit`\n",
            )
            _write(
                root,
                "contracts/openapi-app.json",
                json.dumps({"openapi": "3.1.0", "paths": {"/app/v1/sessions": {}}}),
            )
            _write(
                root,
                "contracts/openapi-console.json",
                json.dumps({"openapi": "3.1.0", "paths": {"/console/v1/orgs": {}}}),
            )
            _write(
                root,
                "contracts/openapi-admin.json",
                json.dumps({"openapi": "3.1.0", "paths": {"/admin/v1/audit": {}}}),
            )
            rep = module_gate.evaluate_gate(
                root, root / "docs/design", None, "full_module", None
            )
            self.assertEqual(rep.status, "PASS", rep.blockers)
            self.assertEqual(
                rep.routes["prefixes"], ["/admin/v1", "/app/v1", "/console/v1"]
            )
            self.assertEqual(rep.routes["openapi_total"], 3)

    def test_unimplemented_audience_prefix_and_non_object_openapi_json(self) -> None:
        """未实现端面（含自定义端面名）路由必须被发现并阻断，非法非对象 OpenAPI JSON 不得崩溃。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write(
                root,
                "docs/design/routes.md",
                (
                    "- `POST /app/v1/sessions`\n"
                    "- `GET /console/v1/orgs`\n"
                    "| `POST` | `/partner-hub/v1/orders` | 创建订单 |\n"
                    "- POST `/merchant-hub/v1/payouts`\n"
                ),
            )
            _write(
                root,
                "contracts/openapi-app.json",
                json.dumps({"openapi": "3.1.0", "paths": {"/app/v1/sessions": {}}}),
            )
            _write(root, "contracts/openapi-broken.json", "[]")
            rep = module_gate.evaluate_gate(
                root, root / "docs/design", None, "full_module", None
            )
            self.assertEqual(rep.status, "MISSING_IMPL")
            self.assertEqual(
                rep.routes["prefixes"],
                ["/app/v1", "/console/v1", "/merchant-hub/v1", "/partner-hub/v1"],
            )
            self.assertEqual(
                rep.routes["missing_concrete"],
                [
                    "/console/v1/orgs",
                    "/merchant-hub/v1/payouts",
                    "/partner-hub/v1/orders",
                ],
            )

    def test_module_mode_and_file_location_import(self) -> None:
        """拆分 module_gate_lib 后，python -m 与按文件路径动态导入仍可正常运行。"""
        script_path = Path(__file__).resolve().parent / "module_gate.py"
        repo_root = script_path.parent.parent
        proc = subprocess.run(
            [sys.executable, "-m", "scripts.module_gate", "--help"],
            cwd=repo_root,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("Rust/Axum", proc.stdout)

        # 在干净子进程中以非脚本目录为 cwd 按文件路径加载，验证不依赖外部 sys.path 配置
        loader_code = (
            "import importlib.util, sys; "
            "spec = importlib.util.spec_from_file_location('mg_iso', sys.argv[1]); "
            "mod = importlib.util.module_from_spec(spec); "
            "sys.modules[spec.name] = mod; "
            "spec.loader.exec_module(mod); "
            "assert callable(mod.evaluate_gate)"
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
