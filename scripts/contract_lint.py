#!/usr/bin/env python3
"""跨项目通用契约与跨平台运行时边界静态红线校验脚本（仅依赖 Python 3 标准库）。

从多仓高频返修缺陷中下沉的 4 类零项目假设硬规则：
1. rust-patch-double-option：带 Deserialize 的 Rust 结构体中，Option<Option<T>> 必须显式配置
   #[serde(..., deserialize_with = ...)]（否则 JSON null 与字段缺省均反序列化为 None）
2. openapi-duplicate-schema：跨文件/跨模块 #[derive(..., ToSchema)] 使用相同最终 Schema 名
   且未通过 #[schema(as = ...)] 消歧，合并 OpenAPI 时会静默覆盖
3. shell-silent-infra-env：scripts/*.sh 本地门禁脚本用 2>/dev/null 条件吞错或 || true 忽略
   容器 env 加载失败，导致容器未启动时静默跳过数据面测试
4. shell-macos-hardcoded-docker：scripts/*.sh 跨平台本地脚本直接调用 docker / docker compose
   或绑定 /var/run/docker.sock，未提供平台分支或 macOS Apple container 适配

退出码：0 通过；1 检出问题；2 参数或路径非法。
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

if __package__:
    from .contract_lint_lib import lexers as _lexers
else:
    _SCRIPT_DIR = str(Path(__file__).resolve().parent)
    if _SCRIPT_DIR not in sys.path:
        sys.path.insert(0, _SCRIPT_DIR)
    from contract_lint_lib import lexers as _lexers

strip_shell_inline_comment = _lexers.strip_shell_inline_comment

IGNORE_DIRS = {
    ".git",
    ".tmp",
    ".hg",
    ".svn",
    "node_modules",
    "target",
    "dist",
    "build",
    "coverage",
    "__pycache__",
    ".venv",
    "venv",
    ".ruff_cache",
    ".mypy_cache",
    ".pytest_cache",
    "vendor",
    "third_party",
}
TEST_DIR_NAMES = {"tests", "test", "__tests__", "e2e", "spec"}

RUST_ATTR_START_RE = re.compile(r"^\s*#\[")
RUST_STRUCT_RE = re.compile(
    r"^\s*(?:pub(?:\([^)]*\))?\s+)?struct\s+([A-Za-z_][A-Za-z0-9_]*)\b"
)
RUST_ENUM_RE = re.compile(
    r"^\s*(?:pub(?:\([^)]*\))?\s+)?enum\s+([A-Za-z_][A-Za-z0-9_]*)\b"
)
RUST_FIELD_DOUBLE_OPT_RE = re.compile(
    r"^\s*(?:pub(?:\([^)]*\))?\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*:\s*Option\s*<\s*Option\s*<"
)
DERIVE_RE = re.compile(r"\bderive\s*\(([^()]*)\)", re.DOTALL)
SCHEMA_ATTR_RE = re.compile(r"\bschema\s*\(", re.DOTALL)
SCHEMA_AS_VAL_RE = re.compile(r"\bas\s*=\s*(?:\"([^\"]+)\"|([A-Za-z0-9_:]+))")
SERDE_DESER_RE = re.compile(
    r"#\[\s*(?:cfg_attr\s*\([^,]+,\s*)?serde\s*\(.*?\b(?:deserialize_with|skip|skip_deserializing)\b",
    re.DOTALL,
)
CFG_TEST_RE = re.compile(r"#\[\s*cfg\s*\(\s*test\s*\)\s*\]")

SHELL_SILENT_ENV_RE = re.compile(
    r"(?:if\s+[^;\n]*\b(?:apple-container|container|docker)[^;\n]*\benv\b[^;\n]*2>/dev/null"
    r"|\b(?:apple-container|container|docker)[^;\n]*\benv\b[^;\n]*(?:2>/dev/null\s*\|\|\s*true|\|\|\s*true\b))",
    re.IGNORECASE,
)
SHELL_PLATFORM_GUARD_RE = re.compile(
    r"\buname\b|\bOSTYPE\b|\bDarwin\b|\bcontainer\s+(?:run|list|ls|start|stop|exec|system|build|network|volume)\b|apple-container",
    re.IGNORECASE,
)
SHELL_HARDCODED_DOCKER_RE = re.compile(
    r"(?:^|[;&|]\s*|\$\(\s*)(?:sudo\s+)?docker(?:\s+compose|-compose|\s+(?:run|exec|ps|start|stop|up|down|build|inspect|logs|rm|network|volume))\b|/var/run/docker\.sock",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class Issue:
    rule: str
    path: str
    line: int
    message: str
    hint: str


@dataclass(frozen=True)
class SchemaDecl:
    schema_name: str
    type_name: str
    rel_path: str
    line: int


def _is_ignored_dir(name: str) -> bool:
    return name in IGNORE_DIRS or (name.startswith(".") and name not in (".", ".."))


def _is_test_rust_path(rel_path: Path) -> bool:
    parts = set(rel_path.parts[:-1])
    if parts & TEST_DIR_NAMES:
        return True
    stem = rel_path.stem.lower()
    return stem.endswith(("_test", "_tests")) or stem.startswith("test_")


def _derive_tokens(attr_block: str) -> set[str]:
    tokens: set[str] = set()
    masked = _lexers.mask_double_quoted(attr_block)
    for match in DERIVE_RE.finditer(masked):
        for raw in match.group(1).split(","):
            tok = raw.strip().split("::")[-1].strip()
            if tok:
                tokens.add(tok)
    return tokens


def _extract_schema_name(attr_block: str, type_name: str) -> str:
    masked = _lexers.mask_double_quoted(attr_block)
    for match in SCHEMA_ATTR_RE.finditer(masked):
        start = match.end()
        depth = 1
        idx = start
        while idx < len(masked) and depth > 0:
            if masked[idx] == "(":
                depth += 1
            elif masked[idx] == ")":
                depth -= 1
            idx += 1
        end = idx - 1 if depth == 0 else len(masked)
        masked_inner = masked[start:end]
        raw_inner = attr_block[start:end]
        as_match = SCHEMA_AS_VAL_RE.search(masked_inner)
        if as_match:
            val_span = (
                as_match.span(1) if as_match.group(1) is not None else as_match.span(2)
            )
            raw = raw_inner[val_span[0] : val_span[1]]
            return raw.replace("::", ".").strip()
    return type_name


def inspect_rust_file(
    file_path: Path, root: Path
) -> tuple[list[Issue], list[SchemaDecl]]:
    """分析单个 Rust 生产源文件：返回双层 Option 违规与 ToSchema 声明列表。"""
    rel = file_path.relative_to(root)
    if _is_test_rust_path(rel):
        return [], []
    rel_str = rel.as_posix()

    try:
        raw_lines = file_path.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError):
        return [], []

    lines, deltas = _lexers.scan_rust_lines(raw_lines)
    issues: list[Issue] = []
    schemas: list[SchemaDecl] = []

    pending_attrs: list[str] = []
    in_cfg_test = False
    cfg_test_depth = 0
    cfg_test_armed = False

    idx = 0
    n = len(lines)
    while idx < n:
        code = lines[idx]
        stripped = code.strip()

        if in_cfg_test:
            cfg_test_depth += deltas[idx]
            if cfg_test_depth <= 0:
                in_cfg_test = False
                cfg_test_depth = 0
            idx += 1
            continue

        if cfg_test_armed:
            if not stripped:
                idx += 1
                continue
            if RUST_ATTR_START_RE.match(stripped):
                _, next_idx = _lexers.collect_attribute_block(lines, idx)
                pending_attrs.clear()
                idx = next_idx
                continue
            if "{" in code:
                if deltas[idx] > 0:
                    in_cfg_test = True
                    cfg_test_depth = deltas[idx]
                cfg_test_armed = False
                pending_attrs.clear()
                idx += 1
                continue
            if stripped.endswith(";"):
                cfg_test_armed = False
                pending_attrs.clear()
                idx += 1
                continue
            idx += 1
            continue

        if not stripped:
            idx += 1
            continue

        if RUST_ATTR_START_RE.match(stripped):
            block, next_idx = _lexers.collect_attribute_block(lines, idx)
            if CFG_TEST_RE.search(block):
                cfg_test_armed = True
                pending_attrs.clear()
            else:
                pending_attrs.append(block)
            idx = next_idx
            continue

        struct_match = RUST_STRUCT_RE.match(stripped)
        enum_match = RUST_ENUM_RE.match(stripped)
        if struct_match or enum_match:
            type_name = (struct_match or enum_match).group(1)  # type: ignore[union-attr]
            attr_text = "\n".join(pending_attrs)
            derives = _derive_tokens(attr_text)
            pending_attrs.clear()

            if "ToSchema" in derives:
                schemas.append(
                    SchemaDecl(
                        schema_name=_extract_schema_name(attr_text, type_name),
                        type_name=type_name,
                        rel_path=rel_str,
                        line=idx + 1,
                    )
                )

            if struct_match and "Deserialize" in derives and not stripped.endswith(";"):
                idx = _inspect_deserialize_struct_fields(
                    lines, deltas, idx, type_name, rel_str, issues
                )
                continue

            idx += 1
            continue

        pending_attrs.clear()
        idx += 1

    return issues, schemas


def _inspect_deserialize_struct_fields(
    lines: list[str],
    deltas: list[int],
    struct_idx: int,
    struct_name: str,
    rel_str: str,
    issues: list[Issue],
) -> int:
    """扫描带 Deserialize 的 Rust 结构体字段（兼容单行内联与多行折行），检查 Option<Option<T>>。"""
    n = len(lines)
    idx = struct_idx
    depth = 0
    entered = False
    field_attrs: list[str] = []
    field_buf: list[str] = []
    field_start_line = 0

    def record_missing_deser(field_name: str, line_no: int) -> None:
        issues.append(
            Issue(
                rule="rust-patch-double-option",
                path=rel_str,
                line=line_no,
                message=(
                    f"结构体 {struct_name}.{field_name} 使用 Option<Option<...>> "
                    "但缺少 #[serde(..., deserialize_with = ...)]"
                ),
                hint='请补充 #[serde(default, deserialize_with = "deserialize_double_option")] 以区分字段缺省与显式 JSON null',
            )
        )

    def flush_field() -> None:
        nonlocal field_start_line
        if not field_buf:
            return
        collapsed = " ".join(part.strip() for part in field_buf if part.strip())
        match = RUST_FIELD_DOUBLE_OPT_RE.match(collapsed)
        if match and not SERDE_DESER_RE.search("\n".join(field_attrs)):
            record_missing_deser(match.group(1), field_start_line)
        field_buf.clear()
        field_attrs.clear()
        field_start_line = 0

    def inspect_inline_body(body_text: str, line_no: int) -> None:
        for raw_seg in _lexers.split_top_level_commas(body_text):
            seg = raw_seg.strip()
            if not seg:
                continue
            local_attrs: list[str] = []
            while True:
                attr, seg = _lexers.pop_leading_attr(seg)
                if attr is None:
                    break
                local_attrs.append(attr)
            match = RUST_FIELD_DOUBLE_OPT_RE.match(seg)
            if match and not SERDE_DESER_RE.search("\n".join(local_attrs)):
                record_missing_deser(match.group(1), line_no)

    while idx < n:
        code = lines[idx]
        stripped = code.strip()

        if not entered:
            open_pos = code.find("{")
            if open_pos != -1:
                entered = True
                tail = code[open_pos + 1 :]
                delta = deltas[idx]
                if delta <= 0:
                    close_pos = tail.rfind("}")
                    inline_body = tail[:close_pos] if close_pos != -1 else tail
                    inspect_inline_body(inline_body, idx + 1)
                    return idx + 1
                depth = delta
                tail_stripped = tail.strip()
                if tail_stripped:
                    inspect_inline_body(tail_stripped, idx + 1)
                idx += 1
                continue
            if stripped.endswith(";"):
                return idx + 1
            idx += 1
            continue

        if depth == 1 and not field_buf and RUST_ATTR_START_RE.match(stripped):
            block, next_idx = _lexers.collect_attribute_block(lines, idx)
            field_attrs.append(block)
            idx = next_idx
            continue

        if depth == 1 and stripped:
            if stripped.startswith("}"):
                flush_field()
            else:
                if not field_buf:
                    field_start_line = idx + 1
                part = stripped.rstrip("}").strip()
                if part:
                    field_buf.append(part)
                if part.endswith(",") or stripped.endswith("}"):
                    flush_field()

        depth += deltas[idx]
        idx += 1
        if depth <= 0:
            flush_field()
            return idx

    flush_field()
    return idx


def inspect_shell_script(file_path: Path, root: Path) -> list[Issue]:
    """检查 scripts/ 下的跨平台本地脚本是否吞错跳过容器环境或硬编码 docker（跳过 heredoc 与注释）。"""
    rel = file_path.relative_to(root)
    rel_str = rel.as_posix()
    if not rel.parts or rel.parts[0] != "scripts":
        return []
    if file_path.suffix != ".sh":
        return []

    try:
        text = file_path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return []

    issues: list[Issue] = []
    lines = text.splitlines()
    executable_lines: list[tuple[int, str]] = []

    heredoc_delim: str | None = None
    heredoc_strip_tabs = False

    for line_no, raw_line in enumerate(lines, start=1):
        if heredoc_delim is not None:
            candidate = raw_line.lstrip("\t") if heredoc_strip_tabs else raw_line
            if candidate.rstrip("\r\n") == heredoc_delim:
                heredoc_delim = None
                heredoc_strip_tabs = False
            continue

        stripped = strip_shell_inline_comment(raw_line).strip()
        if not stripped:
            continue

        hd = _lexers.detect_heredoc_start(stripped)
        if hd is not None:
            heredoc_delim, heredoc_strip_tabs = hd

        executable_lines.append((line_no, stripped))

    has_platform_guard = bool(
        SHELL_PLATFORM_GUARD_RE.search("\n".join(line for _, line in executable_lines))
    )

    for line_no, stripped in executable_lines:
        if SHELL_SILENT_ENV_RE.search(stripped):
            issues.append(
                Issue(
                    rule="shell-silent-infra-env",
                    path=rel_str,
                    line=line_no,
                    message="门禁脚本吞错忽略容器环境加载失败，容器未就绪时会静默退化或假绿",
                    hint="请改为显式校验容器状态并在 env 加载失败时非零退出，附容器启动命令指引",
                )
            )

        if not has_platform_guard and SHELL_HARDCODED_DOCKER_RE.search(stripped):
            issues.append(
                Issue(
                    rule="shell-macos-hardcoded-docker",
                    path=rel_str,
                    line=line_no,
                    message="scripts/ 本地脚本直接硬编码 docker / docker.sock 且未提供平台判断或 macOS container 适配",
                    hint="请按 AGENTS.md 容器规范根据 uname 分流 Linux docker 与 macOS Apple container CLI",
                )
            )

    return issues


def check_duplicate_schemas(
    schemas: list[SchemaDecl], target_filter: set[str] | None
) -> list[Issue]:
    grouped: dict[str, list[SchemaDecl]] = {}
    for decl in schemas:
        grouped.setdefault(decl.schema_name, []).append(decl)

    issues: list[Issue] = []
    for schema_name, decls in sorted(grouped.items()):
        if len(decls) <= 1:
            continue
        if target_filter is not None and not any(
            d.rel_path in target_filter for d in decls
        ):
            continue
        peers = ", ".join(f"{d.rel_path}:{d.line}" for d in decls)
        for decl in decls:
            if target_filter is not None and decl.rel_path not in target_filter:
                continue
            issues.append(
                Issue(
                    rule="openapi-duplicate-schema",
                    path=decl.rel_path,
                    line=decl.line,
                    message=(
                        f"ToSchema 名称 '{schema_name}' 在多处重复定义，合并 OpenAPI 时会静默覆盖：{peers}"
                    ),
                    hint="请按模块域添加 #[schema(as = <模块前缀>::<类型名>)] 消歧，或收口为唯一共享 DTO",
                )
            )
    return issues


def discover_files(
    root: Path, paths: list[Path] | None
) -> tuple[list[Path], list[Path]]:
    """收集仓库内全部生产 Rust 文件（用于全仓 OpenAPI 重名检测）与 Shell 脚本。"""
    rust_files: list[Path] = []
    shell_files: list[Path] = []

    def walk_dir(base: Path) -> None:
        for entry in sorted(base.iterdir()):
            if entry.is_symlink():
                continue
            if entry.is_dir():
                if _is_ignored_dir(entry.name):
                    continue
                walk_dir(entry)
            elif entry.is_file():
                if entry.suffix == ".rs":
                    rust_files.append(entry)
                elif entry.suffix == ".sh":
                    shell_files.append(entry)

    walk_dir(root)
    if paths is not None:
        shell_files = [
            p for p in shell_files if any(p == t or t in p.parents for t in paths)
        ]

    return rust_files, shell_files


def _git_changed_paths(root: Path, diff_base: str | None) -> list[Path]:
    top_proc = subprocess.run(
        ["git", "-C", str(root), "rev-parse", "--show-toplevel"],
        capture_output=True,
        text=True,
        check=False,
    )
    if top_proc.returncode != 0 or not top_proc.stdout.strip():
        raise RuntimeError(top_proc.stderr.strip() or "无法定位 Git 仓库根目录")
    git_top = Path(top_proc.stdout.strip()).resolve()

    if diff_base:
        cmd = [
            "git",
            "-C",
            str(git_top),
            "-c",
            "core.quotepath=false",
            "diff",
            "--name-only",
            "--diff-filter=ACMR",
            diff_base,
        ]
    else:
        cmd = [
            "git",
            "-C",
            str(git_top),
            "-c",
            "core.quotepath=false",
            "status",
            "--porcelain",
            "-uall",
        ]
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        raise RuntimeError(proc.stderr.strip() or "git 命令执行失败")

    out: list[Path] = []
    for raw in proc.stdout.splitlines():
        if not raw.strip():
            continue
        rel = raw.strip() if diff_base else raw[3:].strip().split(" -> ")[-1]
        candidate = (git_top / rel).resolve()
        if candidate.is_file() and candidate.is_relative_to(root):
            out.append(candidate)
    return sorted(set(out))


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="跨项目通用契约与跨平台运行时边界静态红线校验脚本"
    )
    parser.add_argument("--root", default=".", help="目标仓库根目录（默认当前目录）")
    parser.add_argument(
        "--paths",
        nargs="+",
        help="仅检查指定相对文件或目录（仍做全仓 OpenAPI 重名交叉比对）",
    )
    parser.add_argument(
        "--changed-only", action="store_true", help="仅检查工作区变更文件"
    )
    parser.add_argument("--diff-base", help="仅检查相对指定 git 基准发生变更的文件")
    parser.add_argument("--json", action="store_true", help="输出 JSON 格式报告")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(sys.argv[1:] if argv is None else argv)
    root = Path(args.root).resolve()
    if not root.is_dir():
        print(f"错误：根目录不存在: {root}", file=sys.stderr)
        return 2

    scope_modes = sum(bool(x) for x in (args.paths, args.changed_only, args.diff_base))
    if scope_modes > 1:
        print(
            "错误：--paths、--changed-only、--diff-base 三者互斥，只能任选其一",
            file=sys.stderr,
        )
        return 2

    target_paths: list[Path] | None = None
    if args.paths:
        target_paths = []
        for raw in args.paths:
            candidate = (root / raw).resolve()
            if not candidate.is_relative_to(root) or not candidate.exists():
                print(f"错误：路径不存在或越出仓库根目录: {raw}", file=sys.stderr)
                return 2
            target_paths.append(candidate)
    elif args.changed_only or args.diff_base:
        try:
            target_paths = _git_changed_paths(root, args.diff_base)
        except RuntimeError as exc:
            print(f"错误：{exc}", file=sys.stderr)
            return 2

    rust_files, shell_files = discover_files(root, target_paths)
    target_rel_filter: set[str] | None = None
    if target_paths is not None:
        target_rel_filter = set()
        for p in rust_files:
            if any(p == t or t in p.parents for t in target_paths):
                target_rel_filter.add(p.relative_to(root).as_posix())

    issues: list[Issue] = []
    all_schemas: list[SchemaDecl] = []

    for rs_path in rust_files:
        file_issues, schemas = inspect_rust_file(rs_path, root)
        rel_str = rs_path.relative_to(root).as_posix()
        if target_rel_filter is None or rel_str in target_rel_filter:
            issues.extend(file_issues)
        all_schemas.extend(schemas)

    issues.extend(check_duplicate_schemas(all_schemas, target_rel_filter))

    for sh_path in shell_files:
        issues.extend(inspect_shell_script(sh_path, root))

    issues.sort(key=lambda item: (item.path, item.line, item.rule, item.message))
    scanned_rust = (
        len(target_rel_filter) if target_rel_filter is not None else len(rust_files)
    )
    report: dict[str, Any] = {
        "root": str(root),
        "scanned_rust_files": scanned_rust,
        "scanned_shell_scripts": len(shell_files),
        "schema_declarations": len(all_schemas),
        "issue_count": len(issues),
        "issues": [asdict(item) for item in issues],
    }

    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print(
            f"契约与运行时红线扫描完成：Rust {scanned_rust} 篇、Shell {len(shell_files)} 篇，"
            f"检出 {len(issues)} 项问题。"
        )
        for item in issues:
            print(
                f"- [{item.rule}] {item.path}:{item.line} {item.message}\n"
                f"  修复建议: {item.hint}"
            )

    return 1 if issues else 0


if __name__ == "__main__":
    raise SystemExit(main())
