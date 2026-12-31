"""SKILL.md frontmatter 契约与同仓兄弟技能触发词重叠静态校验（仅依赖 Python 3 标准库）。"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

SKILL_NAME_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
TOP_KEY_RE = re.compile(r"^([A-Za-z_][\w-]*)\s*:\s*(.*)$")
NESTED_YAML_RE = re.compile(r"^(?:[A-Za-z_][\w-]*\s*:|-\s+)")
SENTENCE_SPLIT_RE = re.compile(r"[.!?。！？;；\n]+")
NEGATIVE_CLAUSE_RE = re.compile(
    r"^(?:(?:do\s+not|don't|never|avoid)\s+(?:use|trigger|invoke)\b"
    r"|not\s+(?:for|intended\s+for)\b"
    r"|skip\s+(?:for|when)\b"
    r"|(?:禁止|不要|勿|不)(?:用于|触发|使用))",
    re.IGNORECASE,
)
EN_TOKEN_RE = re.compile(r"[a-z0-9]+")
ZH_SEQ_RE = re.compile(r"[\u4e00-\u9fff]{2,}")

MAX_DESCRIPTION_CHARS = 1024
MIN_SHARED_TOKENS = 4
MAX_JACCARD_OVERLAP = 0.45
MAX_CONTAINMENT_OVERLAP = 0.60

EN_STOPWORDS = frozenset(
    {
        "a",
        "after",
        "agent",
        "agents",
        "all",
        "also",
        "an",
        "and",
        "any",
        "are",
        "as",
        "at",
        "be",
        "before",
        "build",
        "by",
        "can",
        "do",
        "does",
        "for",
        "from",
        "if",
        "in",
        "instead",
        "into",
        "is",
        "it",
        "its",
        "more",
        "must",
        "no",
        "not",
        "of",
        "on",
        "only",
        "or",
        "our",
        "run",
        "should",
        "skill",
        "skills",
        "so",
        "task",
        "tasks",
        "than",
        "that",
        "the",
        "this",
        "to",
        "use",
        "using",
        "when",
        "will",
        "with",
        "without",
        "your",
    }
)


@dataclass(frozen=True)
class SkillIssue:
    rule: str
    path: str
    line: int
    message: str


@dataclass(frozen=True)
class _ParsedSkill:
    rel_path: str
    name: str
    description: str
    desc_line: int
    model_invocable: bool
    tokens: frozenset[str]


def _unquote(value: str) -> str:
    if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
        inner = value[1:-1]
        if value[0] == '"':
            return inner.replace('\\"', '"').replace("\\n", "\n").replace("\\\\", "\\")
        return inner.replace("''", "'")
    return value


def _fold_block(block_lines: list[str], literal: bool) -> str:
    non_empty = [line for line in block_lines if line.strip()]
    if not non_empty:
        return ""
    indent = min(len(line) - len(line.lstrip(" ")) for line in non_empty)
    stripped = [line[indent:] if len(line) >= indent else "" for line in block_lines]
    if literal:
        return "\n".join(stripped).strip()
    paragraphs: list[str] = []
    cur: list[str] = []
    for line in stripped:
        if not line.strip():
            if cur:
                paragraphs.append(" ".join(cur))
                cur = []
        else:
            cur.append(line.strip())
    if cur:
        paragraphs.append(" ".join(cur))
    return "\n".join(paragraphs).strip()


def _parse_frontmatter(
    lines: list[str],
) -> tuple[dict[str, tuple[int, str]] | None, str | None]:
    """解析文件头 YAML frontmatter 顶层标量键值，返回 (映射, 错误说明)。"""
    if not lines or lines[0].rstrip() != "---":
        return (
            None,
            "SKILL.md 顶部缺少 YAML frontmatter（须以 '---' 起始并包含 name 与 description）",
        )

    end_idx = None
    for idx in range(1, len(lines)):
        if lines[idx].rstrip() in ("---", "..."):
            end_idx = idx
            break
    if end_idx is None:
        return None, "SKILL.md 的 YAML frontmatter 未闭合（缺少结束 '---'）"

    fields: dict[str, tuple[int, str]] = {}
    idx = 1
    while idx < end_idx:
        raw = lines[idx]
        stripped = raw.strip()
        if not stripped or stripped.startswith("#"):
            idx += 1
            continue
        if raw[0] in (" ", "\t"):
            idx += 1
            continue
        match = TOP_KEY_RE.match(raw)
        if not match:
            return None, f"YAML frontmatter 第 {idx + 1} 行格式非法: '{stripped}'"
        key, raw_val = match.group(1), match.group(2).strip()
        line_no = idx + 1
        idx += 1

        if raw_val in (">", ">-", ">+", "|", "|-", "|+"):
            block: list[str] = []
            while idx < end_idx and (
                not lines[idx].strip() or lines[idx][0] in (" ", "\t")
            ):
                block.append(lines[idx])
                idx += 1
            fields[key] = (line_no, _fold_block(block, literal=raw_val.startswith("|")))
            continue

        if raw_val == "":
            nested: list[str] = []
            while idx < end_idx and (
                not lines[idx].strip() or lines[idx][0] in (" ", "\t")
            ):
                nested.append(lines[idx])
                idx += 1
            first_non_empty = next((ln.strip() for ln in nested if ln.strip()), "")
            if first_non_empty and not NESTED_YAML_RE.match(first_non_empty):
                fields[key] = (line_no, _fold_block(nested, literal=False))
            else:
                fields[key] = (line_no, "")
            continue

        cont_lines = [raw_val]
        while idx < end_idx and lines[idx][:1] in (" ", "\t") and lines[idx].strip():
            cont_lines.append(lines[idx].strip())
            idx += 1
        joined = " ".join(cont_lines)
        fields[key] = (line_no, _unquote(joined).strip())

    return fields, None


def _normalize_en_token(token: str) -> str:
    if len(token) > 4 and token.endswith("ies"):
        return token[:-3] + "y"
    if len(token) > 3 and token.endswith("s") and not token.endswith("ss"):
        return token[:-1]
    return token


def extract_trigger_tokens(description: str) -> frozenset[str]:
    """提取 description 中正向触发意图词元，跳过显式负向排除子句。"""
    tokens: set[str] = set()
    for clause in SENTENCE_SPLIT_RE.split(description):
        cleaned = clause.strip()
        if not cleaned or NEGATIVE_CLAUSE_RE.match(cleaned):
            continue
        for raw in EN_TOKEN_RE.findall(cleaned.lower()):
            norm = _normalize_en_token(raw)
            if len(norm) >= 2 and norm not in EN_STOPWORDS and not norm.isdigit():
                tokens.add(norm)
        for seq in ZH_SEQ_RE.findall(cleaned):
            for i in range(len(seq) - 1):
                tokens.add(seq[i : i + 2])
    return frozenset(tokens)


def validate_skill_files(files: list[Path], root: Path) -> list[SkillIssue]:
    """校验全部 SKILL.md 的 frontmatter 契约与同仓自动触发技能词表重叠度。"""
    issues: list[SkillIssue] = []
    parsed_skills: list[_ParsedSkill] = []

    for file_path in sorted(files):
        if file_path.name != "SKILL.md":
            continue
        rel_path = file_path.relative_to(root).as_posix()
        try:
            lines = file_path.read_text(encoding="utf-8-sig").splitlines()
        except UnicodeDecodeError:
            continue

        fields, err = _parse_frontmatter(lines)
        if err is not None or fields is None:
            issues.append(
                SkillIssue("skill-frontmatter", rel_path, 1, err or "frontmatter 非法")
            )
            continue

        ok = True
        name_entry = fields.get("name")
        name_line, name_val = name_entry if name_entry else (1, "")
        if not name_val:
            issues.append(
                SkillIssue(
                    "skill-frontmatter",
                    rel_path,
                    name_line,
                    "SKILL.md frontmatter 缺少必填字段 'name'",
                )
            )
            ok = False
        else:
            if not SKILL_NAME_RE.match(name_val):
                issues.append(
                    SkillIssue(
                        "skill-name-format",
                        rel_path,
                        name_line,
                        f"技能名 '{name_val}' 不符合小写字母/数字/连字符（kebab-case）规范",
                    )
                )
                ok = False
            parent_name = file_path.parent.name
            if file_path.parent != root and name_val != parent_name:
                issues.append(
                    SkillIssue(
                        "skill-name-mismatch",
                        rel_path,
                        name_line,
                        f"技能名 '{name_val}' 与所在目录名 '{parent_name}' 不一致",
                    )
                )
                ok = False

        desc_entry = fields.get("description")
        desc_line, desc_val = desc_entry if desc_entry else (1, "")
        if not desc_val:
            issues.append(
                SkillIssue(
                    "skill-frontmatter",
                    rel_path,
                    desc_line,
                    "SKILL.md frontmatter 缺少必填字段 'description'",
                )
            )
            ok = False
        elif len(desc_val) > MAX_DESCRIPTION_CHARS:
            issues.append(
                SkillIssue(
                    "skill-description-too-long",
                    rel_path,
                    desc_line,
                    f"SKILL.md 的 description 长度为 {len(desc_val)} 字符（上限 {MAX_DESCRIPTION_CHARS}），请精简触发摘要并将细节留在正文",
                )
            )
            ok = False

        model_invocable = True
        if "disable-model-invocation" in fields:
            flag_line, flag_val = fields["disable-model-invocation"]
            if flag_val == "true":
                model_invocable = False
            elif flag_val != "false":
                issues.append(
                    SkillIssue(
                        "skill-frontmatter",
                        rel_path,
                        flag_line,
                        f"disable-model-invocation 须为布尔值 true 或 false，当前为 '{flag_val}'",
                    )
                )
                ok = False

        if ok:
            parsed_skills.append(
                _ParsedSkill(
                    rel_path=rel_path,
                    name=name_val,
                    description=desc_val,
                    desc_line=desc_line,
                    model_invocable=model_invocable,
                    tokens=extract_trigger_tokens(desc_val),
                )
            )

    auto_skills = [s for s in parsed_skills if s.model_invocable and s.tokens]
    for i, first in enumerate(auto_skills):
        for second in auto_skills[i + 1 :]:
            shared = first.tokens & second.tokens
            if len(shared) < MIN_SHARED_TOKENS:
                continue
            union_size = len(first.tokens | second.tokens)
            min_size = min(len(first.tokens), len(second.tokens))
            jaccard = len(shared) / union_size
            containment = len(shared) / min_size
            if jaccard >= MAX_JACCARD_OVERLAP or containment >= MAX_CONTAINMENT_OVERLAP:
                sample = ", ".join(sorted(shared)[:6])
                issues.append(
                    SkillIssue(
                        "skill-trigger-overlap",
                        second.rel_path,
                        second.desc_line,
                        f"自动触发技能 '{second.name}' 与 '{first.name}' 的 description 触发词高度重叠"
                        f"（共享 {len(shared)} 词: {sample}; Jaccard={jaccard:.2f}, Overlap={containment:.2f}），"
                        "请收窄触发边界、补充负向排除或将低频高危技能设为 disable-model-invocation: true",
                    )
                )

    return issues
