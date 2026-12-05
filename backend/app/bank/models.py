"""本地题库数据模型、内容规范化与 SHA-256 防重哈希计算。"""

from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

SourceOrigin = Literal["ai_verified", "tj_real_exam", "manual"]
VALID_SOURCE_ORIGINS: frozenset[str] = frozenset({"ai_verified", "tj_real_exam", "manual"})
VALID_DIFFICULTIES: frozenset[str] = frozenset({"easy", "medium", "hard"})

_DIFFICULTY_ALIASES: dict[str, str] = {
    "easy": "easy",
    "简单": "easy",
    "容易": "easy",
    "基础": "easy",
    "易": "easy",
    "medium": "medium",
    "中等": "medium",
    "中档": "medium",
    "一般": "medium",
    "中": "medium",
    "hard": "hard",
    "困难": "hard",
    "较难": "hard",
    "难题": "hard",
    "难": "hard",
}

_OPTION_PREFIX_RE = re.compile(r"^\s*(?:\(([A-Za-z])\)|([A-Za-z])[.)、．:：])\s*(.+)$", re.DOTALL)
_ANSWER_PREFIX_RE = re.compile(r"^(?:参考答案|标准答案|答案|答)\s*[:：]?\s*")
_DECIMAL_DOT_RE = re.compile(r"(?<=\d)\.(?=\d)")
_DECIMAL_PLACEHOLDER = "\x00dec_dot\x00"
# 保留数学运算符号 (+ - * / = < > ^ %)，去除空白及自然语言与格式修饰标点
_STRIP_PUNCT_AND_SPACE_RE = re.compile(
    r"[\s,.;:?!'\"()\[\]{}~`@#$&_\|\\、。，；：？！“”‘’（）【】《》·—…．]+"
)


def _coerce_clean_str(value: Any) -> str:
    """将输入值安全转换为去除首尾空白的字符串，None 转为空串。"""
    if value is None or isinstance(value, bool):
        return ""
    return str(value).strip()


def _coerce_required_str(value: Any, label: str) -> str:
    """校验必填非空字符串，严禁传入 None、布尔值或纯空白。"""
    if value is None or isinstance(value, bool):
        raise ValueError(f"{label} 不能为空")
    text = str(value).strip()
    if not text:
        raise ValueError(f"{label} 不能为空")
    return text


def normalize_bank_options(raw_options: Any) -> list[str]:
    """将多种来源的题目选项统一规范化为干净的字符串列表。"""
    if raw_options is None:
        return []
    parsed = raw_options
    if isinstance(raw_options, str):
        text = raw_options.strip()
        if not text:
            return []
        try:
            parsed = json.loads(text)
        except ValueError:
            return [line.strip() for line in text.splitlines() if line.strip()]

    if isinstance(parsed, dict):
        items: list[str] = []
        for k, v in parsed.items():
            key_str = str(k).strip().rstrip(".")
            val_str = str(v).strip()
            items.append(f"{key_str}. {val_str}" if key_str else val_str)
        return items

    if not isinstance(parsed, list):
        return []

    result: list[str] = []
    for entry in parsed:
        if isinstance(entry, dict):
            label = str(
                entry.get("label")
                or entry.get("key")
                or entry.get("option")
                or entry.get("id")
                or ""
            ).strip().rstrip(".")
            content = str(
                entry.get("text")
                or entry.get("content")
                or entry.get("value")
                or entry.get("body")
                or ""
            ).strip()
            if label and content:
                result.append(f"{label}. {content}")
            elif content or label:
                result.append(content or label)
        elif entry is not None:
            clean = str(entry).strip()
            if clean:
                result.append(clean)
    return result


def normalize_bank_tags(raw_tags: Any) -> list[str]:
    """将考点标签规范化为有序去重字符串列表。"""
    if raw_tags is None:
        return []
    parsed = raw_tags
    if isinstance(raw_tags, str):
        text = raw_tags.strip()
        if not text:
            return []
        try:
            loaded = json.loads(text)
            parsed = loaded if isinstance(loaded, list) else [text]
        except ValueError:
            parsed = [part.strip() for part in re.split(r"[,，;；、]", text) if part.strip()]
    elif not isinstance(raw_tags, list):
        return []

    tags: list[str] = []
    seen: set[str] = set()
    for item in parsed:
        clean = str(item or "").strip()
        if clean and clean not in seen:
            seen.add(clean)
            tags.append(clean)
    return tags


def _normalize_text_for_hash(text: str) -> str:
    """对文本执行全半角 NFKC 归一化、保护小数点、剔除空白与自然语言标点并小写化。"""
    nfkc = unicodedata.normalize("NFKC", text or "")
    # 统一特殊中文减号与破折号
    nfkc = nfkc.replace("−", "-").replace("—", "-").replace("–", "-")
    protected = _DECIMAL_DOT_RE.sub(_DECIMAL_PLACEHOLDER, nfkc)
    stripped = _STRIP_PUNCT_AND_SPACE_RE.sub("", protected)
    return stripped.replace(_DECIMAL_PLACEHOLDER, ".").lower()


def _normalize_option_for_hash(option_text: str) -> str:
    """剥离选项前导标号（如 A. / B、 / (C)）后再执行哈希文本归一化。"""
    text = unicodedata.normalize("NFKC", option_text or "").strip()
    matched = _OPTION_PREFIX_RE.match(text)
    if matched:
        body = matched.group(3).strip()
        if body:
            text = body
    return _normalize_text_for_hash(text)


def compute_question_content_hash(
    stem_md: str,
    options: list[str],
    answer_md: str,
) -> str:
    """对题干、选项列表与标准答案执行空白及标点归一化后计算 SHA-256 防重指纹。"""
    norm_stem = _normalize_text_for_hash(stem_md)
    norm_options = [_normalize_option_for_hash(opt) for opt in (options or []) if str(opt or "").strip()]
    raw_answer = unicodedata.normalize("NFKC", answer_md or "").strip()
    raw_answer = _ANSWER_PREFIX_RE.sub("", raw_answer)
    norm_answer = _normalize_text_for_hash(raw_answer)

    canonical_payload = json.dumps(
        {
            "stem": norm_stem,
            "options": norm_options,
            "answer": norm_answer,
        },
        ensure_ascii=False,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical_payload.encode("utf-8")).hexdigest()


class BankQuestionInput(BaseModel):
    """写入或更新本地题库的题目输入模型。"""

    model_config = ConfigDict(extra="ignore")

    stage: str
    grade: str = ""
    subject: str
    publisher_version: str = ""
    unit_tag: str = ""
    source_origin: SourceOrigin = "manual"
    exam_year: str = ""
    district: str = "天津"
    question_type: str
    difficulty: str = "medium"
    stem_md: str
    options: list[str] = Field(default_factory=list)
    answer_md: str = ""
    analysis_md: str = ""
    scoring_rubric_md: str = ""
    knowledge_tags: list[str] = Field(default_factory=list)

    @field_validator("stage", "subject", "question_type", "stem_md", mode="before")
    @classmethod
    def _validate_required(cls, value: Any, info: Any) -> str:
        return _coerce_required_str(value, str(info.field_name))

    @field_validator(
        "grade",
        "publisher_version",
        "unit_tag",
        "exam_year",
        "district",
        "answer_md",
        "analysis_md",
        "scoring_rubric_md",
        mode="before",
    )
    @classmethod
    def _normalize_optional_strs(cls, value: Any) -> str:
        return _coerce_clean_str(value)

    @field_validator("source_origin", mode="before")
    @classmethod
    def _validate_source_origin(cls, value: Any) -> str:
        text = _coerce_clean_str(value).lower() or "manual"
        if text not in VALID_SOURCE_ORIGINS:
            raise ValueError(
                f"非法的题库来源标识 source_origin='{value}'，仅支持 {sorted(VALID_SOURCE_ORIGINS)}"
            )
        return text

    @field_validator("difficulty", mode="before")
    @classmethod
    def _validate_difficulty(cls, value: Any) -> str:
        text = _coerce_clean_str(value).lower() or "medium"
        mapped = _DIFFICULTY_ALIASES.get(text)
        if mapped is None:
            raise ValueError(
                f"非法的题目难度 difficulty='{value}'，仅支持 easy、medium 或 hard"
            )
        return mapped

    @field_validator("options", mode="before")
    @classmethod
    def _validate_options(cls, value: Any) -> list[str]:
        return normalize_bank_options(value)

    @field_validator("knowledge_tags", mode="before")
    @classmethod
    def _validate_tags(cls, value: Any) -> list[str]:
        return normalize_bank_tags(value)


class BankQuestionRecord(BankQuestionInput):
    """持久化于 question_bank 表的完整题目记录模型。"""

    id: str
    content_hash: str
    used_count: int = 0
    created_at: str = ""


class BankSearchFilter(BaseModel):
    """本地题库多条件筛选与分页查询过滤器。"""

    model_config = ConfigDict(extra="ignore")

    stage: str | None = None
    grade: str | None = None
    subject: str | None = None
    publisher_version: str | None = None
    unit_tag: str | None = None
    source_origin: SourceOrigin | None = None
    exam_year: str | None = None
    district: str | None = None
    question_type: str | None = None
    difficulty: str | None = None
    keyword: str | None = None
    limit: int = 100
    offset: int = 0

    @field_validator(
        "stage",
        "grade",
        "subject",
        "publisher_version",
        "unit_tag",
        "exam_year",
        "district",
        "question_type",
        "keyword",
        mode="before",
    )
    @classmethod
    def _normalize_optional_filter(cls, value: Any) -> str | None:
        text = _coerce_clean_str(value)
        return text or None

    @field_validator("source_origin", mode="before")
    @classmethod
    def _normalize_source_filter(cls, value: Any) -> str | None:
        text = _coerce_clean_str(value).lower()
        if not text:
            return None
        if text not in VALID_SOURCE_ORIGINS:
            raise ValueError(
                f"非法的题库来源过滤值 source_origin='{value}'，仅支持 {sorted(VALID_SOURCE_ORIGINS)}"
            )
        return text

    @field_validator("difficulty", mode="before")
    @classmethod
    def _normalize_difficulty_filter(cls, value: Any) -> str | None:
        text = _coerce_clean_str(value).lower()
        if not text:
            return None
        mapped = _DIFFICULTY_ALIASES.get(text)
        if mapped is None:
            raise ValueError(f"非法的难度过滤值 difficulty='{value}'")
        return mapped

    @field_validator("limit")
    @classmethod
    def _validate_limit(cls, value: int) -> int:
        if value < 1 or value > 1000:
            raise ValueError("查询分页 limit 必须在 1 至 1000 之间")
        return value

    @field_validator("offset")
    @classmethod
    def _validate_offset(cls, value: int) -> int:
        if value < 0:
            raise ValueError("查询偏移量 offset 不能为负数")
        return value


class ImportBatchResult(BaseModel):
    """天津历年真题批量导入执行结果统计。"""

    model_config = ConfigDict(extra="ignore")

    total_parsed: int = 0
    imported_count: int = 0
    duplicate_count: int = 0
    failed_count: int = 0
    errors: list[str] = Field(default_factory=list)
    imported_ids: list[str] = Field(default_factory=list)
