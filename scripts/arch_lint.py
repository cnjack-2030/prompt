#!/usr/bin/env python3
"""声明式跨语言架构边界与高危模式机械门禁脚本（仅依赖 Python 3 标准库）。

以目标仓库的 .arch-rules.json（或 --config 指定文件）为唯一事实源，零依赖强制 4 类架构边界：
1. import_rules：跨层依赖禁令与兄弟目录隔离（forbid / forbid_cross_sibling，支持 TS/JS/Vue/Svelte/Python/Rust/Go）
2. pattern_rules：按目录禁用的高危 API 或脚枪模式（默认剥离注释、字符串与测试代码）
3. root_guards：共享入口或注册表根文件行数与分支数上限守卫（倒逼新功能独占目录或约定发现）
4. exceptions：窄范围显式豁免校验（禁止全仓宽豁免、拦截过期豁免与僵死豁免）

所有规则强制配置非空 hint，确保报错直接指向唯一合法所有者或替代路径。
退出码：0 通过；1 检出问题；2 参数错误或配置非法。
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from dataclasses import asdict, dataclass
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

if __package__:
    from .arch_lint_lib import scanners as _scanners
else:
    _SCRIPT_DIR = str(Path(__file__).resolve().parent)
    if _SCRIPT_DIR not in sys.path:
        sys.path.insert(0, _SCRIPT_DIR)
    from arch_lint_lib import scanners as _scanners

DEFAULT_CONFIG_NAME = ".arch-rules.json"
DEFAULT_IGNORE_DIRS = {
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
    ".vite",
    ".nuxt",
    ".output",
    ".next",
    "vendor",
    "third_party",
}
SCAN_EXTS = (
    _scanners.C_LIKE_EXTS
    | _scanners.SFC_EXTS
    | _scanners.RUST_EXTS
    | _scanners.PYTHON_EXTS
    | _scanners.HASH_COMMENT_EXTS
)
WIDE_EXCEPTION_PATTERNS = {"*", "**", "**/*", "./*", "./**", "./**/*"}
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


@dataclass(frozen=True)
class Issue:
    rule: str
    path: str
    line: int
    message: str
    hint: str


@dataclass(frozen=True)
class ImportRule:
    id: str
    from_globs: list[tuple[re.Pattern[str], ...]]
    forbid_globs: list[tuple[re.Pattern[str], ...]]
    forbid_cross_sibling: str | None
    exclude_tests: bool
    hint: str


@dataclass(frozen=True)
class PatternRule:
    id: str
    path_globs: list[tuple[re.Pattern[str], ...]]
    regex: re.Pattern[str]
    exclude_tests: bool
    exclude_comments_and_strings: bool
    hint: str


@dataclass(frozen=True)
class RootGuard:
    id: str
    path_globs: list[tuple[re.Pattern[str], ...]]
    max_lines: int | None
    max_branches: int | None
    branch_regex: re.Pattern[str] | None
    hint: str


@dataclass(frozen=True)
class ExceptionEntry:
    rule: str
    path: str
    compiled_path: tuple[re.Pattern[str], ...]
    reason: str
    expires: date | None


@dataclass(frozen=True)
class ArchConfig:
    ignore_dirs: set[str]
    import_rules: list[ImportRule]
    pattern_rules: list[PatternRule]
    root_guards: list[RootGuard]
    exceptions: list[ExceptionEntry]


class ConfigError(ValueError):
    """配置文件格式或语义非法。"""


def _require_nonempty_str(obj: dict[str, Any], key: str, ctx: str) -> str:
    val = obj.get(key)
    if not isinstance(val, str) or not val.strip():
        raise ConfigError(f"{ctx} 缺少非空字符串字段 '{key}'")
    return val.strip()


def _require_str_list(
    obj: dict[str, Any], key: str, ctx: str, *, allow_empty: bool = False
) -> list[str]:
    val = obj.get(key)
    if val is None and allow_empty:
        return []
    if not isinstance(val, list) or (not allow_empty and not val):
        raise ConfigError(f"{ctx} 缺少非空字符串列表字段 '{key}'")
    out: list[str] = []
    for item in val:
        if not isinstance(item, str) or not item.strip():
            raise ConfigError(f"{ctx}.{key} 中包含空值或非字符串")
        out.append(item.strip())
    return out


def load_config(config_path: Path) -> ArchConfig:
    """加载并强校验 .arch-rules.json 架构边界契约。"""
    try:
        raw = json.loads(config_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ConfigError(f"无法解析架构规则文件 {config_path}: {exc}") from exc

    if not isinstance(raw, dict):
        raise ConfigError("规则文件顶层必须是 JSON 对象")
    if raw.get("version") != 1:
        raise ConfigError("规则文件必须声明 version: 1")

    extra_ignores = _require_str_list(raw, "ignore_dirs", "顶层", allow_empty=True)
    ignore_dirs = set(DEFAULT_IGNORE_DIRS) | set(extra_ignores)

    seen_ids: set[str] = set()

    def register_id(rule_id: str, ctx: str) -> str:
        if rule_id in seen_ids:
            raise ConfigError(f"{ctx} 规则 id 重复: {rule_id}")
        seen_ids.add(rule_id)
        return rule_id

    def get_section_list(key: str) -> list[Any]:
        val = raw.get(key, [])
        if not isinstance(val, list):
            raise ConfigError(f"顶层字段 '{key}' 必须是 JSON 数组")
        return val

    import_rules: list[ImportRule] = []
    for idx, entry in enumerate(get_section_list("import_rules")):
        ctx = f"import_rules[{idx}]"
        if not isinstance(entry, dict):
            raise ConfigError(f"{ctx} 必须是 JSON 对象")
        rid = register_id(_require_nonempty_str(entry, "id", ctx), ctx)
        hint = _require_nonempty_str(entry, "hint", f"{ctx}({rid})")
        from_patterns = _require_str_list(entry, "from", f"{ctx}({rid})")
        forbid_patterns = _require_str_list(
            entry, "forbid", f"{ctx}({rid})", allow_empty=True
        )
        sibling = entry.get("forbid_cross_sibling")
        if sibling is not None:
            seg = (
                sibling.strip().rstrip("/").rsplit("/", 1)[-1]
                if isinstance(sibling, str)
                else ""
            )
            if not isinstance(sibling, str) or "*" not in seg or "**" in sibling:
                raise ConfigError(
                    f"{ctx}({rid}).forbid_cross_sibling 须为末段含单层 '*' 的兄弟目录模式，如 'src/features/*' 或 'scripts/*_lib'"
                )
            sibling = sibling.strip()
        if not forbid_patterns and not sibling:
            raise ConfigError(
                f"{ctx}({rid}) 至少需配置 forbid 或 forbid_cross_sibling 之一"
            )
        exclude_tests = bool(entry.get("exclude_tests", False))
        import_rules.append(
            ImportRule(
                id=rid,
                from_globs=[_scanners.compile_glob(p) for p in from_patterns],
                forbid_globs=[_scanners.compile_glob(p) for p in forbid_patterns],
                forbid_cross_sibling=sibling,
                exclude_tests=exclude_tests,
                hint=hint,
            )
        )

    pattern_rules: list[PatternRule] = []
    for idx, entry in enumerate(get_section_list("pattern_rules")):
        ctx = f"pattern_rules[{idx}]"
        if not isinstance(entry, dict):
            raise ConfigError(f"{ctx} 必须是 JSON 对象")
        rid = register_id(_require_nonempty_str(entry, "id", ctx), ctx)
        hint = _require_nonempty_str(entry, "hint", f"{ctx}({rid})")
        paths = _require_str_list(entry, "paths", f"{ctx}({rid})")
        regex_str = _require_nonempty_str(entry, "regex", f"{ctx}({rid})")
        try:
            compiled_re = re.compile(regex_str)
        except re.error as exc:
            raise ConfigError(f"{ctx}({rid}).regex 非法: {exc}") from exc
        pattern_rules.append(
            PatternRule(
                id=rid,
                path_globs=[_scanners.compile_glob(p) for p in paths],
                regex=compiled_re,
                exclude_tests=bool(entry.get("exclude_tests", True)),
                exclude_comments_and_strings=bool(
                    entry.get("exclude_comments_and_strings", True)
                ),
                hint=hint,
            )
        )

    root_guards: list[RootGuard] = []
    for idx, entry in enumerate(get_section_list("root_guards")):
        ctx = f"root_guards[{idx}]"
        if not isinstance(entry, dict):
            raise ConfigError(f"{ctx} 必须是 JSON 对象")
        rid = register_id(_require_nonempty_str(entry, "id", ctx), ctx)
        hint = _require_nonempty_str(entry, "hint", f"{ctx}({rid})")
        paths = _require_str_list(entry, "paths", f"{ctx}({rid})")
        max_lines = entry.get("max_lines")
        max_branches = entry.get("max_branches")
        if max_lines is not None and (
            isinstance(max_lines, bool)
            or not isinstance(max_lines, int)
            or max_lines <= 0
        ):
            raise ConfigError(f"{ctx}({rid}).max_lines 须为正整数")
        if max_branches is not None and (
            isinstance(max_branches, bool)
            or not isinstance(max_branches, int)
            or max_branches < 0
        ):
            raise ConfigError(f"{ctx}({rid}).max_branches 须为非负整数")
        if max_lines is None and max_branches is None:
            raise ConfigError(f"{ctx}({rid}) 至少需配置 max_lines 或 max_branches 之一")
        branch_re_raw = entry.get("branch_regex")
        branch_re: re.Pattern[str] | None = None
        if branch_re_raw is not None:
            if not isinstance(branch_re_raw, str) or not branch_re_raw.strip():
                raise ConfigError(f"{ctx}({rid}).branch_regex 须为非空正则字符串")
            try:
                branch_re = re.compile(branch_re_raw)
            except re.error as exc:
                raise ConfigError(f"{ctx}({rid}).branch_regex 非法: {exc}") from exc
        root_guards.append(
            RootGuard(
                id=rid,
                path_globs=[_scanners.compile_glob(p) for p in paths],
                max_lines=max_lines,
                max_branches=max_branches,
                branch_regex=branch_re,
                hint=hint,
            )
        )

    exceptions: list[ExceptionEntry] = []
    for idx, entry in enumerate(get_section_list("exceptions")):
        ctx = f"exceptions[{idx}]"
        if not isinstance(entry, dict):
            raise ConfigError(f"{ctx} 必须是 JSON 对象")
        rule_ref = _require_nonempty_str(entry, "rule", ctx)
        if rule_ref not in seen_ids:
            raise ConfigError(f"{ctx} 引用了未声明的规则 id: {rule_ref}")
        exc_path = _require_nonempty_str(entry, "path", ctx).replace("\\", "/")
        if exc_path.strip("/") in WIDE_EXCEPTION_PATTERNS or exc_path.startswith("/"):
            raise ConfigError(
                f"{ctx} 禁止使用绝对路径或全仓宽豁免模式: {exc_path}（豁免须限定到具体文件或窄子目录）"
            )
        reason = _require_nonempty_str(entry, "reason", ctx)
        expires_raw = entry.get("expires")
        expires_date: date | None = None
        if expires_raw is not None:
            if not isinstance(expires_raw, str) or not DATE_RE.match(expires_raw):
                raise ConfigError(f"{ctx}.expires 须为 YYYY-MM-DD 日期格式")
            try:
                expires_date = date.fromisoformat(expires_raw)
            except ValueError as exc:
                raise ConfigError(f"{ctx}.expires 日期非法: {exc}") from exc
        exceptions.append(
            ExceptionEntry(
                rule=rule_ref,
                path=exc_path,
                compiled_path=_scanners.compile_glob(exc_path),
                reason=reason,
                expires=expires_date,
            )
        )

    return ArchConfig(
        ignore_dirs=ignore_dirs,
        import_rules=import_rules,
        pattern_rules=pattern_rules,
        root_guards=root_guards,
        exceptions=exceptions,
    )


def _is_exempted(
    rule_id: str, rel_path: str, exceptions: list[ExceptionEntry], today: date
) -> bool:
    for exc in exceptions:
        if exc.rule != rule_id:
            continue
        if exc.expires is not None and exc.expires < today:
            continue
        if _scanners.matches_any_glob(rel_path, [exc.compiled_path]):
            return True
    return False


def _inspect_exceptions(
    config: ArchConfig,
    root: Path,
    config_rel: str,
    today: date,
    *,
    full_scan: bool,
) -> list[Issue]:
    issues: list[Issue] = []
    for exc in config.exceptions:
        if exc.expires is not None and exc.expires < today:
            issues.append(
                Issue(
                    rule="arch-exception-expired",
                    path=config_rel,
                    line=1,
                    message=(
                        f"架构豁免已过期：rule={exc.rule}, path={exc.path}, "
                        f"expires={exc.expires.isoformat()}（原由：{exc.reason}）"
                    ),
                    hint="请清理违规代码并删除该豁免；确需延期须重新架构评审并更新到期日与原因",
                )
            )
        elif (
            full_scan
            and not any(ch in exc.path for ch in "*?{")
            and not (root / exc.path).exists()
        ):
            issues.append(
                Issue(
                    rule="arch-exception-stale",
                    path=config_rel,
                    line=1,
                    message=f"架构豁免指向的路径已不存在：rule={exc.rule}, path={exc.path}",
                    hint="请删除已失效的僵尸豁免条目，保持架构规则清单准确",
                )
            )
    return issues


def _discover_files(
    root: Path, ignore_dirs: set[str], target_paths: list[Path] | None
) -> list[Path]:
    found: list[Path] = []

    def walk(cur: Path) -> None:
        for entry in sorted(cur.iterdir()):
            if entry.is_symlink():
                continue
            if entry.is_dir():
                if entry.name in ignore_dirs:
                    continue
                walk(entry)
            elif entry.is_file() and entry.suffix.lower() in SCAN_EXTS:
                found.append(entry)

    if target_paths is None:
        walk(root)
        return found

    for tp in target_paths:
        if tp.is_file():
            if tp.suffix.lower() in SCAN_EXTS:
                found.append(tp)
        elif tp.is_dir():
            rel_parts = tp.relative_to(root).parts
            if any(part in ignore_dirs for part in rel_parts):
                continue
            walk(tp)
    return sorted(set(found))


def inspect_file(
    file_path: Path, root: Path, config: ArchConfig, today: date
) -> list[Issue]:
    """对单个文件执行 import_rules、pattern_rules 与 root_guards 校验。"""
    rel_path = file_path.relative_to(root).as_posix()
    ext = file_path.suffix.lower()
    is_test = _scanners.is_test_path(rel_path)

    try:
        text = file_path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []

    issues: list[Issue] = []

    # 1. 层间依赖与兄弟隔离检查
    matching_import_rules = [
        rule
        for rule in config.import_rules
        if (not (rule.exclude_tests and is_test))
        and _scanners.matches_any_glob(rel_path, rule.from_globs)
        and not _is_exempted(rule.id, rel_path, config.exceptions, today)
    ]
    if matching_import_rules:
        imports_no_test = _scanners.extract_imports(
            text, rel_path, ext, exclude_rust_cfg_test=True
        )
        imports_with_test: list[_scanners.ImportRef] | None = None
        for rule in matching_import_rules:
            if rule.exclude_tests:
                refs = imports_no_test
            else:
                if imports_with_test is None:
                    imports_with_test = _scanners.extract_imports(
                        text, rel_path, ext, exclude_rust_cfg_test=False
                    )
                refs = imports_with_test

            src_bucket = (
                _scanners.extract_sibling_bucket(rel_path, rule.forbid_cross_sibling)
                if rule.forbid_cross_sibling
                else None
            )
            for ref in refs:
                candidates = [ref.raw]
                for res in ref.resolved:
                    if res and res not in candidates:
                        candidates.append(res)
                if rule.forbid_globs and any(
                    _scanners.matches_any_glob(c, rule.forbid_globs) for c in candidates
                ):
                    issues.append(
                        Issue(
                            rule=rule.id,
                            path=rel_path,
                            line=ref.line,
                            message=f"违反依赖方向边界：禁止导入 '{ref.raw}'",
                            hint=rule.hint,
                        )
                    )
                    continue
                if rule.forbid_cross_sibling and src_bucket:
                    for c in candidates:
                        target_bucket = _scanners.extract_sibling_bucket(
                            c, rule.forbid_cross_sibling, allow_bare=True
                        )
                        if target_bucket and target_bucket != src_bucket:
                            issues.append(
                                Issue(
                                    rule=rule.id,
                                    path=rel_path,
                                    line=ref.line,
                                    message=(
                                        f"违反功能目录隔离：'{src_bucket}' 禁止横向导入兄弟模块 "
                                        f"'{target_bucket}'（{ref.raw}）"
                                    ),
                                    hint=rule.hint,
                                )
                            )
                            break

    # 2. 高危 API / 模式禁令检查
    masked_cache: dict[tuple[bool, bool], str] = {}
    for rule in config.pattern_rules:
        if rule.exclude_tests and is_test:
            continue
        if not _scanners.matches_any_glob(rel_path, rule.path_globs):
            continue
        if _is_exempted(rule.id, rel_path, config.exceptions, today):
            continue
        cache_key = (rule.exclude_comments_and_strings, rule.exclude_tests)
        if cache_key not in masked_cache:
            masked_cache[cache_key] = (
                _scanners.mask_source(
                    text,
                    ext,
                    mask_strings=True,
                    exclude_rust_cfg_test=rule.exclude_tests,
                )
                if rule.exclude_comments_and_strings
                else (
                    _scanners.mask_rust_cfg_test(text)
                    if (ext == ".rs" and rule.exclude_tests)
                    else text
                )
            )
        scan_text = masked_cache[cache_key]
        for line_no, line in enumerate(scan_text.splitlines(), start=1):
            match = rule.regex.search(line)
            if match:
                issues.append(
                    Issue(
                        rule=rule.id,
                        path=rel_path,
                        line=line_no,
                        message=f"命中禁用模式 '{match.group(0).strip()}'",
                        hint=rule.hint,
                    )
                )

    # 3. 共享根文件防膨胀守卫
    line_count = len(text.splitlines())
    for guard in config.root_guards:
        if not _scanners.matches_any_glob(rel_path, guard.path_globs):
            continue
        if _is_exempted(guard.id, rel_path, config.exceptions, today):
            continue
        if guard.max_lines is not None and line_count > guard.max_lines:
            issues.append(
                Issue(
                    rule=guard.id,
                    path=rel_path,
                    line=line_count,
                    message=f"共享根文件超出行数上限（{line_count} > {guard.max_lines}）",
                    hint=guard.hint,
                )
            )
        if guard.max_branches is not None:
            branches = _scanners.count_branches(text, ext, guard.branch_regex)
            if branches > guard.max_branches:
                issues.append(
                    Issue(
                        rule=guard.id,
                        path=rel_path,
                        line=1,
                        message=f"共享根文件分支数超出上限（{branches} > {guard.max_branches}）",
                        hint=guard.hint,
                    )
                )

    return issues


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
            "diff",
            "-z",
            "--name-only",
            "--diff-filter=ACMR",
            diff_base,
        ]
    else:
        cmd = [
            "git",
            "-C",
            str(git_top),
            "status",
            "--porcelain=v1",
            "-z",
            "-uall",
        ]
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        raise RuntimeError(proc.stderr.strip() or "git 命令执行失败")

    out: list[Path] = []
    entries = proc.stdout.split("\0")
    idx = 0
    while idx < len(entries):
        raw = entries[idx]
        idx += 1
        if not raw:
            continue
        if diff_base:
            rel = raw
        else:
            if len(raw) < 4:
                continue
            xy, rel = raw[:2], raw[3:]
            # porcelain -z 下 R/C 后紧跟原路径 NUL 项，跳过原路径仅保留新路径
            if "R" in xy or "C" in xy:
                idx += 1
        candidate = (git_top / rel).resolve()
        if candidate.is_file() and candidate.is_relative_to(root):
            out.append(candidate)
    return sorted(set(out))


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="声明式跨语言架构边界与高危模式机械门禁脚本"
    )
    parser.add_argument("--root", default=".", help="目标仓库根目录（默认当前目录）")
    parser.add_argument(
        "--config",
        help=f"规则文件相对路径（默认 {DEFAULT_CONFIG_NAME}；显式指定时缺失直接报错）",
    )
    parser.add_argument(
        "--require-config",
        action="store_true",
        help=f"强制要求存在 {DEFAULT_CONFIG_NAME}，缺失时返回退出码 2",
    )
    parser.add_argument("--paths", nargs="+", help="仅检查指定相对文件或目录")
    parser.add_argument(
        "--changed-only", action="store_true", help="仅检查工作区变更文件"
    )
    parser.add_argument("--diff-base", help="仅检查相对指定 git 基准发生变更的文件")
    parser.add_argument(
        "--today", help="指定豁免过期校验基准日期（YYYY-MM-DD，默认当天 UTC）"
    )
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

    today = datetime.now(timezone.utc).date()
    if args.today:
        if not DATE_RE.match(args.today):
            print("错误：--today 须为 YYYY-MM-DD 格式", file=sys.stderr)
            return 2
        try:
            today = date.fromisoformat(args.today)
        except ValueError as exc:
            print(f"错误：--today 日期非法: {exc}", file=sys.stderr)
            return 2

    config_rel = args.config or DEFAULT_CONFIG_NAME
    if Path(config_rel).is_absolute():
        print(f"错误：--config 须为仓内相对路径: {config_rel}", file=sys.stderr)
        return 2
    config_path = (root / config_rel).resolve()
    if not config_path.is_relative_to(root):
        print(f"错误：规则文件路径越出仓库根目录: {config_rel}", file=sys.stderr)
        return 2

    if not config_path.is_file():
        if args.config or args.require_config:
            print(f"错误：架构规则文件不存在: {config_rel}", file=sys.stderr)
            return 2
        empty_report = {
            "root": str(root),
            "config": None,
            "scanned_files": 0,
            "issue_count": 0,
            "issues": [],
        }
        if args.json:
            print(json.dumps(empty_report, ensure_ascii=False, indent=2))
        else:
            print(f"未发现 {DEFAULT_CONFIG_NAME}，跳过架构边界检查。")
        return 0

    try:
        config = load_config(config_path)
    except ConfigError as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 2

    target_paths: list[Path] | None = None
    if args.paths:
        target_paths = []
        for raw in args.paths:
            if Path(raw).is_absolute():
                print(f"错误：--paths 须为仓内相对路径: {raw}", file=sys.stderr)
                return 2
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

    files = _discover_files(root, config.ignore_dirs, target_paths)
    config_norm_rel = config_path.relative_to(root).as_posix()
    issues = _inspect_exceptions(
        config, root, config_norm_rel, today, full_scan=(target_paths is None)
    )
    for file_path in files:
        issues.extend(inspect_file(file_path, root, config, today))

    issues.sort(key=lambda item: (item.path, item.line, item.rule, item.message))
    report: dict[str, Any] = {
        "root": str(root),
        "config": config_norm_rel,
        "scanned_files": len(files),
        "issue_count": len(issues),
        "issues": [asdict(item) for item in issues],
    }

    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print(
            f"架构边界扫描完成：规则 {config_norm_rel}、文件 {len(files)} 篇，"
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
