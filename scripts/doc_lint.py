#!/usr/bin/env python3
"""Markdown 文档机械校验脚本（仅依赖 Python 3 标准库）。

校验能力：
1. 相对链接（行内、引用式、HTML href/src）目标存在性、越界拦截与 #锚点校验（按 GitHub 标题锚点规则）
2. 目录与文件名规范（英文 kebab-case 目录、README.md 索引、无空格正文名）
3. README.md 导航完整性与孤立文档检测（基于根 README.md 与各子目录 README.md 可达性）
4. Markdown 结构与可读性检查：编码、未闭合代码块或注释、宽表格、超长散文段、超长列表行与单行嵌套长句
5. SKILL.md 静态门禁：frontmatter 必填字段与长度上限、技能名与目录一致、同仓自动触发技能触发词高重叠检测

退出码：0 通过；1 检出问题；2 参数错误或未找到任何文档。
"""

from __future__ import annotations

import argparse
import html
import json
import re
import sys
import unicodedata
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import unquote

if __package__:
    from .doc_lint_lib import skills as _skill_lint
else:
    _SCRIPT_DIR = str(Path(__file__).resolve().parent)
    if _SCRIPT_DIR not in sys.path:
        sys.path.insert(0, _SCRIPT_DIR)
    from doc_lint_lib import skills as _skill_lint

FENCE_OPEN_RE = re.compile(
    r"^(\s*(?:>\s*|(?:[-*+]|\d{1,9}[.)])\s+)*)(`{3,}|~{3,})(.*)$"
)
FENCE_CLOSE_RE = re.compile(r"^\s*(`{3,}|~{3,})\s*$")
QUOTE_PREFIX_RE = re.compile(r"^\s*(?:>\s?)+")
HEADING_RE = re.compile(r"^ {0,3}(#{1,6})\s+(.+?)\s*#*\s*$")
SETEXT_RE = re.compile(r"^ {0,3}(?:=+|-+)\s*$")
CODE_SPAN_RE = re.compile(r"(?<![`\\])(`+)(?!`)(.+?)(?<!`)\1(?!`)")
ESCAPE_RE = re.compile(r"\\[\[\]!|<\\]")
EMPHASIS_RE = re.compile(r"(?<!\w)(_{1,3})(?=[^\s_])(.+?)(?<=[^\s_])\1(?!\w)")
# 链接目标允许一层成对括号；其后的标题或未转义空格后的残余一并吞掉，由目标存在性检查报错
_LINK_DEST = (
    r"\(\s*(?P<dest><[^<>]*>|(?:\\.|[^\s()\\]|\((?:\\.|[^\s()\\])*\))*)"
    r"(?:\s(?:[^()]|\([^()]*\))*)?\)"
)
IMAGE_RE = re.compile(r"!\[(?P<text>[^\[\]]*)\]" + _LINK_DEST)
LINK_RE = re.compile(r"(?<!!)\[(?P<text>(?:[^\[\]]|\[[^\[\]]*\])*)\]" + _LINK_DEST)
LINK_DEF_RE = re.compile(r"^ {0,3}\[(?!\^)([^\[\]]+)\]:\s*(<[^<>]*>|\S+)")
HTML_TAG_RE = re.compile(r"</?([a-zA-Z][\w-]*)(?:\s[^<>]*)?/?>")
HTML_ATTR_RE = re.compile(
    r"\s(href|src|id|name)\s*=\s*(?:\"([^\"]*)\"|'([^']*)')", re.IGNORECASE
)
FRONT_MATTER_KEY_RE = re.compile(r"^[A-Za-z_][\w-]*\s*:")
TABLE_SEP_RE = re.compile(r"^\s*\|?\s*:?-{3,}:?\s*(\|\s*:?-{3,}:?\s*)+\|?\s*$")
KEBAB_DIR_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
LIST_OR_QUOTE_RE = re.compile(r"^\s*(?:[-*+]|\d+[.)]|>)\s+")
HR_RE = re.compile(r"^\s*(?:[-*_]\s*){3,}$")

EXTERNAL_SCHEMES = ("http://", "https://", "mailto:", "tel:", "data:", "javascript:")
IGNORED_DIRS = {"node_modules", "__pycache__"}
# 仅在文档目录之外视为构建产物或工作树副本；文档目录内可能是正常主题名
NON_DOC_DIRS = {"target", "dist", "build", "worktrees"}
# 由 Agent 工具自动加载的文本：参与扫描，但不要求从 README 导航可达
AGENT_DIRS = {".claude", ".agents", ".codex"}
AGENT_FILES = {"AGENTS.md", "CLAUDE.md"}


@dataclass(frozen=True)
class Issue:
    rule: str
    path: str
    line: int
    message: str


@dataclass(frozen=True)
class Link:
    line: int
    target: str
    is_nav: bool  # 图片、媒体与未被引用的链接定义不计入导航可达性


@dataclass
class DocInfo:
    rel_path: str
    anchors: list[str] = field(default_factory=list)
    rel_links: list[str] = field(default_factory=list)


def mask_syntax(text: str) -> str:
    """将行内代码与转义字符替换为等长占位符，使句法匹配位置与原文一一对应。"""
    masked = CODE_SPAN_RE.sub(lambda m: "\0" * len(m.group(0)), text)
    return ESCAPE_RE.sub("\0\0", masked)


def visible_text(
    text: str, *, drop_code: bool = False, drop_markup: bool = False
) -> str:
    """剥离链接 URL 与反引号定界符；可选剥离代码内容，或 HTML 标签与下划线强调。"""
    masked = mask_syntax(text)
    dropped: set[int] = set()
    for m in CODE_SPAN_RE.finditer(text):
        ticks = len(m.group(1))
        if drop_code:
            dropped.update(range(m.start(), m.end()))
        else:
            dropped.update(range(m.start(), m.start() + ticks))
            dropped.update(range(m.end() - ticks, m.end()))
    for pattern in (IMAGE_RE, LINK_RE):
        for m in pattern.finditer(masked):
            dropped.update(range(m.start(), m.start("text")))
            dropped.update(range(m.end("text"), m.end()))
    if drop_markup:
        for m in HTML_TAG_RE.finditer(masked):
            dropped.update(range(m.start(), m.end()))
        for m in EMPHASIS_RE.finditer(masked):
            dropped.update(range(m.start(), m.start(2)))
            dropped.update(range(m.end(2), m.end()))
    return "".join(ch for idx, ch in enumerate(text) if idx not in dropped)


def github_slug(heading_text: str) -> str:
    """按 GitHub Markdown 规则生成标题锚点。"""
    text = visible_text(heading_text, drop_markup=True).strip().lower()
    out: list[str] = []
    for ch in text:
        if ch == " ":
            out.append("-")
        elif ch in "-_" or unicodedata.category(ch)[0] in ("L", "N"):
            out.append(ch)
    return "".join(out)


def display_width(text: str) -> int:
    """估算终端等宽显示宽度（东亚宽字符按 2 列计）。"""
    width = 0
    for ch in text:
        width += 2 if unicodedata.east_asian_width(ch) in ("F", "W") else 1
    return width


def has_nested_parens(text: str) -> bool:
    """检测是否存在双层及以上嵌套括号（兼容中英文圆括号）。"""
    depth = 0
    for ch in text:
        if ch in ("(", "（"):
            depth += 1
            if depth >= 2:
                return True
        elif ch in (")", "）"):
            depth = max(0, depth - 1)
    return False


def count_paren_pairs(text: str) -> int:
    """统计成对圆括号数量（兼容中英文圆括号）。"""
    depth = pairs = 0
    for ch in text:
        if ch in ("(", "（"):
            depth += 1
        elif ch in (")", "）") and depth > 0:
            depth -= 1
            pairs += 1
    return pairs


def has_unescaped_pipe(text: str) -> bool:
    """判断非代码文本中是否包含未转义管道符。"""
    return "|" in mask_syntax(text)


def split_table_cells(line: str) -> list[str]:
    """按表格列切分，忽略转义管道符与行内代码内的管道符。"""
    text = line.strip()
    masked = mask_syntax(text)
    start = 1 if masked.startswith("|") else 0
    end = len(text) - 1 if len(text) > 1 and masked.endswith("|") else len(text)
    cuts = [i for i in range(start, end) if masked[i] == "|"]
    return [
        text[a:b].strip() for a, b in zip([start, *(c + 1 for c in cuts)], [*cuts, end])
    ]


def _strip_comments(line: str, in_comment: bool) -> tuple[str, bool]:
    """移除行内 HTML 注释（行内代码中的注释符号除外），返回剩余文本与是否仍在注释内。"""
    kept: list[str] = []
    rest = line
    while True:
        if in_comment:
            end = rest.find("-->")
            if end == -1:
                return "".join(kept), True
            rest = rest[end + 3 :]
            in_comment = False
        start = mask_syntax(rest).find("<!--")
        if start == -1:
            kept.append(rest)
            return "".join(kept), False
        kept.append(rest[:start])
        rest = rest[start + 4 :]
        in_comment = True


def _front_matter_length(lines: list[str]) -> int:
    """返回文件头 YAML front matter 的行数（含边界行），不存在则为 0。"""
    if len(lines) < 3 or lines[0].rstrip() != "---":
        return 0
    if not FRONT_MATTER_KEY_RE.match(lines[1]):
        return 0
    for idx in range(2, len(lines)):
        if lines[idx].rstrip() in ("---", "..."):
            return idx + 1
    return 0


def scan_markdown_lines(
    lines: list[str],
) -> tuple[list[tuple[int, str, bool]], tuple[int, str] | None]:
    """标注每行是否为非正文（front matter 或围栏代码块），剔除 HTML 注释并检测未闭合结构。

    第二个返回值为未闭合结构的 (起始行号, 规则名)。
    """
    tagged: list[tuple[int, str, bool]] = []
    header_len = _front_matter_length(lines)
    fence: str | None = None
    fence_quoted = False
    in_comment = False
    open_line = 0

    for line_no, raw_line in enumerate(lines, start=1):
        if line_no <= header_len:
            tagged.append((line_no, raw_line, True))
            continue

        if fence is not None and fence_quoted and not raw_line.lstrip().startswith(">"):
            fence = None  # 引用块结束即隐式结束其中的围栏
        if fence is not None:
            body = QUOTE_PREFIX_RE.sub("", raw_line) if fence_quoted else raw_line
            close = FENCE_CLOSE_RE.match(body)
            if close and close.group(1).startswith(fence):
                fence = None
            tagged.append((line_no, raw_line, True))
            continue

        was_in_comment = in_comment
        line, in_comment = _strip_comments(raw_line, in_comment)
        if in_comment and not was_in_comment:
            open_line = line_no
        opening = FENCE_OPEN_RE.match(line)
        # CommonMark: 反引号围栏的 info string 禁止包含反引号，否则视为行内代码
        if opening and not (opening.group(2)[0] == "`" and "`" in opening.group(3)):
            fence = opening.group(2)
            fence_quoted = ">" in opening.group(1)
            open_line = line_no
            tagged.append((line_no, line, True))
            continue
        tagged.append((line_no, line, False))

    if fence is not None and not fence_quoted:
        return tagged, (open_line, "unclosed-fence")
    if in_comment:
        return tagged, (open_line, "unclosed-comment")
    return tagged, None


def _iter_html_attrs(line: str) -> list[tuple[str, str, str]]:
    """提取行内 HTML 标签的 (标签名, 属性名, 属性值)。"""
    return [
        (tag.group(1).lower(), attr.group(1).lower(), html.unescape(value))
        for tag in HTML_TAG_RE.finditer(mask_syntax(line))
        for attr in HTML_ATTR_RE.finditer(tag.group(0))
        if (value := attr.group(2) or attr.group(3) or "")
    ]


def collect_anchors(tagged_lines: list[tuple[int, str, bool]]) -> list[str]:
    """提取标题锚点（ATX 与 Setext，按 GitHub 规则去重）及显式 HTML 锚点。"""
    anchors: list[str] = []
    anchor_counts: dict[str, int] = {}
    paragraph: list[str] = []

    def add_heading(text: str) -> None:
        base = github_slug(text)
        if not base:
            return
        count = anchor_counts.get(base, 0)
        anchor_counts[base] = count + 1
        anchors.append(base if count == 0 else f"{base}-{count}")

    for _, line, is_fenced in tagged_lines:
        if is_fenced:
            paragraph = []
            continue
        for tag, attr, value in _iter_html_attrs(line):
            if attr == "id" or (attr == "name" and tag == "a"):
                anchors.append(value)
        if heading_match := HEADING_RE.match(line):
            add_heading(heading_match.group(2))
            paragraph = []
        elif paragraph and SETEXT_RE.match(line):
            add_heading(" ".join(paragraph))
            paragraph = []
        elif not line.strip() or LIST_OR_QUOTE_RE.match(line) or HR_RE.match(line):
            paragraph = []
        else:
            paragraph.append(line.strip())
    return anchors


def _read_lines(file_path: Path) -> list[str] | None:
    """按 UTF-8 读取文本行，编码不合法时返回 None。"""
    try:
        return file_path.read_text(encoding="utf-8-sig").splitlines()
    except UnicodeDecodeError:
        return None


def extract_anchors(file_path: Path) -> set[str]:
    """提取任意 Markdown 文件的锚点集合。"""
    tagged, _ = scan_markdown_lines(_read_lines(file_path) or [])
    return set(collect_anchors(tagged))


def _iter_md_files(base_dir: Path, docs_dir: Path) -> list[Path]:
    def is_ignored(path: Path) -> bool:
        name = path.name
        if name.startswith("."):
            return name not in AGENT_DIRS
        if name in NON_DOC_DIRS:
            return docs_dir not in path.parents and path != docs_dir
        return name in IGNORED_DIRS

    found: list[Path] = []
    for path in base_dir.rglob("*.md"):
        parents = path.relative_to(base_dir).parents
        if not any(is_ignored(base_dir / p) for p in parents if p.name):
            found.append(path)
    return found


def discover_files(
    root: Path, docs_dir: Path, check_all_root_md: bool
) -> tuple[list[Path], list[Issue]]:
    """收集校验目标 Markdown 文件列表，并报告失效或指向仓库外部的符号链接。"""
    candidates: list[Path] = []
    if docs_dir.is_dir() and not check_all_root_md:
        readme = root / "README.md"
        if readme.is_file() or readme.is_symlink():
            candidates.append(readme)
        candidates.extend(_iter_md_files(docs_dir, docs_dir))
    else:
        candidates.extend(_iter_md_files(root, docs_dir))

    files: set[Path] = set()
    issues: list[Issue] = []
    for candidate in candidates:
        if candidate.is_dir():
            continue
        if not candidate.exists():
            issues.append(
                Issue(
                    rule="broken-link",
                    path=candidate.relative_to(root).as_posix(),
                    line=1,
                    message="符号链接的目标不存在或循环指向",
                )
            )
            continue
        resolved = candidate.resolve()
        try:
            resolved.relative_to(root)
        except ValueError:
            rel_link = candidate.relative_to(root).as_posix()
            issues.append(
                Issue(
                    rule="link-outside-repo",
                    path=rel_link,
                    line=1,
                    message=f"符号链接指向仓库外部: '{resolved}'",
                )
            )
            continue
        files.add(resolved)
    return sorted(files), issues


def _clean_target(raw: str) -> str:
    target = raw.strip()
    if target.startswith("<") and target.endswith(">"):
        target = target[1:-1].strip()
    return re.sub(r"\\([!-/:-@\[-`{-~])", r"\1", target)


def _extract_line_links(line: str, line_no: int) -> list[Link]:
    """提取单行内的行内链接、图片与 HTML href/src（忽略行内代码与转义）。"""
    masked = mask_syntax(line)
    links = [
        Link(line_no, _clean_target(line[m.start("dest") : m.end("dest")]), is_nav)
        for pattern, is_nav in ((IMAGE_RE, False), (LINK_RE, True))
        for m in pattern.finditer(masked)
    ]
    links.extend(
        Link(line_no, value.strip(), attr == "href")
        for _, attr, value in _iter_html_attrs(line)
        if attr in ("href", "src")
    )
    return [link for link in links if link.target]


def _check_table_line(
    line: str, rel_path: str, line_no: int, max_table_cols: int, max_table_width: int
) -> list[Issue]:
    if TABLE_SEP_RE.match(line):
        return []
    issues: list[Issue] = []
    cells = split_table_cells(line)
    if len(cells) > max_table_cols:
        issues.append(
            Issue(
                rule="wide-table",
                path=rel_path,
                line=line_no,
                message=f"表格列数 {len(cells)} 超过上限 {max_table_cols}，建议改为分层列表",
            )
        )
    row_width = display_width(visible_text(line))
    if row_width > max_table_width:
        issues.append(
            Issue(
                rule="wide-table",
                path=rel_path,
                line=line_no,
                message=f"表格行可见宽度 {row_width} 超过上限 {max_table_width}，建议拆分或改用分层列表",
            )
        )
    return issues


def _check_dense_long_line(
    stripped: str,
    rel_path: str,
    line_no: int,
    max_line_width: int,
    max_list_width: int,
    max_list_prose_width: int,
) -> Issue | None:
    syntax = visible_text(stripped, drop_code=True)
    width = display_width(visible_text(stripped))
    prose_width = display_width(syntax)
    semicolon_count = syntax.count(";") + syntax.count("；")
    is_list_or_quote = LIST_OR_QUOTE_RE.match(stripped) is not None
    if has_nested_parens(syntax) and semicolon_count >= 1 and width > 80:
        return Issue(
            rule="nested-long-line",
            path=rel_path,
            line=line_no,
            message=f"单行含嵌套括号与分号（可见宽度 {width}），建议拆为分层短列表",
        )
    if width > max_line_width and semicolon_count >= 2:
        return Issue(
            rule="nested-long-line",
            path=rel_path,
            line=line_no,
            message=(
                f"单行可见宽度 {width} 超过上限 {max_line_width}"
                f" 且含 {semicolon_count} 个分号，建议拆为分层短列表"
            ),
        )
    if is_list_or_quote and prose_width > max_line_width:
        body_before_end = syntax.rstrip(" \t”’\"'）)」』】*_~").removesuffix("。")
        if "。" in body_before_end:
            return Issue(
                rule="nested-long-line",
                path=rel_path,
                line=line_no,
                message=(
                    f"列表或引用单行含多句完整叙述（纯文本宽度 {prose_width}），"
                    "建议按一条一件事拆为分层短列表"
                ),
            )
        paren_pairs = count_paren_pairs(syntax)
        if paren_pairs >= 3:
            return Issue(
                rule="nested-long-line",
                path=rel_path,
                line=line_no,
                message=(
                    f"列表或引用单行含 {paren_pairs} 对并列括号（纯文本宽度 {prose_width}），"
                    "建议拆为分层短列表"
                ),
            )
    if is_list_or_quote and width > max_list_width:
        return Issue(
            rule="long-list-line",
            path=rel_path,
            line=line_no,
            message=f"列表或引用单行可见宽度 {width} 超过上限 {max_list_width}，建议拆为分层短列表",
        )
    if is_list_or_quote and prose_width > max_list_prose_width:
        return Issue(
            rule="long-list-line",
            path=rel_path,
            line=line_no,
            message=(
                f"列表或引用单行剥离代码后纯文本宽度 {prose_width} 超过上限 "
                f"{max_list_prose_width}，建议按一条一件事拆为分层短列表"
            ),
        )
    return None


def inspect_file(
    file_path: Path,
    root: Path,
    max_table_cols: int,
    max_table_width: int,
    max_prose_chars: int,
    max_line_width: int,
    max_list_width: int,
    max_list_prose_width: int,
) -> tuple[DocInfo, list[Link], list[Issue]]:
    """单文件结构、格式、锚点与原始链接解析。"""
    rel_path = file_path.relative_to(root).as_posix()
    lines = _read_lines(file_path)
    if lines is None:
        return (
            DocInfo(rel_path=rel_path),
            [],
            [Issue("invalid-encoding", rel_path, 1, "文件不是合法 UTF-8 编码")],
        )
    tagged_lines, unclosed = scan_markdown_lines(lines)

    info = DocInfo(rel_path=rel_path, anchors=collect_anchors(tagged_lines))
    raw_links: list[Link] = []
    link_defs: list[tuple[int, str, str]] = []
    body_lines: list[str] = []
    issues: list[Issue] = []

    prose_start_line: int | None = None
    prose_parts: list[str] = []
    in_table = False

    def flush_prose() -> None:
        nonlocal prose_start_line, prose_parts
        if prose_start_line is not None and prose_parts:
            merged = "".join(visible_text(part).strip() for part in prose_parts)
            if len(merged) > max_prose_chars:
                issues.append(
                    Issue(
                        rule="long-prose",
                        path=rel_path,
                        line=prose_start_line,
                        message=f"连续散文段 {len(merged)} 字超过上限 {max_prose_chars}，建议改为分层短列表",
                    )
                )
        prose_start_line = None
        prose_parts = []

    total_lines = len(tagged_lines)
    for idx, (line_no, raw_line, is_fenced) in enumerate(tagged_lines):
        if is_fenced:
            in_table = False
            flush_prose()
            continue

        stripped = raw_line.strip()
        if not stripped:
            in_table = False
            flush_prose()
            continue

        if definition := LINK_DEF_RE.match(raw_line):
            label, target = definition.groups()
            link_defs.append((line_no, label, _clean_target(target)))
            in_table = False
            flush_prose()
            continue

        body_lines.append(raw_line)
        raw_links.extend(_extract_line_links(raw_line, line_no))

        if HEADING_RE.match(raw_line):
            in_table = False
            flush_prose()
            continue

        next_is_sep = (
            idx + 1 < total_lines
            and not tagged_lines[idx + 1][2]
            and TABLE_SEP_RE.match(tagged_lines[idx + 1][1]) is not None
        )
        is_table_header = next_is_sep and has_unescaped_pipe(raw_line)
        is_table_sep = TABLE_SEP_RE.match(raw_line) is not None
        is_table_row = stripped.startswith("|") or (
            in_table
            and not LIST_OR_QUOTE_RE.match(raw_line)
            and not HR_RE.match(raw_line)
            and has_unescaped_pipe(raw_line)
        )
        if is_table_header or is_table_sep or is_table_row:
            in_table = True
            flush_prose()
            issues.extend(
                _check_table_line(
                    raw_line, rel_path, line_no, max_table_cols, max_table_width
                )
            )
            continue

        in_table = False
        dense_issue = _check_dense_long_line(
            stripped,
            rel_path,
            line_no,
            max_line_width,
            max_list_width,
            max_list_prose_width,
        )
        if dense_issue is not None:
            issues.append(dense_issue)

        if (
            LIST_OR_QUOTE_RE.match(raw_line)
            or HR_RE.match(raw_line)
            or SETEXT_RE.match(raw_line)
            or stripped.startswith("<")
        ):
            flush_prose()
            continue

        if prose_start_line is None:
            prose_start_line = line_no
        prose_parts.append(stripped)

    flush_prose()

    body = "\n".join(body_lines).lower()
    raw_links.extend(
        Link(line_no, target, f"[{label.lower()}]" in body)
        for line_no, label, target in link_defs
    )

    if unclosed is not None:
        open_line, rule = unclosed
        name = "围栏代码块" if rule == "unclosed-fence" else "HTML 注释"
        issues.append(Issue(rule, rel_path, open_line, f"存在未闭合的{name}"))

    return info, raw_links, issues


def validate_naming_and_indexes(
    files: list[Path], root: Path, docs_dir: Path
) -> list[Issue]:
    """校验目录命名、文件命名与 docs 子目录 README.md 索引覆盖。"""
    issues: list[Issue] = []

    dirs_with_md: set[Path] = set()
    for file_path in files:
        rel_path = file_path.relative_to(root).as_posix()
        if " " in file_path.name:
            issues.append(
                Issue(
                    rule="filename-space",
                    path=rel_path,
                    line=1,
                    message="文件名禁止包含空格",
                )
            )
        if docs_dir in file_path.parents:
            dirs_with_md.add(file_path.parent)
            rel_to_docs = file_path.relative_to(docs_dir)
            for dir_part in rel_to_docs.parts[:-1]:
                if not KEBAB_DIR_RE.match(dir_part):
                    issues.append(
                        Issue(
                            rule="dir-naming",
                            path=rel_path,
                            line=1,
                            message=f"目录名 '{dir_part}' 不符合英文小写/kebab-case 规范",
                        )
                    )

    checked_dirs: set[Path] = set()
    for d in sorted(dirs_with_md):
        cur = d
        while True:
            if cur not in checked_dirs:
                checked_dirs.add(cur)
                index_file = cur / "README.md"
                if not index_file.is_file():
                    issues.append(
                        Issue(
                            rule="missing-dir-readme",
                            path=cur.relative_to(root).as_posix(),
                            line=1,
                            message="包含文档的目录缺少 README.md 导航索引",
                        )
                    )
            if cur == docs_dir:
                break
            cur = cur.parent

    return issues


def _resolve_link_target(
    file_path: Path, line_no: int, target: str, decoded_path: str, root: Path
) -> Path | Issue:
    """解析链接指向的仓内文件或目录（目录优先取其 README.md），不合法时返回问题。"""

    def issue(rule: str, message: str) -> Issue:
        return Issue(rule, file_path.relative_to(root).as_posix(), line_no, message)

    if not decoded_path:
        return file_path
    if decoded_path.startswith("/"):
        return issue("absolute-link", f"跨文档/仓内引用请使用相对链接而非 '{target}'")
    if "\0" in decoded_path:  # 链接中的 %00；文件系统接口遇空字节直接抛错
        return issue("broken-link", f"链接目标不存在: '{target}'")

    resolved = (file_path.parent / decoded_path).resolve()
    if not resolved.is_relative_to(root):
        return issue("link-outside-repo", f"链接 '{target}' 指向仓库外部")
    if not resolved.exists():
        return issue("broken-link", f"链接目标不存在: '{target}'")

    dir_readme = resolved / "README.md"
    if not dir_readme.is_file():
        return resolved
    resolved_readme = dir_readme.resolve()
    if not resolved_readme.is_relative_to(root):
        return issue("link-outside-repo", f"目录索引链接 '{target}' 指向仓库外部")
    return resolved_readme


def _validate_single_link(
    file_path: Path,
    rel_path: str,
    link: Link,
    root: Path,
    docs_by_rel: dict[str, DocInfo],
    anchor_cache: dict[Path, set[str]],
) -> Issue | None:
    line_no, target = link.line, link.target
    if target.lower().startswith(EXTERNAL_SCHEMES):
        return None

    path_part, _, frag_part = target.partition("#")
    decoded_path = unquote(path_part.split("?", 1)[0])
    resolved_target = _resolve_link_target(
        file_path, line_no, target, decoded_path, root
    )
    if isinstance(resolved_target, Issue):
        return resolved_target

    target_rel = resolved_target.relative_to(root).as_posix()
    if link.is_nav and target_rel in docs_by_rel:
        docs_by_rel[rel_path].rel_links.append(target_rel)

    is_md_file = resolved_target.suffix.lower() == ".md" and resolved_target.is_file()
    if frag_part and is_md_file:
        anchor = unquote(frag_part)
        if resolved_target not in anchor_cache:
            anchor_cache[resolved_target] = extract_anchors(resolved_target)
        if anchor not in anchor_cache[resolved_target]:
            return Issue(
                rule="broken-anchor",
                path=rel_path,
                line=line_no,
                message=f"目标 '{target}' 的锚点 '#{anchor}' 不存在",
            )
    return None


def _resolve_entry_doc(
    root: Path, docs_dir: Path, docs_by_rel: dict[str, DocInfo]
) -> str | None:
    docs_index = (docs_dir / "README.md").relative_to(root).as_posix()
    for entry in ("README.md", docs_index):
        if entry in docs_by_rel:
            return entry
    return None


def _is_agent_text(rel_path: str) -> bool:
    parts = rel_path.split("/")
    return parts[-1] in AGENT_FILES or not AGENT_DIRS.isdisjoint(parts[:-1])


def _check_orphan_docs(
    entry_rel: str | None, docs_by_rel: dict[str, DocInfo]
) -> list[Issue]:
    if entry_rel is None or len(docs_by_rel) <= 1:
        return []
    visited: set[str] = {entry_rel}
    queue: deque[str] = deque([entry_rel])
    while queue:
        cur = queue.popleft()
        for nxt in docs_by_rel[cur].rel_links:
            if nxt not in visited:
                visited.add(nxt)
                queue.append(nxt)
    return [
        Issue(
            rule="orphan-doc",
            path=rel_path,
            line=1,
            message=f"文档未从 {entry_rel} 导航链可达（孤立文档）",
        )
        for rel_path in sorted(docs_by_rel)
        if rel_path not in visited and not _is_agent_text(rel_path)
    ]


def validate_links_and_reachability(
    files: list[Path],
    root: Path,
    docs_dir: Path,
    docs_by_rel: dict[str, DocInfo],
    raw_links_by_rel: dict[str, list[Link]],
) -> list[Issue]:
    """校验相对链接、锚点与导航可达性（防孤立文档）。"""
    issues: list[Issue] = []
    anchor_cache: dict[Path, set[str]] = {
        root / rel: set(info.anchors) for rel, info in docs_by_rel.items()
    }

    for file_path in files:
        rel_path = file_path.relative_to(root).as_posix()
        for link in raw_links_by_rel[rel_path]:
            issue = _validate_single_link(
                file_path,
                rel_path,
                link,
                root,
                docs_by_rel,
                anchor_cache,
            )
            if issue is not None:
                issues.append(issue)

    entry_rel = _resolve_entry_doc(root, docs_dir, docs_by_rel)
    issues.extend(_check_orphan_docs(entry_rel, docs_by_rel))
    return issues


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Markdown 文档机械校验脚本")
    parser.add_argument("--root", default=".", help="目标仓库根目录（默认当前目录）")
    parser.add_argument(
        "--docs-dir", help="文档子目录名（默认 docs；显式指定时必须存在）"
    )
    parser.add_argument(
        "--all-md",
        action="store_true",
        help="忽略 docs/ 优先规则，扫描根目录全部 Markdown 与 .claude 等 Agent 目录",
    )
    parser.add_argument(
        "--max-table-cols", type=int, default=6, help="表格最大列数（默认 6）"
    )
    parser.add_argument(
        "--max-table-width",
        type=int,
        default=140,
        help="表格单行最大可见宽度（默认 140）",
    )
    parser.add_argument(
        "--max-prose-chars",
        type=int,
        default=260,
        help="连续散文段最大字数（默认 260）",
    )
    parser.add_argument(
        "--max-line-width",
        type=int,
        default=180,
        help="多分号长行最大可见宽度（默认 180）",
    )
    parser.add_argument(
        "--max-list-width",
        type=int,
        default=300,
        help="列表或引用单行最大可见宽度（默认 300）",
    )
    parser.add_argument(
        "--max-list-prose-width",
        type=int,
        default=220,
        help="列表或引用单行剥离行内代码后的最大纯文本可见宽度（默认 220）",
    )
    parser.add_argument("--json", action="store_true", help="输出 JSON 格式报告")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(sys.argv[1:] if argv is None else argv)
    root = Path(args.root).resolve()
    if not root.is_dir():
        print(f"错误：根目录不存在: {root}", file=sys.stderr)
        return 2
    for flag_name, value in (
        ("--max-table-cols", args.max_table_cols),
        ("--max-table-width", args.max_table_width),
        ("--max-prose-chars", args.max_prose_chars),
        ("--max-line-width", args.max_line_width),
        ("--max-list-width", args.max_list_width),
        ("--max-list-prose-width", args.max_list_prose_width),
    ):
        if value <= 0:
            print(f"错误：{flag_name} 必须为正整数，当前值: {value}", file=sys.stderr)
            return 2

    docs_dir_name = args.docs_dir or "docs"
    docs_dir = (root / docs_dir_name).resolve()
    if not docs_dir.is_relative_to(root):
        print(f"错误：--docs-dir 必须位于根目录内部: {docs_dir_name}", file=sys.stderr)
        return 2

    if args.docs_dir and not docs_dir.is_dir():
        print(f"错误：--docs-dir 指定的目录不存在: {docs_dir_name}", file=sys.stderr)
        return 2

    files, discovery_issues = discover_files(root, docs_dir, args.all_md)
    if not files and not discovery_issues:
        print(f"错误：未找到任何 Markdown 文档: {root}", file=sys.stderr)
        return 2
    docs_by_rel: dict[str, DocInfo] = {}
    raw_links_by_rel: dict[str, list[Link]] = {}
    issues: list[Issue] = list(discovery_issues)

    for file_path in files:
        info, raw_links, file_issues = inspect_file(
            file_path,
            root,
            max_table_cols=args.max_table_cols,
            max_table_width=args.max_table_width,
            max_prose_chars=args.max_prose_chars,
            max_line_width=args.max_line_width,
            max_list_width=args.max_list_width,
            max_list_prose_width=args.max_list_prose_width,
        )
        docs_by_rel[info.rel_path] = info
        raw_links_by_rel[info.rel_path] = raw_links
        issues.extend(file_issues)

    issues.extend(validate_naming_and_indexes(files, root, docs_dir))
    issues.extend(
        Issue(i.rule, i.path, i.line, i.message)
        for i in _skill_lint.validate_skill_files(files, root)
    )
    issues.extend(
        validate_links_and_reachability(
            files, root, docs_dir, docs_by_rel, raw_links_by_rel
        )
    )

    issues.sort(key=lambda item: (item.path, item.line, item.rule, item.message))
    report: dict[str, Any] = {
        "root": str(root),
        "doc_count": len(files),
        "issue_count": len(issues),
        "issues": [
            {"rule": i.rule, "path": i.path, "line": i.line, "message": i.message}
            for i in issues
        ],
    }

    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print(f"扫描完成：{len(files)} 篇文档，检出 {len(issues)} 项机械问题。")
        for issue in issues:
            print(f"- [{issue.rule}] {issue.path}:{issue.line} {issue.message}")

    return 1 if issues else 0


if __name__ == "__main__":
    raise SystemExit(main())
