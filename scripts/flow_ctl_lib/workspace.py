"""工作区快照、路径防越界与批前备份/回退原语（仅依赖 Python 3 标准库）。"""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from . import FlowError

RepoPath = tuple[str, ...]
INTERNAL_IGNORED_ROOTS = {".git", ".tmp"}
BACKUP_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")


def parse_repo_path(raw: str, where: str) -> RepoPath:
    """解析仓内相对路径为规范片段；拒绝绝对路径、反斜杠、通配符与 .. 逃逸。"""
    if not isinstance(raw, str) or not raw.strip():
        raise FlowError(f"{where} 路径不能为空", exit_code=2)
    if raw.startswith("/") or "\\" in raw or any(ch in raw for ch in "*?[]"):
        raise FlowError(
            f"{where} 的 '{raw}' 须为仓内相对文件或目录，禁止绝对路径与通配符",
            exit_code=2,
        )
    parts = tuple(p for p in raw.split("/") if p not in ("", "."))
    if ".." in parts:
        raise FlowError(f"{where} 的 '{raw}' 禁止包含 '..'", exit_code=2)
    if not parts:
        raise FlowError(f"{where} 禁止直接指定整个仓库根目录 '.'", exit_code=2)
    if parts[0] in INTERNAL_IGNORED_ROOTS:
        raise FlowError(f"{where} 禁止指向内部保留目录 '{parts[0]}'", exit_code=2)
    return parts


def format_repo_path(parts: RepoPath) -> str:
    return "/".join(parts)


def path_covers(outer: RepoPath, inner: RepoPath) -> bool:
    return len(outer) <= len(inner) and inner[: len(outer)] == outer


def find_overlaps(
    left: list[RepoPath], right: list[RepoPath]
) -> list[tuple[RepoPath, RepoPath]]:
    return [
        (a, b) for a in left for b in right if path_covers(a, b) or path_covers(b, a)
    ]


def ensure_within_repo(repo: Path, rel_path: str) -> Path:
    """确认路径解析后位于仓库根目录内部，防止符号链接逃逸。"""
    repo_resolved = repo.resolve()
    candidate = repo_resolved / rel_path
    if candidate.is_symlink():
        target = candidate.resolve()
        if not target.is_relative_to(repo_resolved):
            raise FlowError(f"符号链接 '{rel_path}' 指向仓库外部，已拒绝操作")
        return candidate
    resolved = candidate.resolve()
    if not resolved.is_relative_to(repo_resolved):
        raise FlowError(f"路径 '{rel_path}' 越出仓库根目录，已拒绝操作")
    return candidate


def run_git(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(repo), "-c", "core.quotepath=false", *args],
        capture_output=True,
        text=True,
        check=False,
    )


def get_git_head(repo: Path) -> str | None:
    proc = run_git(repo, "rev-parse", "--verify", "HEAD")
    return proc.stdout.strip() if proc.returncode == 0 else None


def get_current_branch(repo: Path) -> str | None:
    proc = run_git(repo, "symbolic-ref", "--quiet", "--short", "HEAD")
    return proc.stdout.strip() if proc.returncode == 0 else None


def detect_default_branch(repo: Path) -> str:
    """探测默认主分支名（优先 origin/HEAD，其次 main/master）。"""
    sym = run_git(repo, "symbolic-ref", "--quiet", "refs/remotes/origin/HEAD")
    if sym.returncode == 0 and sym.stdout.strip():
        return sym.stdout.strip().rsplit("/", 1)[-1]
    for name in ("main", "master"):
        check = run_git(repo, "show-ref", "--verify", "--quiet", f"refs/heads/{name}")
        if check.returncode == 0:
            return name
    return get_current_branch(repo) or "main"


def is_tmp_ignored(repo: Path) -> bool:
    proc = run_git(repo, "check-ignore", "-q", ".tmp/flow_state.json")
    return proc.returncode == 0


def list_staged_paths(repo: Path) -> list[str]:
    proc = run_git(repo, "diff", "--cached", "--name-only", "-z")
    if proc.returncode != 0:
        raise FlowError(f"无法检查 Git 暂存区: {proc.stderr.strip()}")
    return sorted(p for p in proc.stdout.split("\0") if p)


def _hash_entry(repo: Path, rel_path: str) -> str:
    full = repo / rel_path
    if full.is_symlink():
        return f"symlink:{os.readlink(full)}"
    if not full.exists():
        return "deleted"
    if full.is_dir():
        return "dir"
    digest = hashlib.sha256()
    with full.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            digest.update(chunk)
    return f"sha256:{digest.hexdigest()}"


def list_dirty_files(repo: Path) -> list[str]:
    """列出全部未提交与未跟踪文件路径（排除 .tmp/ 与 .git/）。"""
    proc = run_git(repo, "status", "--porcelain", "-uall", "-z")
    if proc.returncode != 0:
        raise FlowError(f"无法读取 Git 工作区状态: {proc.stderr.strip()}")
    raw_entries = proc.stdout.split("\0")
    paths: set[str] = set()
    idx = 0
    while idx < len(raw_entries):
        entry = raw_entries[idx]
        idx += 1
        if not entry or len(entry) < 4:
            continue
        code = entry[:2]
        path = entry[3:]
        # 重命名或复制条目在 -z 下会跟一条源路径记录
        if (code[0] in ("R", "C") or code[1] in ("R", "C")) and idx < len(raw_entries):
            orig = raw_entries[idx]
            idx += 1
            if orig and not orig.startswith(".tmp/"):
                paths.add(orig)
        if not path or path == ".tmp" or path.startswith(".tmp/"):
            continue
        paths.add(path)
    return sorted(paths)


def capture_workspace_snapshot(repo: Path) -> dict[str, Any]:
    head = get_git_head(repo)
    if head is None:
        raise FlowError("目标仓库缺少有效 HEAD 提交")
    files = {rel: _hash_entry(repo, rel) for rel in list_dirty_files(repo)}
    return {"head": head, "files": files}


def diff_workspace_snapshot(
    repo: Path,
    saved: dict[str, Any],
    avoid_paths: list[str],
    allowed_paths: list[str] | None = None,
) -> dict[str, Any]:
    """核对当前工作区相对基准快照的变化、avoid_paths 完好性与越界路径。"""
    current = capture_workspace_snapshot(repo)
    saved_head = saved.get("head")
    saved_files: dict[str, str] = dict(saved.get("files", {}))
    cur_files: dict[str, str] = current["files"]

    all_paths = sorted(set(saved_files) | set(cur_files))
    changed_paths: list[str] = []
    for rel in all_paths:
        if saved_files.get(rel) != cur_files.get(rel):
            changed_paths.append(rel)

    avoid_parsed = [parse_repo_path(p, "avoid_paths") for p in avoid_paths]
    allowed_parsed = (
        [parse_repo_path(p, "allowed_paths") for p in allowed_paths]
        if allowed_paths is not None
        else None
    )

    avoid_touched: list[str] = []
    out_of_scope: list[str] = []
    for rel in changed_paths:
        rel_parts = tuple(p for p in rel.split("/") if p not in ("", "."))
        if any(
            path_covers(ap, rel_parts) or path_covers(rel_parts, ap)
            for ap in avoid_parsed
        ):
            avoid_touched.append(rel)
            continue
        if allowed_parsed is None or not any(
            path_covers(ap, rel_parts) for ap in allowed_parsed
        ):
            out_of_scope.append(rel)

    return {
        "head_changed": current["head"] != saved_head,
        "saved_head": saved_head,
        "current_head": current["head"],
        "changed_paths": changed_paths,
        "avoid_touched": avoid_touched,
        "out_of_scope": out_of_scope,
    }


def resolve_tmp_output_path(repo: Path, raw_out: str) -> Path:
    """确保输出路径严格位于目标仓库 .tmp/ 目录内部，禁止越界覆盖源码或仓外文件。"""
    if not isinstance(raw_out, str) or not raw_out.strip():
        raise FlowError("输出路径不能为空", exit_code=2)
    repo_resolved = repo.resolve()
    tmp_root = (repo_resolved / ".tmp").resolve()
    candidate = Path(raw_out)
    if not candidate.is_absolute():
        candidate = repo_resolved / candidate
    resolved = candidate.resolve()
    if not resolved.is_relative_to(tmp_root) or resolved == tmp_root:
        raise FlowError(
            f"输出路径 '{raw_out}' 必须位于目标仓库 .tmp/ 目录内部", exit_code=2
        )
    return resolved


def update_snapshot_for_paths(
    repo: Path,
    saved: dict[str, Any],
    scope_paths: list[str],
    *,
    update_head: bool = False,
) -> dict[str, Any]:
    """仅增量刷新 scope_paths 范围内的快照条目，绝不吸纳或洗白范围外的越界变动。"""
    current = capture_workspace_snapshot(repo)
    scope_parsed = [parse_repo_path(p, "scope_paths") for p in scope_paths]

    def in_scope(rel: str) -> bool:
        rel_parts = tuple(p for p in rel.split("/") if p not in ("", "."))
        return any(path_covers(sp, rel_parts) for sp in scope_parsed)

    new_files = {
        rel: digest
        for rel, digest in dict(saved.get("files", {})).items()
        if not in_scope(rel)
    }
    for rel, digest in current["files"].items():
        if in_scope(rel):
            new_files[rel] = digest

    return {
        "head": current["head"] if update_head else saved.get("head", current["head"]),
        "files": dict(sorted(new_files.items())),
    }


def _ancestor_dirs(rel_path: str) -> list[str]:
    parts = [p for p in rel_path.split("/") if p not in ("", ".")]
    return ["/".join(parts[:i]) for i in range(1, len(parts))]


def _collect_scope_entries(repo: Path, scope_rel: str) -> tuple[list[str], list[str]]:
    """收集范围内所有现存相对文件路径与目录路径（跳过 .git/.tmp 与越界符号链接）。"""
    target = ensure_within_repo(repo, scope_rel)
    files: list[str] = []
    dirs: list[str] = []
    if not target.exists() and not target.is_symlink():
        return files, dirs
    if target.is_symlink() or target.is_file():
        files.append(scope_rel)
        return files, dirs

    repo_resolved = repo.resolve()
    dirs.append(scope_rel)
    for root_str, dirnames, filenames in os.walk(target, followlinks=False):
        root_path = Path(root_str)
        dirnames[:] = sorted(d for d in dirnames if d not in INTERNAL_IGNORED_ROOTS)
        for d in dirnames:
            rel_d = (root_path / d).relative_to(repo_resolved).as_posix()
            dirs.append(rel_d)
        for fn in sorted(filenames):
            file_path = root_path / fn
            rel_f = file_path.relative_to(repo_resolved).as_posix()
            ensure_within_repo(repo, rel_f)
            files.append(rel_f)
    return files, dirs


def create_backup(
    repo: Path,
    backup_id: str,
    raw_allowed: list[str],
    avoid_paths: list[str],
    active_backups: dict[str, Any],
) -> dict[str, Any]:
    """对指定范围建立精确批前快照，阻断与 avoid_paths 及其他活跃快照的重叠。"""
    if not BACKUP_ID_RE.match(backup_id) or ".." in backup_id:
        raise FlowError(
            f"非法 backup id: '{backup_id}'（仅允许字母数字起头的 1–64 位字母/数字/._-，禁 '..'）",
            exit_code=2,
        )
    if backup_id in active_backups:
        raise FlowError(
            f"快照 '{backup_id}' 已处于活跃状态，请先 rollback 或 drop-backup"
        )
    if not raw_allowed:
        raise FlowError("backup 必须指定至少一个 --path", exit_code=2)

    allowed_parsed = [parse_repo_path(p, "allowed_paths") for p in raw_allowed]
    avoid_parsed = [parse_repo_path(p, "avoid_paths") for p in avoid_paths]
    if overlaps := find_overlaps(allowed_parsed, avoid_parsed):
        pair = ", ".join(
            f"{format_repo_path(a)} <-> {format_repo_path(b)}" for a, b in overlaps
        )
        raise FlowError(f"备份范围触碰他人改动 avoid_paths: {pair}")

    for other_id, other in active_backups.items():
        other_parsed = [
            parse_repo_path(p, f"active_backups[{other_id}]")
            for p in other.get("allowed_paths", [])
        ]
        if overlaps := find_overlaps(allowed_parsed, other_parsed):
            pair = ", ".join(
                f"{format_repo_path(a)} <-> {format_repo_path(b)}" for a, b in overlaps
            )
            raise FlowError(f"备份范围与活跃快照 '{other_id}' 重叠: {pair}")

    ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S_%fZ")
    rel_backup_dir = f".tmp/flow_archive/backups/{backup_id}-{ts}"
    abs_backup_dir = repo / rel_backup_dir
    files_root = abs_backup_dir / "files"
    files_root.mkdir(parents=True, exist_ok=True)

    preexisting_files: dict[str, str] = {}
    preexisting_dirs: set[str] = set()
    normalized_allowed = [format_repo_path(p) for p in allowed_parsed]
    for scope_rel in normalized_allowed:
        for anc in _ancestor_dirs(scope_rel):
            if (repo / anc).is_dir():
                preexisting_dirs.add(anc)
        files, dirs = _collect_scope_entries(repo, scope_rel)
        preexisting_dirs.update(dirs)
        for rel_f in files:
            src = repo / rel_f
            dst = files_root / rel_f
            dst.parent.mkdir(parents=True, exist_ok=True)
            if src.is_symlink():
                if dst.exists() or dst.is_symlink():
                    dst.unlink()
                os.symlink(os.readlink(src), dst)
            else:
                shutil.copy2(src, dst)
            preexisting_files[rel_f] = _hash_entry(repo, rel_f)

    return {
        "id": backup_id,
        "backup_dir": rel_backup_dir,
        "allowed_paths": normalized_allowed,
        "preexisting_files": preexisting_files,
        "preexisting_dirs": sorted(preexisting_dirs),
        "created_at": ts,
    }


def restore_backup(
    repo: Path,
    entry: dict[str, Any],
    avoid_paths: list[str],
    saved_snapshot: dict[str, Any],
) -> dict[str, Any]:
    """按批前快照精确还原范围内文件，清理本批新建文件与空目录，绝不使用 git clean。"""
    diff = diff_workspace_snapshot(
        repo, saved_snapshot, avoid_paths, entry.get("allowed_paths")
    )
    if diff["avoid_touched"]:
        raise FlowError(
            f"检测到 avoid_paths 已被修改，拒绝自动回退: {diff['avoid_touched']}"
        )

    backup_dir = repo / entry["backup_dir"] / "files"
    preexisting_files: dict[str, str] = dict(entry.get("preexisting_files", {}))
    preexisting_dirs = set(entry.get("preexisting_dirs", []))
    allowed_paths: list[str] = list(entry.get("allowed_paths", []))

    removed_new_files: list[str] = []
    cur_dirs: set[str] = set()
    for scope_rel in allowed_paths:
        cur_files, dirs = _collect_scope_entries(repo, scope_rel)
        cur_dirs.update(dirs)
        for rel_f in cur_files:
            if rel_f not in preexisting_files:
                target = repo / rel_f
                target.unlink()
                removed_new_files.append(rel_f)
                cur_dirs.update(_ancestor_dirs(rel_f))

    restored_files: list[str] = []
    for rel_f, expected_hash in sorted(preexisting_files.items()):
        src = backup_dir / rel_f
        dst = repo / rel_f
        # 若祖先路径被错误替换为普通文件或符号链接，先清理再建父目录
        for anc in _ancestor_dirs(rel_f):
            anc_path = repo / anc
            if anc_path.is_symlink() or anc_path.is_file():
                anc_path.unlink()
        dst.parent.mkdir(parents=True, exist_ok=True)
        if dst.is_symlink() or dst.exists():
            if dst.is_dir() and not dst.is_symlink():
                shutil.rmtree(dst)
            else:
                dst.unlink()
        if src.is_symlink():
            os.symlink(os.readlink(src), dst)
        else:
            shutil.copy2(src, dst)
        actual_hash = _hash_entry(repo, rel_f)
        if actual_hash != expected_hash:
            raise FlowError(
                f"回退校验失败：{rel_f} 哈希不匹配（期望 {expected_hash}，实际 {actual_hash}）"
            )
        restored_files.append(rel_f)

    # 自底向上移除本批新建且已清空的目录
    removed_new_dirs: list[str] = []
    for rel_d in sorted(
        cur_dirs - preexisting_dirs, key=lambda s: s.count("/"), reverse=True
    ):
        dir_path = repo / rel_d
        if dir_path.is_dir() and not any(dir_path.iterdir()):
            dir_path.rmdir()
            removed_new_dirs.append(rel_d)

    return {
        "restored_files": restored_files,
        "removed_new_files": sorted(removed_new_files),
        "removed_new_dirs": sorted(removed_new_dirs),
    }
