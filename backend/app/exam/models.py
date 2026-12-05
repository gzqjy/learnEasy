"""试卷范围规划、跨册防超纲与双向细目表的数据模型、异常定义及共用数据库查询助手。"""

from __future__ import annotations

import json
import math
import re
import sqlite3
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.db.connection import DatabaseManager
from app.diagram import DiagramManager, SVGSanitizationError
from app.tianjin import ExamBlueprint

ExamType = Literal["unit", "monthly", "midterm", "final"]
Difficulty = Literal["easy", "medium", "hard"]

VALID_STAGES: frozenset[str] = frozenset({"primary", "junior", "senior"})
VALID_EXAM_TYPES: frozenset[str] = frozenset({"unit", "monthly", "midterm", "final"})
VALID_DIFFICULTIES: frozenset[str] = frozenset({"easy", "medium", "hard"})
SCORE_TOLERANCE: float = 1e-6


class SpecValidationError(ValueError):
    """当双向细目表未通过总分、大题结构或单元覆盖等刚性校验时抛出的异常。"""


def _coerce_non_empty_text(value: Any, field_label: str) -> str:
    """将输入值转换为去除首尾空白的非空字符串，禁止 bool 或空值。"""
    if value is None or isinstance(value, bool):
        raise ValueError(f"{field_label} 不能为空")
    text = str(value).strip()
    if not text:
        raise ValueError(f"{field_label} 不能为空")
    return text


def coerce_bool_value(value: Any) -> bool:
    """将模型输出中的多种布尔表示规范化为标准 bool（兼容字符串 'false'/'0'/'no'）。"""
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    if isinstance(value, str):
        return value.strip().lower() in {"true", "1", "yes", "是"}
    return False


_coerce_bool_value = coerce_bool_value


def extract_first_present_str(
    mapping: dict[str, Any],
    keys: tuple[str, ...] | list[str],
    default: str = "",
) -> str:
    """按优先级提取字典中首个非 None 且非纯空白的字段字符串（严格保留数值 0 / 0.0）。"""
    for key in keys:
        if key not in mapping:
            continue
        val = mapping[key]
        if val is None or isinstance(val, bool):
            continue
        text = str(val).strip()
        if text:
            return text
    return default


class ScopePreflightReport(BaseModel):
    """组卷范围前置校验与缺失解析/知识点盘点报告模型。"""

    model_config = ConfigDict(extra="ignore")

    valid: bool
    stage: str
    subject: str
    selected_units: list[dict[str, Any]] = Field(default_factory=list)
    source_textbook_ids: list[str] = Field(default_factory=list)
    forbidden_future_topics: list[str] = Field(default_factory=list)
    missing_text_pages: int = 0
    missing_vlm_pages: int = 0
    missing_knowledge_unit_ids: list[str] = Field(default_factory=list)
    estimated_steps: int = 0
    needs_preparation: bool = False


class SpecTableItem(BaseModel):
    """双向细目表单条记录（对应一道独立小题或一个共享材料/听力题组）。"""

    model_config = ConfigDict(extra="ignore")

    item_no: str
    section_index: int
    section_title: str
    question_type: str
    is_grouped: bool = False
    is_listening: bool = False
    sub_question_count: int = 1
    score: float
    difficulty: Difficulty
    textbook_id: str
    unit_id: str
    knowledge_point: str
    ability_level: str = "理解应用"
    allow_figure: bool = False

    @field_validator("item_no", mode="before")
    @classmethod
    def _validate_item_no(cls, value: Any) -> str:
        return _coerce_non_empty_text(value, "题号 item_no")

    @field_validator("section_index", mode="before")
    @classmethod
    def _validate_section_index(cls, value: Any) -> int:
        if isinstance(value, bool):
            raise ValueError("大题索引 section_index 不能为布尔值")
        try:
            idx = int(value)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"大题索引 section_index 必须为整数: {value!r}") from exc
        if idx < 0:
            raise ValueError(f"大题索引 section_index 不能为负数，当前为 {idx}")
        return idx

    @field_validator("section_title", "question_type", "textbook_id", "unit_id", "knowledge_point", mode="before")
    @classmethod
    def _validate_required_strings(cls, value: Any, info: Any) -> str:
        return _coerce_non_empty_text(value, str(info.field_name))

    @field_validator("is_grouped", "is_listening", "allow_figure", mode="before")
    @classmethod
    def _validate_flags(cls, value: Any) -> bool:
        return _coerce_bool_value(value)

    @field_validator("sub_question_count", mode="before")
    @classmethod
    def _validate_sub_question_count(cls, value: Any) -> int:
        if value is None or value == "":
            return 1
        if isinstance(value, bool):
            raise ValueError("子题数量 sub_question_count 不能为布尔值")
        try:
            count = int(value)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"子题数量 sub_question_count 必须为整数: {value!r}") from exc
        if count < 1:
            raise ValueError(f"子题数量 sub_question_count 必须大于等于 1，当前为 {count}")
        return count

    @field_validator("score", mode="before")
    @classmethod
    def _validate_score(cls, value: Any) -> float:
        if isinstance(value, bool):
            raise ValueError("分值 score 不能为布尔值")
        try:
            numeric = float(value)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"分值 score 必须为数字: {value!r}") from exc
        if not math.isfinite(numeric) or numeric <= 0.0:
            raise ValueError(f"分值 score 必须为大于 0 的有限数值，当前为 {numeric}")
        return numeric

    @field_validator("difficulty", mode="before")
    @classmethod
    def _validate_difficulty(cls, value: Any) -> str:
        text = _coerce_non_empty_text(value, "难度 difficulty").lower()
        if text not in VALID_DIFFICULTIES:
            raise ValueError(
                f"难度 difficulty 仅允许 easy、medium 或 hard，当前为: {value!r}"
            )
        return text

    @field_validator("ability_level", mode="before")
    @classmethod
    def _normalize_ability_level(cls, value: Any) -> str:
        if value is None:
            return "理解应用"
        text = str(value).strip()
        return text or "理解应用"


class BankMixOptions(BaseModel):
    """题库混排抽题、历史防重与天津真题风格样本注入配置模型。"""

    model_config = ConfigDict(extra="ignore")

    bank_mix_ratio: float = 0.0
    prefer_real_exam: bool = True
    avoid_history_duplicates: bool = True
    inject_style_samples: bool = True
    max_style_samples: int = 3
    exclude_bank_ids: list[str] = Field(default_factory=list)

    @field_validator("bank_mix_ratio", mode="before")
    @classmethod
    def _validate_bank_mix_ratio(cls, value: Any) -> float:
        if isinstance(value, bool):
            raise ValueError("题库混排比例 bank_mix_ratio 不能为布尔值")
        try:
            numeric = float(value)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"题库混排比例 bank_mix_ratio 必须为数字: {value!r}") from exc
        if not math.isfinite(numeric) or numeric < 0.0 or numeric > 1.0:
            raise ValueError(
                f"题库混排比例 bank_mix_ratio 必须在 0.0 至 1.0 之间，当前为 {numeric}"
            )
        return numeric

    @field_validator("prefer_real_exam", "avoid_history_duplicates", "inject_style_samples", mode="before")
    @classmethod
    def _validate_bool_flags(cls, value: Any) -> bool:
        return _coerce_bool_value(value)

    @field_validator("max_style_samples", mode="before")
    @classmethod
    def _validate_max_style_samples(cls, value: Any) -> int:
        if isinstance(value, bool) or (isinstance(value, float) and not value.is_integer()):
            raise ValueError("风格样本数 max_style_samples 必须为整数")
        try:
            count = int(value)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"风格样本数 max_style_samples 必须为整数: {value!r}") from exc
        if count < 0 or count > 10:
            raise ValueError(
                f"风格样本数 max_style_samples 必须在 0 至 10 之间，当前为 {count}"
            )
        return count

    @field_validator("exclude_bank_ids", mode="before")
    @classmethod
    def _normalize_exclude_bank_ids(cls, value: Any) -> list[str]:
        if value is None:
            return []
        if not isinstance(value, (list, tuple, set)):
            raise ValueError("exclude_bank_ids 必须为题库 ID 字符串列表")
        cleaned: list[str] = []
        seen: set[str] = set()
        for item in value:
            if item is None or isinstance(item, bool):
                continue
            text = str(item).strip()
            if text and text not in seen:
                seen.add(text)
                cleaned.append(text)
        return cleaned


def deduplicate_unit_ids(unit_ids: list[str]) -> list[str]:
    """校验单元 ID 列表非空、无空白元素并按原顺序去重。"""
    if not isinstance(unit_ids, list) or not unit_ids:
        raise ValueError("请至少选择一个教材单元")
    deduped: list[str] = []
    seen: set[str] = set()
    for raw_id in unit_ids:
        if raw_id is None or isinstance(raw_id, bool):
            raise ValueError("unit_ids 列表中不能包含空值或非法单元 ID")
        clean_id = str(raw_id).strip()
        if not clean_id:
            raise ValueError("unit_ids 列表中不能包含空的单元 ID")
        if clean_id not in seen:
            seen.add(clean_id)
            deduped.append(clean_id)
    return deduped


def fetch_selected_units_with_textbooks(
    db: DatabaseManager,
    unit_ids: list[str],
) -> list[dict[str, Any]]:
    """按给定顺序联表查询选中单元及所属教材元数据；任一单元不存在时抛出 ValueError。"""
    deduped = deduplicate_unit_ids(unit_ids)
    placeholders = ",".join("?" for _ in deduped)
    with db.connect() as conn:
        rows = conn.execute(
            f"""
            SELECT
                u.id AS unit_id,
                u.textbook_id AS textbook_id,
                u.parent_id AS parent_id,
                u.level AS level,
                u.title AS title,
                u.sort_order AS sort_order,
                u.start_page AS start_page,
                u.end_page AS end_page,
                u.parse_status AS parse_status,
                t.title AS textbook_title,
                t.stage AS stage,
                t.grade AS grade,
                t.term AS term,
                t.subject AS subject,
                t.publisher_version AS publisher_version,
                t.page_count AS textbook_page_count
            FROM textbook_units u
            INNER JOIN textbooks t ON t.id = u.textbook_id
            WHERE u.id IN ({placeholders})
            """,
            deduped,
        ).fetchall()

    by_id: dict[str, dict[str, Any]] = {}
    for row in rows:
        uid = str(row["unit_id"])
        by_id[uid] = {
            "id": uid,
            "unit_id": uid,
            "textbook_id": str(row["textbook_id"]),
            "textbook_title": str(row["textbook_title"]),
            "parent_id": str(row["parent_id"]) if row["parent_id"] is not None else None,
            "level": str(row["level"]),
            "title": str(row["title"]),
            "sort_order": int(row["sort_order"]),
            "start_page": int(row["start_page"]),
            "end_page": int(row["end_page"]),
            "parse_status": str(row["parse_status"]),
            "stage": str(row["stage"]),
            "grade": str(row["grade"]),
            "term": str(row["term"]),
            "subject": str(row["subject"]),
            "publisher_version": str(row["publisher_version"]),
            "textbook_page_count": int(row["textbook_page_count"]),
        }

    ordered: list[dict[str, Any]] = []
    for uid in deduped:
        unit_info = by_id.get(uid)
        if unit_info is None:
            raise ValueError(f"教材单元不存在: {uid}")
        ordered.append(unit_info)
    return ordered


def compute_forbidden_future_topics(
    db: DatabaseManager,
    selected_units: list[dict[str, Any]],
) -> tuple[list[str], list[str]]:
    """按每本源教材汇总排在最晚已选单元之后的未学单元标题，返回 (源教材ID列表, 禁区标题列表)。"""
    source_textbook_ids = list(
        dict.fromkeys(str(unit["textbook_id"]) for unit in selected_units)
    )
    if not source_textbook_ids:
        return [], []

    placeholders = ",".join("?" for _ in source_textbook_ids)
    with db.connect() as conn:
        all_rows = conn.execute(
            f"""
            SELECT id, textbook_id, parent_id, level, title, sort_order, start_page
            FROM textbook_units
            WHERE textbook_id IN ({placeholders})
            ORDER BY textbook_id ASC, sort_order ASC, start_page ASC, rowid ASC
            """,
            source_textbook_ids,
        ).fetchall()

    units_by_book: dict[str, list[sqlite3.Row]] = {tb_id: [] for tb_id in source_textbook_ids}
    for row in all_rows:
        units_by_book.setdefault(str(row["textbook_id"]), []).append(row)

    selected_ids_by_book: dict[str, set[str]] = {tb_id: set() for tb_id in source_textbook_ids}
    for unit in selected_units:
        selected_ids_by_book.setdefault(str(unit["textbook_id"]), set()).add(str(unit["unit_id"]))

    forbidden_topics: list[str] = []
    for tb_id in source_textbook_ids:
        book_rows = units_by_book.get(tb_id, [])
        if not book_rows:
            continue
        direct_selected = selected_ids_by_book.get(tb_id, set())

        # 确定本册的顶层节点集合（优先 level='unit'，无则取无 parent_id 的节点）
        top_rows = [r for r in book_rows if str(r["level"]) == "unit"]
        if not top_rows:
            top_rows = [r for r in book_rows if r["parent_id"] is None]
        if not top_rows:
            top_rows = list(book_rows)

        top_index_by_id = {str(r["id"]): idx for idx, r in enumerate(top_rows)}
        row_by_id = {str(r["id"]): r for r in book_rows}

        # 找出所有被直接选中的顶层节点，以及通过下属课节被部分选中的顶层节点
        last_selected_top_idx = -1
        partially_selected_parents: set[str] = set()
        for uid in direct_selected:
            if uid in top_index_by_id:
                last_selected_top_idx = max(last_selected_top_idx, top_index_by_id[uid])
                continue
            row = row_by_id.get(uid)
            if row is not None and row["parent_id"] is not None:
                parent_id = str(row["parent_id"])
                if parent_id in top_index_by_id:
                    last_selected_top_idx = max(
                        last_selected_top_idx, top_index_by_id[parent_id]
                    )
                    if parent_id not in direct_selected:
                        partially_selected_parents.add(parent_id)

        if last_selected_top_idx < 0:
            continue

        # 若最晚顶层单元仅选中了部分下属课节（未选父单元本身），补充该父单元内排在最后已选课节之后的未选课节
        last_top_id = str(top_rows[last_selected_top_idx]["id"])
        if last_top_id in partially_selected_parents:
            child_rows = [
                r for r in book_rows if r["parent_id"] is not None and str(r["parent_id"]) == last_top_id
            ]
            last_child_idx = max(
                (idx for idx, r in enumerate(child_rows) if str(r["id"]) in direct_selected),
                default=-1,
            )
            if last_child_idx >= 0:
                for r in child_rows[last_child_idx + 1 :]:
                    title = str(r["title"]).strip()
                    if title:
                        forbidden_topics.append(title)

        # 将排在最晚已选顶层单元之后的全部后续单元纳入未学禁区
        for r in top_rows[last_selected_top_idx + 1 :]:
            title = str(r["title"]).strip()
            if title:
                forbidden_topics.append(title)

    return source_textbook_ids, forbidden_topics


def load_exam_record_with_units(db: DatabaseManager, exam_id: str) -> dict[str, Any]:
    """按 ID 加载试卷主表信息、解析蓝图/细目表及跨册关联的选中单元列表。"""
    clean_id = _coerce_non_empty_text(exam_id, "试卷 ID exam_id")
    with db.connect() as conn:
        exam_row = conn.execute(
            "SELECT * FROM exams WHERE id = ?",
            (clean_id,),
        ).fetchone()
        if exam_row is None:
            raise ValueError(f"试卷不存在: {clean_id}")

        unit_rows = conn.execute(
            """
            SELECT esu.unit_id, esu.textbook_id, esu.sort_order
            FROM exam_source_units esu
            WHERE esu.exam_id = ?
            ORDER BY esu.sort_order ASC, esu.rowid ASC
            """,
            (clean_id,),
        ).fetchall()

    unit_ids = [str(row["unit_id"]) for row in unit_rows]
    source_units = fetch_selected_units_with_textbooks(db, unit_ids) if unit_ids else []
    source_textbook_ids, forbidden_topics = (
        compute_forbidden_future_topics(db, source_units) if source_units else ([], [])
    )

    raw_blueprint = json.loads(str(exam_row["blueprint_json"] or "{}"))
    blueprint = ExamBlueprint.model_validate(raw_blueprint)
    raw_spec = json.loads(str(exam_row["spec_table_json"] or "[]"))
    spec_items = (
        [SpecTableItem.model_validate(item) for item in raw_spec]
        if isinstance(raw_spec, list)
        else []
    )

    return {
        "id": str(exam_row["id"]),
        "title": str(exam_row["title"]),
        "stage": str(exam_row["stage"]),
        "grade": str(exam_row["grade"]),
        "subject": str(exam_row["subject"]),
        "exam_type": str(exam_row["exam_type"]),
        "primary_textbook_id": (
            str(exam_row["primary_textbook_id"])
            if exam_row["primary_textbook_id"] is not None
            else None
        ),
        "blueprint": blueprint,
        "spec_table": spec_items,
        "total_score": float(exam_row["total_score"]),
        "duration_minutes": int(exam_row["duration_minutes"]),
        "audit_enabled": bool(exam_row["audit_enabled"]),
        "status": str(exam_row["status"]),
        "created_at": str(exam_row["created_at"]),
        "unit_ids": unit_ids,
        "source_units": source_units,
        "source_textbook_ids": source_textbook_ids,
        "forbidden_future_topics": forbidden_topics,
    }


# ==================== Task 9 共用常量与数据库/校验助手 ====================

VALID_GROUP_TYPES: frozenset[str] = frozenset({"reading", "cloze", "listening", "material"})
VALID_AUDIT_STATUSES: frozenset[str] = frozenset({"pending", "passed", "warning", "failed"})
VALID_FIGURE_STATUSES: frozenset[str] = frozenset(
    {"none", "needs_manual_image", "svg_generated", "uploaded", "manual_uploaded"}
)
CHOICE_QUESTION_TYPES: frozenset[str] = frozenset(
    {"single_choice", "multi_choice", "listening_choice"}
)

_OPTION_PREFIX_RE = re.compile(r"^\s*\(?([A-Za-z])\)?[.)、:：\s]+(.*)$", re.DOTALL)


def usage_to_token_delta(usage: Any) -> dict[str, int] | None:
    """将 TokenUsage 对象或字典转换为 TaskContext 可累加的 Token 增量字典。"""
    if usage is None:
        return None
    if isinstance(usage, dict):
        prompt = int(usage.get("prompt_tokens") or 0)
        completion = int(usage.get("completion_tokens") or 0)
        total = int(usage.get("total_tokens") or 0)
    else:
        prompt = int(getattr(usage, "prompt_tokens", 0) or 0)
        completion = int(getattr(usage, "completion_tokens", 0) or 0)
        total = int(getattr(usage, "total_tokens", 0) or 0)
    if prompt <= 0 and completion <= 0 and total <= 0:
        return None
    return {
        "prompt_tokens": prompt,
        "completion_tokens": completion,
        "total_tokens": total,
    }


def is_choice_question_type(question_type: str) -> bool:
    """判断给定题型是否属于强制校验选项完整性的选择类题型。"""
    normalized = (question_type or "").strip().lower()
    return normalized in CHOICE_QUESTION_TYPES or "choice" in normalized


def resolve_group_type(
    raw_group_type: Any,
    *,
    question_type: str,
    is_listening: bool,
) -> str:
    """根据题组特性与题型解析合法的 exam_question_groups.group_type 枚举值。"""
    qt_lower = (question_type or "").strip().lower()
    if is_listening or "listening" in qt_lower:
        return "listening"
    candidate = str(raw_group_type or "").strip().lower()
    if candidate in VALID_GROUP_TYPES:
        return candidate
    if "cloze" in qt_lower:
        return "cloze"
    if "reading" in qt_lower:
        return "reading"
    return "material"


def normalize_options_list(raw_options: Any) -> list[str]:
    """将多种模型/数据库表示的选项规范化为字符串列表。"""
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
            lines = [line.strip() for line in text.splitlines() if line.strip()]
            return lines

    if isinstance(parsed, dict):
        items: list[str] = []
        for k, v in parsed.items():
            key_str = str(k).strip().rstrip(".")
            val_str = str(v).strip()
            items.append(f"{key_str}. {val_str}" if key_str else val_str)
        return items

    if not isinstance(parsed, list):
        return []

    normalized: list[str] = []
    for entry in parsed:
        if isinstance(entry, dict):
            label = extract_first_present_str(entry, ("label", "key", "option", "id")).rstrip(".")
            content = extract_first_present_str(entry, ("text", "content", "value", "body"))
            if label and content:
                normalized.append(f"{label}. {content}")
            elif content or label:
                normalized.append(content or label)
            else:
                normalized.append("")
        elif entry is None:
            normalized.append("")
        else:
            normalized.append(str(entry).strip())
    return normalized


def strip_option_prefix(option_text: str) -> str:
    """剥离选项前的标号（如 'A. ' / '(B) ' / 'C、'），用于检测选项内容空值或重复。"""
    text = (option_text or "").strip()
    matched = _OPTION_PREFIX_RE.match(text)
    if matched:
        return matched.group(2).strip()
    # 兼容仅写了标号如 "A." 或 "B、" 的空选项
    if re.fullmatch(r"\(?[A-Za-z]\)?[.)、:：]?", text):
        return ""
    return text


def normalize_knowledge_tags(raw_tags: Any, fallback: str | None = None) -> list[str]:
    """将考点标签规范化为去重有序的字符串列表，必要时回退至默认考点。"""
    parsed = raw_tags
    if isinstance(raw_tags, str):
        text = raw_tags.strip()
        if not text:
            parsed = []
        else:
            try:
                loaded = json.loads(text)
                parsed = loaded if isinstance(loaded, list) else [text]
            except ValueError:
                parsed = [part.strip() for part in re.split(r"[,，;；]", text) if part.strip()]
    elif not isinstance(raw_tags, list):
        parsed = []

    tags: list[str] = []
    seen: set[str] = set()
    for item in parsed:
        clean = str(item or "").strip()
        if clean and clean not in seen:
            seen.add(clean)
            tags.append(clean)

    if not tags and fallback and fallback.strip():
        tags.append(fallback.strip())
    return tags


def check_latex_delimiters(text: str) -> list[str]:
    """检查文本中的 LaTeX 定界符（$ / $$ / \\(...\\) / \\[...\\]）是否配对闭合。"""
    if not text:
        return []

    errors: list[str] = []
    in_inline_dollar = False
    in_display_dollar = False
    in_paren_math = False
    in_bracket_math = False

    i = 0
    length = len(text)
    while i < length:
        ch = text[i]

        # 跳过已闭合的代码围栏或行内代码，避免示例代码中的符号误报
        if not (in_inline_dollar or in_display_dollar or in_paren_math or in_bracket_math) and ch == "`":
            if text.startswith("```", i):
                end_fence = text.find("```", i + 3)
                if end_fence != -1:
                    i = end_fence + 3
                    continue
            else:
                end_tick = text.find("`", i + 1)
                if end_tick != -1 and "\n" not in text[i:end_tick]:
                    i = end_tick + 1
                    continue

        if ch == "\\":
            if i + 1 < length:
                nxt = text[i + 1]
                if not (in_inline_dollar or in_display_dollar):
                    if nxt == "(":
                        if in_paren_math:
                            errors.append("LaTeX 行内公式定界符 '\\(' 出现重复嵌套")
                        else:
                            in_paren_math = True
                    elif nxt == ")":
                        if not in_paren_math:
                            errors.append("LaTeX 行内公式定界符 '\\)' 缺少对应的 '\\('")
                        else:
                            in_paren_math = False
                    elif nxt == "[":
                        if in_bracket_math:
                            errors.append("LaTeX 块级公式定界符 '\\[' 出现重复嵌套")
                        else:
                            in_bracket_math = True
                    elif nxt == "]":
                        if not in_bracket_math:
                            errors.append("LaTeX 块级公式定界符 '\\]' 缺少对应的 '\\['")
                        else:
                            in_bracket_math = False
                i += 2
                continue
            i += 1
            continue

        if ch == "$":
            if i + 1 < length and text[i + 1] == "$":
                if in_inline_dollar:
                    errors.append("LaTeX 公式定界符 '$' 未闭合便遇到 '$$'")
                    in_inline_dollar = False
                in_display_dollar = not in_display_dollar
                i += 2
                continue

            if in_display_dollar:
                errors.append("LaTeX 块级公式定界符 '$$' 内出现单个未匹配 '$'")
                in_display_dollar = False
            else:
                in_inline_dollar = not in_inline_dollar
            i += 1
            continue

        i += 1

    if in_inline_dollar:
        errors.append("LaTeX 行内公式定界符 '$' 未闭合")
    if in_display_dollar:
        errors.append("LaTeX 块级公式定界符 '$$' 未闭合")
    if in_paren_math:
        errors.append("LaTeX 行内公式定界符 '\\(' 未闭合")
    if in_bracket_math:
        errors.append("LaTeX 块级公式定界符 '\\[' 未闭合")
    return errors


def row_to_figure_asset_dict(row: sqlite3.Row) -> dict[str, Any]:
    """将 figure_assets 数据库行转换为统一字典。"""
    try:
        crop_meta = json.loads(str(row["crop_meta_json"] or "{}"))
        if not isinstance(crop_meta, dict):
            crop_meta = {}
    except ValueError:
        crop_meta = {}

    return {
        "id": str(row["id"]),
        "owner_type": str(row["owner_type"]),
        "owner_id": str(row["owner_id"]),
        "source_type": str(row["source_type"]),
        "file_path": str(row["file_path"]),
        "svg_content": str(row["svg_content"]),
        "caption": str(row["caption"]),
        "width_percent": int(row["width_percent"]),
        "crop_meta": crop_meta,
        "created_at": str(row["created_at"]),
    }


def row_to_question_dict(
    row: sqlite3.Row,
    figures: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """将 exam_questions 数据库行转换为标准业务字典。"""
    options = normalize_options_list(row["options_json"])
    knowledge_tags = normalize_knowledge_tags(row["knowledge_tags_json"])
    return {
        "id": str(row["id"]),
        "exam_id": str(row["exam_id"]),
        "group_id": str(row["group_id"]) if row["group_id"] is not None else None,
        "section_index": int(row["section_index"]),
        "section_title": str(row["section_title"]),
        "question_no": int(row["question_no"]),
        "question_type": str(row["question_type"]),
        "score": float(row["score"]),
        "difficulty": str(row["difficulty"]),
        "knowledge_tags": knowledge_tags,
        "stem_md": str(row["stem_md"]),
        "options": options,
        "answer_md": str(row["answer_md"]),
        "analysis_md": str(row["analysis_md"]),
        "scoring_rubric_md": str(row["scoring_rubric_md"]),
        "figure_status": str(row["figure_status"]),
        "figure_hint": str(row["figure_hint"]),
        "audit_status": str(row["audit_status"]),
        "audit_notes": str(row["audit_notes"]),
        "source_bank_id": str(row["source_bank_id"]) if row["source_bank_id"] is not None else None,
        "sort_order": int(row["sort_order"]),
        "figure_assets": list(figures) if figures is not None else [],
    }


def row_to_group_dict(
    row: sqlite3.Row,
    figures: list[dict[str, Any]] | None = None,
    questions: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """将 exam_question_groups 数据库行转换为标准业务字典。"""
    result: dict[str, Any] = {
        "id": str(row["id"]),
        "exam_id": str(row["exam_id"]),
        "section_index": int(row["section_index"]),
        "section_title": str(row["section_title"]),
        "group_type": str(row["group_type"]),
        "title": str(row["title"]),
        "material_md": str(row["material_md"]),
        "listening_script_md": str(row["listening_script_md"]),
        "sort_order": int(row["sort_order"]),
        "figure_assets": list(figures) if figures is not None else [],
    }
    if questions is not None:
        result["questions"] = list(questions)
    return result


def renumber_exam_questions_in_conn(
    conn: sqlite3.Connection,
    exam_id: str,
) -> list[tuple[str, int]]:
    """按大题序号、大题内顶层项 sort_order 与题组内子题 sort_order 重排全卷连续题号 1..N。"""
    group_rows = conn.execute(
        """
        SELECT id, section_index, sort_order, rowid AS rid
        FROM exam_question_groups
        WHERE exam_id = ?
        ORDER BY section_index ASC, sort_order ASC, rowid ASC
        """,
        (exam_id,),
    ).fetchall()
    question_rows = conn.execute(
        """
        SELECT id, group_id, section_index, sort_order, question_no, rowid AS rid
        FROM exam_questions
        WHERE exam_id = ?
        ORDER BY section_index ASC, sort_order ASC, question_no ASC, rowid ASC
        """,
        (exam_id,),
    ).fetchall()

    section_indices = sorted(
        {int(r["section_index"]) for r in group_rows}
        | {int(r["section_index"]) for r in question_rows}
    )

    children_by_group: dict[str, list[sqlite3.Row]] = {}
    for q_row in question_rows:
        gid = q_row["group_id"]
        if gid is not None:
            children_by_group.setdefault(str(gid), []).append(q_row)

    for gid, child_list in children_by_group.items():
        child_list.sort(
            key=lambda r: (int(r["sort_order"]), int(r["question_no"]), int(r["rid"]))
        )

    ordered_question_ids: list[str] = []
    for sec_idx in section_indices:
        # 顶层项由该大题下普通单题 (group_id IS NULL) 与共享材料题组组成
        top_entries: list[tuple[int, int, int, str, str]] = []
        for q_row in question_rows:
            if int(q_row["section_index"]) == sec_idx and q_row["group_id"] is None:
                top_entries.append(
                    (int(q_row["sort_order"]), 0, int(q_row["rid"]), "question", str(q_row["id"]))
                )
        for g_row in group_rows:
            if int(g_row["section_index"]) == sec_idx:
                top_entries.append(
                    (int(g_row["sort_order"]), 1, int(g_row["rid"]), "group", str(g_row["id"]))
                )
        top_entries.sort(key=lambda entry: (entry[0], entry[1], entry[2]))

        for _, _, _, kind, item_id in top_entries:
            if kind == "question":
                ordered_question_ids.append(item_id)
            else:
                for child in children_by_group.get(item_id, []):
                    ordered_question_ids.append(str(child["id"]))

    assignments: list[tuple[str, int]] = []
    for next_no, qid in enumerate(ordered_question_ids, start=1):
        conn.execute(
            "UPDATE exam_questions SET question_no = ? WHERE id = ?",
            (next_no, qid),
        )
        assignments.append((qid, next_no))
    return assignments


def recalculate_exam_total_score_in_conn(conn: sqlite3.Connection, exam_id: str) -> float:
    """在现有事务连接内汇总所有题目分值并实时更新 exams.total_score。"""
    row = conn.execute(
        "SELECT COALESCE(SUM(score), 0.0) AS total FROM exam_questions WHERE exam_id = ?",
        (exam_id,),
    ).fetchone()
    total_score = round(float(row["total"] if row is not None else 0.0), 6)
    conn.execute(
        "UPDATE exams SET total_score = ? WHERE id = ?",
        (total_score, exam_id),
    )
    return total_score


def fetch_exam_figures_map(
    conn: sqlite3.Connection,
    question_ids: list[str],
    group_ids: list[str],
) -> tuple[dict[str, list[dict[str, Any]]], dict[str, list[dict[str, Any]]]]:
    """批量加载指定题目列表与题组列表关联的全部配图资产，消除 N+1 查询。"""
    q_figures: dict[str, list[dict[str, Any]]] = {qid: [] for qid in question_ids}
    g_figures: dict[str, list[dict[str, Any]]] = {gid: [] for gid in group_ids}

    if question_ids:
        placeholders = ",".join("?" for _ in question_ids)
        rows = conn.execute(
            f"""
            SELECT * FROM figure_assets
            WHERE owner_type = 'question' AND owner_id IN ({placeholders})
            ORDER BY created_at ASC, rowid ASC
            """,
            question_ids,
        ).fetchall()
        for row in rows:
            q_figures.setdefault(str(row["owner_id"]), []).append(row_to_figure_asset_dict(row))

    if group_ids:
        placeholders = ",".join("?" for _ in group_ids)
        rows = conn.execute(
            f"""
            SELECT * FROM figure_assets
            WHERE owner_type = 'question_group' AND owner_id IN ({placeholders})
            ORDER BY created_at ASC, rowid ASC
            """,
            group_ids,
        ).fetchall()
        for row in rows:
            g_figures.setdefault(str(row["owner_id"]), []).append(row_to_figure_asset_dict(row))

    return q_figures, g_figures


def resolve_figure_payload(raw_entry: dict[str, Any]) -> tuple[str, str, str, str, int]:
    """解析并规范化模型输出的配图状态与 SVG 载荷，绝不盲目放行模型幻觉的 uploaded 状态。"""
    raw_svg = extract_first_present_str(raw_entry, ("svg_content", "svg"))
    figure_hint = extract_first_present_str(raw_entry, ("figure_hint",))
    figure_caption = extract_first_present_str(raw_entry, ("figure_caption",))
    raw_status = extract_first_present_str(raw_entry, ("figure_status",)).lower()

    raw_width = raw_entry.get("width_percent", 60)
    try:
        width_percent = int(raw_width) if not isinstance(raw_width, bool) else 60
    except (TypeError, ValueError):
        width_percent = 60
    width_percent = max(10, min(100, width_percent))

    if raw_svg:
        return "none", figure_hint, raw_svg, figure_caption, width_percent

    if raw_status == "needs_manual_image":
        effective_hint = figure_hint or "请教研员或教师手工上传补充本题目所需的复杂示意图。"
        return "needs_manual_image", effective_hint, "", figure_caption, width_percent

    if raw_status == "svg_generated":
        effective_hint = figure_hint or "未检测到有效 SVG 图形代码，请人工补充配图。"
        return "needs_manual_image", effective_hint, "", figure_caption, width_percent

    if figure_hint and raw_status in ("", "none"):
        return "needs_manual_image", figure_hint, "", figure_caption, width_percent

    # 其余无 SVG 且非明确人工配图提示的状态（含模型幻觉输出的 uploaded/manual_uploaded）均归一化为 none
    return "none", figure_hint, "", figure_caption, width_percent


def apply_pending_svg_assets(
    db: DatabaseManager,
    diagram_manager: DiagramManager,
    pending_svgs: list[tuple[str, str, str, str, int]],
) -> None:
    """在写事务外逐一执行 SVG 消毒入库，并同步更新 exam_questions.figure_status（保留已有手工上传图状态）。"""
    for owner_type, owner_id, raw_svg, caption, width_percent in pending_svgs:
        try:
            diagram_manager.attach_svg_figure(
                owner_type,  # type: ignore[arg-type]
                owner_id,
                raw_svg,
                caption=caption,
                width_percent=width_percent,
            )
            if owner_type == "question":
                with db.connect() as conn:
                    conn.execute(
                        "UPDATE exam_questions SET figure_status = 'svg_generated' WHERE id = ?",
                        (owner_id,),
                    )
        except SVGSanitizationError as exc:
            if owner_type == "question":
                has_upload = any(
                    asset.get("source_type") == "upload"
                    for asset in diagram_manager.list_figures("question", owner_id)
                )
                with db.connect() as conn:
                    if has_upload:
                        conn.execute(
                            "UPDATE exam_questions SET figure_status = 'uploaded' WHERE id = ?",
                            (owner_id,),
                        )
                    else:
                        conn.execute(
                            """
                            UPDATE exam_questions
                            SET figure_status = 'needs_manual_image',
                                figure_hint = CASE
                                    WHEN TRIM(figure_hint) = '' THEN ?
                                    ELSE figure_hint
                                END
                            WHERE id = ?
                            """,
                            (f"AI 生成 SVG 未通过安全校验（{exc}），请人工补充配图", owner_id),
                        )
