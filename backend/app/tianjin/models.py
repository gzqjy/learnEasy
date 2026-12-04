"""天津教材版本映射与试卷蓝图 Pydantic v2 数据模型与刚性分值校验。"""

from __future__ import annotations

import math
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

Stage = Literal["primary", "junior", "senior"]
ExamType = Literal["unit", "monthly", "midterm", "final"]

_REQUIRED_DIFFICULTY_KEYS: frozenset[str] = frozenset({"easy", "medium", "hard"})
_SCORE_TOLERANCE: float = 1e-6


def _normalize_text(value: object) -> str:
    """将输入值规范化为去除首尾空白的字符串，None 转为空字符串。"""
    if value is None:
        return ""
    return str(value).strip()


class TextbookVersionEntry(BaseModel):
    """天津学段-年级-学期-学科教材版本映射条目。"""

    model_config = ConfigDict(extra="ignore")

    stage: Stage
    grade: str
    term: str
    subject: str
    publisher_version: str
    edition_year: str = ""
    zxx_tag_keywords: list[str] = Field(default_factory=list)
    district: str = "default"
    notes: str = ""

    @field_validator("grade", "term", "subject", "publisher_version", mode="before")
    @classmethod
    def _validate_required_text(cls, value: object) -> str:
        text = _normalize_text(value)
        if not text:
            raise ValueError("教材版本映射条目中年级、学期、学科与出版版本均不能为空")
        return text

    @field_validator("edition_year", "notes", mode="before")
    @classmethod
    def _normalize_optional_text(cls, value: object) -> str:
        return _normalize_text(value)

    @field_validator("district", mode="before")
    @classmethod
    def _normalize_district(cls, value: object) -> str:
        return _normalize_text(value) or "default"

    @field_validator("zxx_tag_keywords", mode="before")
    @classmethod
    def _normalize_keywords(cls, value: object) -> list[str]:
        if value is None:
            return []
        if not isinstance(value, list):
            raise ValueError("zxx_tag_keywords 必须为字符串列表")
        seen: set[str] = set()
        result: list[str] = []
        for item in value:
            kw = _normalize_text(item)
            if kw and kw not in seen:
                seen.add(kw)
                result.append(kw)
        return result


class BlueprintSection(BaseModel):
    """试卷蓝图大题配置，支持普通小题、不定分值主观题组及共享材料/听力脚本题组。"""

    model_config = ConfigDict(extra="ignore")

    title: str
    question_type: str
    count: int
    score_per_question: float | None = None
    section_total_score: float | None = None
    is_grouped: bool = False
    is_listening: bool = False
    sub_question_count_per_group: int = 1
    instructions: str = ""

    @field_validator("title", "question_type", mode="before")
    @classmethod
    def _validate_non_empty_text(cls, value: object) -> str:
        text = _normalize_text(value)
        if not text:
            raise ValueError("大题标题 title 与题型 question_type 不能为空")
        return text

    @field_validator("instructions", mode="before")
    @classmethod
    def _normalize_instructions(cls, value: object) -> str:
        return _normalize_text(value)

    @field_validator("count")
    @classmethod
    def _validate_count(cls, value: int) -> int:
        if value <= 0:
            raise ValueError(f"大题题目/题组数量 count 必须大于 0，当前为 {value}")
        return value

    @field_validator("sub_question_count_per_group")
    @classmethod
    def _validate_sub_count(cls, value: int) -> int:
        if value < 1:
            raise ValueError(f"每组子题数量 sub_question_count_per_group 必须大于等于 1，当前为 {value}")
        return value

    @field_validator("score_per_question")
    @classmethod
    def _validate_score_per_question(cls, value: float | None) -> float | None:
        if value is None:
            return None
        numeric = float(value)
        if not math.isfinite(numeric) or numeric <= 0:
            raise ValueError(f"单题分值 score_per_question 必须为大于 0 的有限数值，当前为 {value}")
        return numeric

    @field_validator("section_total_score")
    @classmethod
    def _validate_section_total_score(cls, value: float | None) -> float | None:
        if value is None:
            return None
        numeric = float(value)
        if not math.isfinite(numeric) or numeric <= 0:
            raise ValueError(f"大题总分 section_total_score 必须为大于 0 的有限数值，当前为 {value}")
        return numeric

    @model_validator(mode="after")
    def _validate_score_consistency(self) -> BlueprintSection:
        if self.score_per_question is None and self.section_total_score is None:
            raise ValueError(
                f"大题 '{self.title}' 必须指定 score_per_question 或 section_total_score 之一"
            )
        if self.score_per_question is not None and self.section_total_score is not None:
            expected = float(self.count) * float(self.score_per_question)
            if abs(expected - float(self.section_total_score)) > _SCORE_TOLERANCE:
                raise ValueError(
                    f"大题 '{self.title}' 分值配置冲突：count * score_per_question ({expected}) "
                    f"与 section_total_score ({self.section_total_score}) 不一致"
                )
        return self

    @property
    def effective_total_score(self) -> float:
        """计算大题有效总分：显式提供 section_total_score 时取其值，否则按 count * score_per_question 计算。"""
        if self.section_total_score is not None:
            return float(self.section_total_score)
        assert self.score_per_question is not None
        return float(self.count) * float(self.score_per_question)


class ExamBlueprint(BaseModel):
    """天津各科标准及自定义试卷蓝图模型，强校验总分一致性与难度分布。"""

    model_config = ConfigDict(extra="ignore")

    id: str
    name: str
    stage: Stage
    subject: str
    exam_type: ExamType
    total_score: float
    duration_minutes: int
    difficulty_ratio: dict[str, float]
    sections: list[BlueprintSection]
    is_custom: bool = False
    base_blueprint_key: str | None = None

    @field_validator("id", "name", "subject", mode="before")
    @classmethod
    def _validate_required_str(cls, value: object) -> str:
        text = _normalize_text(value)
        if not text:
            raise ValueError("试卷蓝图 id、name 与 subject 均不能为空")
        return text

    @field_validator("base_blueprint_key", mode="before")
    @classmethod
    def _normalize_base_key(cls, value: object) -> str | None:
        text = _normalize_text(value)
        return text or None

    @field_validator("total_score")
    @classmethod
    def _validate_total_score(cls, value: float) -> float:
        numeric = float(value)
        if not math.isfinite(numeric) or numeric <= 0:
            raise ValueError(f"试卷总分 total_score 必须为大于 0 的有限数值，当前为 {value}")
        return numeric

    @field_validator("duration_minutes")
    @classmethod
    def _validate_duration(cls, value: int) -> int:
        if value <= 0:
            raise ValueError(f"考试时长 duration_minutes 必须大于 0，当前为 {value}")
        return value

    @field_validator("difficulty_ratio")
    @classmethod
    def _validate_difficulty_ratio(cls, value: dict[str, float]) -> dict[str, float]:
        if set(value.keys()) != _REQUIRED_DIFFICULTY_KEYS:
            raise ValueError(
                "难度比例 difficulty_ratio 必须且仅包含 easy、medium、hard 三个键"
            )
        normalized: dict[str, float] = {}
        for key in ("easy", "medium", "hard"):
            ratio = float(value[key])
            if not math.isfinite(ratio) or ratio < 0:
                raise ValueError(f"难度比例 '{key}' 不能为负数或非有限数值，当前为 {ratio}")
            normalized[key] = ratio
        ratio_sum = sum(normalized.values())
        if abs(ratio_sum - 1.0) > _SCORE_TOLERANCE:
            raise ValueError(
                f"难度比例 easy + medium + hard 之和必须约等于 1.0（容差 1e-6），当前为 {ratio_sum}"
            )
        return normalized

    @field_validator("sections")
    @classmethod
    def _validate_sections_non_empty(cls, value: list[BlueprintSection]) -> list[BlueprintSection]:
        if not value:
            raise ValueError("试卷蓝图必须至少包含一个大题配置 section")
        return value

    @model_validator(mode="after")
    def _validate_total_score_matches_sections(self) -> ExamBlueprint:
        sections_sum = sum(sec.effective_total_score for sec in self.sections)
        if abs(sections_sum - float(self.total_score)) > _SCORE_TOLERANCE:
            raise ValueError(
                f"蓝图 '{self.id}' 各大题分值之和 ({sections_sum}) 与试卷总分 ({self.total_score}) 不一致"
            )
        return self
