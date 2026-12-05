"""知识点与重难点六大板块数据模型、异常定义与 Mermaid 语法守卫。"""

from __future__ import annotations

import re
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator

_CODE_FENCE_RE = re.compile(r"^\s*```[a-zA-Z0-9_-]*\s*\r?\n(.*?)\r?\n?\s*```\s*$", re.DOTALL)
_VALID_MERMAID_HEADER_RE = re.compile(
    r"^(?:mindmap|(?:flowchart|graph)\s+(?:TD|TB|BT|RL|LR))\s*$"
)
_DANGEROUS_MERMAID_RE = re.compile(
    r"(?is)"
    r"(?:</?\s*(?:script|foreignobject|iframe|object|embed|style|svg|html|body|head|meta|link)\b"
    r"|\bon[a-z]+\s*="
    r"|javascript\s*:"
    r"|vbscript\s*:)"
)
_SCRIPT_STYLE_BLOCK_RE = re.compile(r"(?is)<\s*(?:script|style)\b[^>]*>.*?<\s*/\s*(?:script|style)\s*>")
_BR_TAG_RE = re.compile(r"(?i)<br\s*/?>")
_ANY_HTML_TAG_RE = re.compile(
    r"</?\s*[a-zA-Z][a-zA-Z0-9_-]*(?:\s+[a-zA-Z_:][a-zA-Z0-9_.:-]*(?:\s*=\s*(?:\"[^\"]*\"|'[^']*'|[^\s<>\"']+))?)*\s*/?>"
)
_STRIP_BRACKET_CHARS_RE = re.compile(r'[\"\'`\[\]\{\}\(\)<>;\\|]+')
_MULTI_SPACE_RE = re.compile(r"\s+")
_MINDMAP_LIST_MARKER_RE = re.compile(
    r"^(?:.*\s)?(?:[0-9]+(?:\.[0-9]+)*|[A-Za-z]|[一二三四五六七八九十]+)\)$"
)


class UnitNotParsedError(RuntimeError):
    """当目标教材单元尚无已解析页面内容（parsed_pages 为空）时抛出。"""


def _coerce_str(value: Any) -> str:
    """将输入安全规范化为去除首尾空白的字符串，None 转为空串。"""
    if value is None:
        return ""
    return str(value).strip()


def _strip_mermaid_fence(raw_text: str) -> str:
    """剥离大模型输出中可能包裹 Mermaid 源码的 Markdown 代码围栏。"""
    cleaned = raw_text.strip()
    matched = _CODE_FENCE_RE.match(cleaned)
    if matched:
        return matched.group(1).strip()
    if cleaned.startswith("```"):
        lines = cleaned.splitlines()
        if lines and lines[0].lstrip().startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        return "\n".join(lines).strip()
    return cleaned


def _strip_inline_mermaid_comment(line: str) -> str:
    """仅剥离双引号之外的 Mermaid 行内 %% 注释，避免误截引号内的百分号内容。"""
    in_quotes = False
    idx = 0
    length = len(line)
    while idx < length:
        ch = line[idx]
        if in_quotes:
            if ch == "\\":
                idx += 2
                continue
            if ch == '"':
                in_quotes = False
        else:
            if ch == '"':
                in_quotes = True
            elif ch == "%" and idx + 1 < length and line[idx + 1] == "%":
                return line[:idx].rstrip()
        idx += 1
    return line.rstrip()


def _has_balanced_delimiters(line: str, *, is_mindmap: bool = False) -> bool:
    """检查单行 Mermaid 语法的双引号成对性及引号外节点定界符平衡（支持反向梯形与旗帜节点）。"""
    in_quotes = False
    stack: list[str] = []
    closing_for = {"(": ")", "[": "]", "{": "}"}
    opening_for = {")": "(", "]": "[", "}": "{"}

    idx = 0
    length = len(line)
    while idx < length:
        ch = line[idx]
        # 仅在双引号字符串内部将反斜杠视为转义符，避免误伤 A[\梯形\] 等引号外节点语法
        if in_quotes:
            if ch == "\\":
                idx += 2
                continue
            if ch == '"':
                in_quotes = False
            idx += 1
            continue

        if ch == '"':
            in_quotes = True
        elif ch in closing_for:
            stack.append(ch)
        elif not is_mindmap and not stack and ch == ">" and idx > 0 and (
            line[idx - 1].isalnum() or line[idx - 1] == "_"
        ):
            # 支持 flowchart/graph 非对称旗帜节点语法：id>文本]
            stack.append("flag")
        elif ch in opening_for:
            if ch == "]" and stack and stack[-1] == "flag":
                stack.pop()
            elif not stack:
                # mindmap 纯文本缩进条目允许类似 "1) 概念" / "a) 说明" 的单侧列表序号右括号
                if is_mindmap and ch == ")" and _MINDMAP_LIST_MARKER_RE.match(line[: idx + 1]):
                    idx += 1
                    continue
                return False
            elif stack[-1] != opening_for[ch]:
                return False
            else:
                stack.pop()
        idx += 1

    return not in_quotes and not stack


def _sanitize_node_label(raw_label: str) -> str:
    """清洗回退节点显示文本，剥离标签和所有 Mermaid 元字符以防二次语法破坏。"""
    without_blocks = _SCRIPT_STYLE_BLOCK_RE.sub(" ", raw_label)
    without_tags = _ANY_HTML_TAG_RE.sub(" ", without_blocks)
    cleaned = _STRIP_BRACKET_CHARS_RE.sub(" ", without_tags)
    cleaned = _MULTI_SPACE_RE.sub(" ", cleaned).strip(" -:>.,")
    if len(cleaned) > 48:
        cleaned = cleaned[:45].rstrip() + "..."
    return cleaned


def _build_safe_fallback_flowchart(raw_text: str, fallback_title: str = "核心知识脉络") -> str:
    """当 Mermaid 源码非法或含破坏语法载荷时，构造百分百安全的 flowchart TD 回退树。"""
    without_blocks = _SCRIPT_STYLE_BLOCK_RE.sub("\n", raw_text)
    candidates: list[str] = []
    seen: set[str] = set()
    ignored_tokens = {"mindmap", "flowchart", "graph", "td", "lr", "tb", "bt", "rl"}

    for raw_line in without_blocks.splitlines():
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("%%"):
            continue
        label = _sanitize_node_label(stripped)
        if not label or label.lower() in ignored_tokens:
            continue
        if label not in seen:
            seen.add(label)
            candidates.append(label)
        if len(candidates) >= 8:
            break

    if not candidates:
        safe_title = _sanitize_node_label(fallback_title) or "核心知识脉络"
        return f'flowchart TD\n    root["{safe_title}"]'

    if len(candidates) == 1:
        return f'flowchart TD\n    root["{candidates[0]}"]'

    lines = ["flowchart TD", f'    root["{candidates[0]}"]']
    for idx, label in enumerate(candidates[1:], start=1):
        node_id = f"n{idx}"
        lines.append(f'    {node_id}["{label}"]')
        lines.append(f"    root --> {node_id}")
    return "\n".join(lines)


def guard_mermaid_syntax(raw_mermaid: Any, fallback_title: str = "核心知识脉络") -> str:
    """校验 Mermaid 知识脉络源码合法性；遇非法头、破坏性标签或语法残缺时自动回退为安全 flowchart TD。"""
    text = _strip_mermaid_fence(_coerce_str(raw_mermaid))
    if not text:
        return _build_safe_fallback_flowchart("", fallback_title)

    if _DANGEROUS_MERMAID_RE.search(text):
        return _build_safe_fallback_flowchart(text, fallback_title)

    # 放行合法换行 <br>/<br/> 后，拦截其余一切可能破坏渲染或注入的 HTML/XML 标签
    text_without_br = _BR_TAG_RE.sub(" ", text)
    if _ANY_HTML_TAG_RE.search(text_without_br):
        return _build_safe_fallback_flowchart(text, fallback_title)

    lines = text.splitlines()
    header_idx: int | None = None
    in_init_directive = False
    for idx, line in enumerate(lines):
        stripped = line.strip()
        if not stripped:
            continue
        if in_init_directive:
            if "}%%" in stripped:
                in_init_directive = False
            continue
        if stripped.startswith("%%{") and "}%%" not in stripped:
            in_init_directive = True
            continue
        if stripped.startswith("%%"):
            continue
        header_idx = idx
        break

    if header_idx is None:
        return _build_safe_fallback_flowchart(text, fallback_title)

    header_line = lines[header_idx].strip()
    if not _VALID_MERMAID_HEADER_RE.match(header_line):
        return _build_safe_fallback_flowchart(text, fallback_title)

    body_lines = [
        line for line in lines[header_idx + 1 :] if line.strip() and not line.strip().startswith("%%")
    ]
    if not body_lines:
        return _build_safe_fallback_flowchart(text, fallback_title)

    is_mindmap = header_line == "mindmap"
    for body_line in body_lines:
        code_part = _strip_inline_mermaid_comment(body_line)
        if not code_part:
            continue
        if not _has_balanced_delimiters(code_part, is_mindmap=is_mindmap):
            return _build_safe_fallback_flowchart(text, fallback_title)

    return text


class KnowledgePointItem(BaseModel):
    """核心知识点条目模型（含教材页码锚点）。"""

    model_config = ConfigDict(extra="ignore")

    title: str
    summary: str = ""
    detail_md: str = ""
    page_refs: list[int] = Field(default_factory=list)

    @field_validator("title", mode="before")
    @classmethod
    def _validate_title(cls, value: Any) -> str:
        text = _coerce_str(value)
        if not text:
            raise ValueError("核心知识点标题 title 不能为空")
        return text

    @field_validator("summary", "detail_md", mode="before")
    @classmethod
    def _normalize_text_fields(cls, value: Any) -> str:
        return _coerce_str(value)

    @field_validator("page_refs", mode="before")
    @classmethod
    def _normalize_page_refs(cls, value: Any) -> list[int]:
        if value is None:
            return []
        if isinstance(value, (int, str)):
            items = [value]
        elif isinstance(value, (list, tuple, set)):
            items = list(value)
        else:
            return []

        normalized: list[int] = []
        seen: set[int] = set()
        for item in items:
            if isinstance(item, bool):
                continue
            try:
                page_no = int(str(item).strip())
            except (TypeError, ValueError):
                continue
            if page_no >= 1 and page_no not in seen:
                seen.add(page_no)
                normalized.append(page_no)
        return normalized


class WorkedExampleItem(BaseModel):
    """典型例题精讲条目模型（含题干、思路点拨、规范解答与变式训练）。"""

    model_config = ConfigDict(extra="ignore")

    title: str
    problem_md: str
    hint_md: str = ""
    solution_md: str = ""
    variation_md: str = ""

    @field_validator("title", "problem_md", mode="before")
    @classmethod
    def _validate_required_fields(cls, value: Any) -> str:
        text = _coerce_str(value)
        if not text:
            raise ValueError("典型例题的标题与题干不能为空")
        return text

    @field_validator("hint_md", "solution_md", "variation_md", mode="before")
    @classmethod
    def _normalize_optional_fields(cls, value: Any) -> str:
        return _coerce_str(value)


def _normalize_dict_items_list(value: Any, *, allow_single_str: bool = False) -> list[dict[str, Any]]:
    """将结构化板块输入统一规范化为字典列表（兼容纯文本条目自动包装）。"""
    if value is None:
        return []
    if allow_single_str and isinstance(value, str):
        text = value.strip()
        return [{"title": text, "description": text}] if text else []
    if not isinstance(value, list):
        raise ValueError("结构化板块内容必须为列表结构")
    normalized: list[dict[str, Any]] = []
    for item in value:
        if isinstance(item, dict):
            normalized.append(dict(item))
        elif isinstance(item, str):
            text = item.strip()
            if text:
                normalized.append({"title": text, "description": text})
        else:
            raise ValueError("列表条目必须为字典或非空文本")
    return normalized


def _normalize_exam_tips_list(value: Any) -> list[str]:
    """将天津考情提示统一规范化为非空字符串列表。"""
    if value is None:
        return []
    if isinstance(value, str):
        text = value.strip()
        return [text] if text else []
    if not isinstance(value, list):
        raise ValueError("天津考情提示板块必须为字符串列表")

    tips: list[str] = []
    for item in value:
        if isinstance(item, str):
            text = item.strip()
            if text:
                tips.append(text)
        elif isinstance(item, dict):
            raw_text = (
                item.get("tip")
                or item.get("content")
                or item.get("title")
                or item.get("description")
                or ""
            )
            text = _coerce_str(raw_text)
            if text:
                tips.append(text)
    return tips


class KnowledgeSections(BaseModel):
    """知识点与重难点讲义六大标准结构化板块模型。"""

    model_config = ConfigDict(extra="ignore")

    mindmap_mermaid: str
    core_points: list[KnowledgePointItem] = Field(default_factory=list)
    key_difficulties: list[dict[str, Any]] = Field(default_factory=list)
    common_pitfalls: list[dict[str, Any]] = Field(default_factory=list)
    worked_examples: list[WorkedExampleItem] = Field(default_factory=list)
    tianjin_exam_tips: list[str] = Field(default_factory=list)

    @field_validator("mindmap_mermaid", mode="before")
    @classmethod
    def _guard_mindmap(cls, value: Any) -> str:
        return guard_mermaid_syntax(value)

    @field_validator("core_points", "worked_examples", mode="before")
    @classmethod
    def _ensure_list_input(cls, value: Any) -> list[Any]:
        if value is None:
            return []
        if not isinstance(value, list):
            raise ValueError("板块内容必须为列表结构")
        return value

    @field_validator("key_difficulties", "common_pitfalls", mode="before")
    @classmethod
    def _normalize_dict_items(cls, value: Any) -> list[dict[str, Any]]:
        return _normalize_dict_items_list(value)

    @field_validator("tianjin_exam_tips", mode="before")
    @classmethod
    def _normalize_exam_tips(cls, value: Any) -> list[str]:
        return _normalize_exam_tips_list(value)


class TopicReviewSections(BaseModel):
    """跨单元/跨册期中期末总复习专题讲义六大结构化板块模型。"""

    model_config = ConfigDict(extra="ignore")

    mindmap_mermaid: str
    cross_unit_themes: list[dict[str, Any]] = Field(default_factory=list)
    key_connections: list[dict[str, Any]] = Field(default_factory=list)
    high_freq_pitfalls: list[dict[str, Any]] = Field(default_factory=list)
    exam_sprint_strategy: list[dict[str, Any]] = Field(default_factory=list)
    tianjin_exam_tips: list[str] = Field(default_factory=list)

    @field_validator("mindmap_mermaid", mode="before")
    @classmethod
    def _guard_mindmap(cls, value: Any) -> str:
        return guard_mermaid_syntax(value, fallback_title="跨单元专题知识网络")

    @field_validator(
        "cross_unit_themes",
        "key_connections",
        "high_freq_pitfalls",
        "exam_sprint_strategy",
        mode="before",
    )
    @classmethod
    def _normalize_topic_dict_items(cls, value: Any) -> list[dict[str, Any]]:
        return _normalize_dict_items_list(value, allow_single_str=True)

    @field_validator("tianjin_exam_tips", mode="before")
    @classmethod
    def _normalize_exam_tips(cls, value: Any) -> list[str]:
        return _normalize_exam_tips_list(value)
