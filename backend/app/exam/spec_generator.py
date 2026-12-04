"""双向细目表生成、刚性校验（总分/大题/单元覆盖）、1次自动纠偏重试与人工微调落库引擎。"""

from __future__ import annotations

import json
from typing import Any

from pydantic import ValidationError

from app.db.connection import DatabaseManager
from app.exam.models import (
    SCORE_TOLERANCE,
    SpecTableItem,
    SpecValidationError,
    compute_forbidden_future_topics,
    deduplicate_unit_ids,
    fetch_selected_units_with_textbooks,
    load_exam_record_with_units,
)
from app.knowledge import KnowledgeEngine
from app.llm import LLMRouter, TokenUsage
from app.tasks import TaskContext
from app.tianjin import ExamBlueprint

_SPEC_LIST_KEYS: tuple[str, ...] = ("items", "spec_table", "specs", "questions", "table")


def _extract_raw_spec_list(raw_payload: dict[str, Any] | list[Any]) -> list[dict[str, Any]]:
    """从大模型返回的多样化 JSON 根节点中提取细目表条目列表。"""
    if isinstance(raw_payload, list):
        entries = [item for item in raw_payload if isinstance(item, dict)]
        if len(entries) != len(raw_payload):
            raise SpecValidationError("大模型返回的细目表数组元素必须全部为 JSON 对象")
        return entries

    if not isinstance(raw_payload, dict):
        raise SpecValidationError("大模型返回的双向细目表根节点必须为 JSON 对象或数组")

    for key in _SPEC_LIST_KEYS:
        candidate = raw_payload.get(key)
        if isinstance(candidate, list):
            entries = [item for item in candidate if isinstance(item, dict)]
            if len(entries) != len(candidate):
                raise SpecValidationError(f"细目表字段 '{key}' 内的元素必须全部为 JSON 对象")
            return entries

    raise SpecValidationError(
        "大模型返回的细目表 JSON 中未包含有效的 items 列表字段"
    )


def _usage_to_token_delta(usage: TokenUsage | None) -> dict[str, int] | None:
    """将 TokenUsage 转换为 TaskContext 可上报的增量字典。"""
    if usage is None:
        return None
    if usage.prompt_tokens <= 0 and usage.completion_tokens <= 0 and usage.total_tokens <= 0:
        return None
    return {
        "prompt_tokens": int(usage.prompt_tokens),
        "completion_tokens": int(usage.completion_tokens),
        "total_tokens": int(usage.total_tokens),
    }


def _parse_spec_items_from_payload(
    raw_payload: dict[str, Any] | list[Any],
    blueprint: ExamBlueprint,
    unit_meta_by_id: dict[str, dict[str, Any]],
) -> list[SpecTableItem]:
    """将大模型原始 JSON 规范化解析为 SpecTableItem 列表，并依据蓝图与单元映射补齐元信息。"""
    raw_entries = _extract_raw_spec_list(raw_payload)
    if not raw_entries:
        raise SpecValidationError("大模型生成的双向细目表为空，至少需要 1 个条目")

    parsed_items: list[SpecTableItem] = []
    for idx, entry in enumerate(raw_entries, start=1):
        payload = dict(entry)
        if not payload.get("item_no"):
            payload["item_no"] = str(idx)

        sec_idx_raw = payload.get("section_index")
        if isinstance(sec_idx_raw, int) and not isinstance(sec_idx_raw, bool):
            sec_idx = sec_idx_raw
        else:
            try:
                sec_idx = int(sec_idx_raw)  # type: ignore[arg-type]
            except (TypeError, ValueError) as exc:
                raise SpecValidationError(
                    f"第 {idx} 条细目表记录的 section_index 无效: {sec_idx_raw!r}"
                ) from exc

        if 0 <= sec_idx < len(blueprint.sections):
            section = blueprint.sections[sec_idx]
            if not str(payload.get("section_title") or "").strip():
                payload["section_title"] = section.title
            if not str(payload.get("question_type") or "").strip():
                payload["question_type"] = section.question_type
            # 以蓝图大题的分组与听力结构权威属性为准，防止模型漏标或错标导致下游命题拆题错误
            payload["is_grouped"] = section.is_grouped
            payload["is_listening"] = section.is_listening
            raw_sub = payload.get("sub_question_count")
            try:
                parsed_sub = int(raw_sub) if raw_sub not in (None, "") and not isinstance(raw_sub, bool) else None
            except (TypeError, ValueError):
                parsed_sub = None
            if raw_sub in (None, "") or (
                section.is_grouped
                and parsed_sub is not None
                and parsed_sub <= 1
                and section.sub_question_count_per_group > 1
            ):
                payload["sub_question_count"] = (
                    section.sub_question_count_per_group if section.is_grouped else 1
                )

        unit_id = str(payload.get("unit_id") or "").strip()
        if unit_id in unit_meta_by_id:
            expected_tb_id = str(unit_meta_by_id[unit_id]["textbook_id"])
            raw_tb_id = payload.get("textbook_id")
            clean_tb_id = (
                ""
                if raw_tb_id is None or isinstance(raw_tb_id, bool)
                else str(raw_tb_id).strip()
            )
            if not clean_tb_id:
                payload["textbook_id"] = expected_tb_id
            elif clean_tb_id != expected_tb_id:
                item_label = str(payload.get("item_no") or idx)
                raise SpecValidationError(
                    f"细目表条目 '{item_label}' 的 textbook_id='{clean_tb_id}' "
                    f"与单元 '{unit_id}' 所属教材 '{expected_tb_id}' 不一致"
                )

        try:
            parsed_items.append(SpecTableItem.model_validate(payload))
        except (ValidationError, ValueError) as exc:
            raise SpecValidationError(
                f"第 {idx} 条细目表数据格式校验失败: {exc}"
            ) from exc

    return parsed_items


def _build_spec_generation_messages(
    *,
    exam_record: dict[str, Any],
    blueprint: ExamBlueprint,
    selected_units: list[dict[str, Any]],
    forbidden_future_topics: list[str],
    unit_contexts: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """构造双向细目表生成的系统与用户提示词（包含跨册单元清单、禁区与知识点摘要）。"""
    sections_desc = "\n".join(
        (
            f"- section_index={idx}: title=\"{sec.title}\", question_type=\"{sec.question_type}\", "
            f"count={sec.count}, effective_total_score={sec.effective_total_score}, "
            f"is_grouped={sec.is_grouped}, is_listening={sec.is_listening}, "
            f"sub_question_count_per_group={sec.sub_question_count_per_group}"
            + (f", instructions=\"{sec.instructions}\"" if sec.instructions else "")
        )
        for idx, sec in enumerate(blueprint.sections)
    )

    units_desc = "\n".join(
        f"- unit_id=\"{u['unit_id']}\", textbook_id=\"{u['textbook_id']}\", "
        f"教材=\"{u['textbook_title']}\", 单元=\"{u['title']}\""
        for u in selected_units
    )

    forbidden_block = (
        "以下为本学期后续未学教材单元（严禁超纲禁区），命题考点绝不可涉及这些内容：\n"
        + "\n".join(f"- {topic}" for topic in forbidden_future_topics)
        if forbidden_future_topics
        else "无后续未学单元禁区（已覆盖所在教材全部进度）。"
    )

    knowledge_block = "\n\n".join(
        f"【单元 {ctx['unit_title']} (unit_id={ctx['unit_id']}, 来源={ctx['source_kind']})】\n{ctx['summary_md']}"
        for ctx in unit_contexts
    )

    ratio = blueprint.difficulty_ratio
    user_prompt = (
        f"请为试卷「{exam_record['title']}」规划完整的双向细目表。\n"
        f"学段：{exam_record['stage']} | 年级：{exam_record['grade']} | 学科：{exam_record['subject']} | "
        f"考试类型：{exam_record['exam_type']} | 总分：{blueprint.total_score} | 时长：{blueprint.duration_minutes} 分钟\n"
        f"目标难度配比（按分值比例参考）：easy={ratio['easy']}, medium={ratio['medium']}, hard={ratio['hard']}\n\n"
        f"### 一、蓝图各大题结构（必须严格匹配每道大题的条目数量 count 与分值总和）\n{sections_desc}\n\n"
        f"### 二、本次考查教材单元列表（只能使用下列 unit_id 与对应的 textbook_id，且必须覆盖全部单元）\n{units_desc}\n\n"
        f"### 三、跨册防超纲禁区\n{forbidden_block}\n\n"
        f"### 四、已确认教材知识点与核心内容摘要\n{knowledge_block}\n\n"
        "### 五、输出格式要求\n"
        "请只输出严格合法的 JSON 对象，根节点为 `{\"items\": [...]}`，每个条目对应蓝图中的 1 道单题或 1 个材料/听力题组，包含字段：\n"
        "- item_no: 字符串题号（如 \"1\", \"2\"）\n"
        "- section_index: 整数大题索引（0-based）\n"
        "- section_title: 字符串大题标题\n"
        "- question_type: 字符串题型\n"
        "- is_grouped: 布尔值（材料/阅读/完形/听力题组为 true，单题为 false）\n"
        "- is_listening: 布尔值（听力大题为 true，其余为 false）\n"
        "- sub_question_count: 整数（单题为 1，题组为对应 sub_question_count_per_group）\n"
        "- score: 浮点数分值（必须大于 0；每道大题所有条目的 score 之和必须严格等于 effective_total_score，全卷 score 之和严格等于总分）\n"
        "- difficulty: 只能为 \"easy\"、\"medium\" 或 \"hard\"\n"
        "- textbook_id: 对应单元所属教材 ID\n"
        "- unit_id: 选中单元 ID\n"
        "- knowledge_point: 精准核心考点名称\n"
        "- ability_level: 能力层次（如 \"识记理解\"、\"理解应用\"、\"综合分析\"）\n"
        "- allow_figure: 布尔值（需要几何/函数/实验配图建议为 true，否则 false）"
    )

    return [
        {
            "role": "system",
            "content": (
                "你是资深中小学教研命题专家，擅长制定结构严密、分值精确对齐、严守教学进度边界的双向细目表。"
                "请只输出合法 JSON 对象，不要附加任何说明文本。"
            ),
        },
        {"role": "user", "content": user_prompt},
    ]


def _build_retry_correction_messages(
    base_messages: list[dict[str, Any]],
    previous_payload: dict[str, Any] | list[Any],
    validation_error: str,
) -> list[dict[str, Any]]:
    """将首次校验失败的具体原因反馈给模型，构造 1 次定向纠偏对话。"""
    raw_preview = json.dumps(previous_payload, ensure_ascii=False)
    if len(raw_preview) > 6000:
        raw_preview = raw_preview[:6000] + "...(truncated)"

    return [
        *base_messages,
        {"role": "assistant", "content": raw_preview},
        {
            "role": "user",
            "content": (
                f"你上一次生成的双向细目表未通过系统刚性校验，具体错误如下：\n"
                f"【校验错误】{validation_error}\n\n"
                "请立即逐项排查并修正上述问题，重新输出完整、合法的 `{\"items\": [...]}` JSON 对象：\n"
                "1. 确保所有条目的 score 之和严格等于蓝图 total_score；\n"
                "2. 确保每道大题（section_index）的条目数量严格等于对应大题 count，且该大题 score 之和严格等于 effective_total_score；\n"
                "3. 确保所有 unit_id 均来自本次已选单元清单，且当细目表条目数 >= 已选单元数时覆盖全部已选单元；\n"
                "4. 确保每条记录的 textbook_id 与对应 unit_id 所属教材 ID 一致，且各难度（easy/medium/hard）分值占比接近蓝图 difficulty_ratio。"
            ),
        },
    ]


class SpecGenerator:
    """双向细目表生成与校验引擎：结合知识点压缩上下文生成、刚性校验与单次自动纠偏。"""

    def __init__(
        self,
        db: DatabaseManager,
        llm_router: LLMRouter,
        knowledge_engine: KnowledgeEngine,
    ) -> None:
        self._db = db
        self._llm_router = llm_router
        self._knowledge_engine = knowledge_engine

    def validate_spec_table(
        self,
        items: list[SpecTableItem],
        blueprint: ExamBlueprint,
        unit_ids: list[str],
        *,
        unit_to_textbook: dict[str, str] | None = None,
    ) -> None:
        """对双向细目表执行刚性校验（非空、总分、大题数量与分值、单元/教材归属、覆盖率及难度容差），失败抛 SpecValidationError。"""
        if not items:
            raise SpecValidationError("双向细目表不能为空")

        try:
            deduped_units = deduplicate_unit_ids(unit_ids)
        except ValueError as exc:
            raise SpecValidationError(f"已选单元列表非法: {exc}") from exc
        valid_unit_set = set(deduped_units)

        validated_items: list[SpecTableItem] = []
        for idx, raw_item in enumerate(items, start=1):
            if isinstance(raw_item, SpecTableItem):
                validated_items.append(raw_item)
            else:
                try:
                    validated_items.append(SpecTableItem.model_validate(raw_item))
                except (ValidationError, ValueError) as exc:
                    raise SpecValidationError(
                        f"细目表第 {idx} 条数据不合法: {exc}"
                    ) from exc

        section_count = len(blueprint.sections)
        grouped_by_section: dict[int, list[SpecTableItem]] = {
            idx: [] for idx in range(section_count)
        }

        for item in validated_items:
            if item.section_index < 0 or item.section_index >= section_count:
                raise SpecValidationError(
                    f"细目表条目 '{item.item_no}' 的大题索引 section_index={item.section_index} 越界，"
                    f"蓝图共包含 {section_count} 道大题（合法范围 0..{section_count - 1}）"
                )
            if item.unit_id not in valid_unit_set:
                raise SpecValidationError(
                    f"细目表条目 '{item.item_no}' 使用了未在已选范围内的单元 unit_id='{item.unit_id}'"
                )
            if unit_to_textbook is not None:
                expected_tb = unit_to_textbook.get(item.unit_id)
                if expected_tb is not None and item.textbook_id != expected_tb:
                    raise SpecValidationError(
                        f"细目表条目 '{item.item_no}' 的 textbook_id='{item.textbook_id}' "
                        f"与单元 '{item.unit_id}' 所属教材 '{expected_tb}' 不一致"
                    )
            grouped_by_section[item.section_index].append(item)

        # 先校验全卷总分一致性
        total_score = sum(item.score for item in validated_items)
        if abs(total_score - float(blueprint.total_score)) > SCORE_TOLERANCE:
            raise SpecValidationError(
                f"双向细目表总分 ({total_score}) 与蓝图总分 ({blueprint.total_score}) 不一致"
            )

        # 再逐大题校验条目数量与大题有效分值一致性
        for sec_idx, section in enumerate(blueprint.sections):
            sec_items = grouped_by_section[sec_idx]
            if len(sec_items) != section.count:
                raise SpecValidationError(
                    f"第 {sec_idx + 1} 大题「{section.title}」要求 {section.count} 个条目/题组，"
                    f"当前细目表实际为 {len(sec_items)} 个"
                )
            sec_score = sum(item.score for item in sec_items)
            expected_sec_score = section.effective_total_score
            if abs(sec_score - expected_sec_score) > SCORE_TOLERANCE:
                raise SpecValidationError(
                    f"第 {sec_idx + 1} 大题「{section.title}」分值合计 ({sec_score}) "
                    f"与蓝图大题分值 ({expected_sec_score}) 不一致"
                )

        # 当条目数 >= 已选单元数时，强制所有已选单元均被至少考查一次
        if len(validated_items) >= len(deduped_units):
            covered_units = {item.unit_id for item in validated_items}
            missing_units = [uid for uid in deduped_units if uid not in covered_units]
            if missing_units:
                raise SpecValidationError(
                    f"双向细目表未覆盖全部已选教材单元，遗漏单元: {', '.join(missing_units)}"
                )

        # 校验实际难度配比（按分值占比）与蓝图 difficulty_ratio 在合理容差内
        if len(validated_items) > 1 and total_score > 0:
            max_item_score = max(item.score for item in validated_items)
            difficulty_tolerance = max(0.25, max_item_score / total_score)
            score_by_difficulty: dict[str, float] = {"easy": 0.0, "medium": 0.0, "hard": 0.0}
            for item in validated_items:
                score_by_difficulty[item.difficulty] += item.score
            for diff_key in ("easy", "medium", "hard"):
                actual_ratio = score_by_difficulty[diff_key] / total_score
                target_ratio = float(blueprint.difficulty_ratio.get(diff_key, 0.0))
                deviation = abs(actual_ratio - target_ratio)
                if deviation > difficulty_tolerance + SCORE_TOLERANCE:
                    raise SpecValidationError(
                        f"双向细目表难度 '{diff_key}' 分值占比 ({actual_ratio:.2%}) 与蓝图目标配比 "
                        f"({target_ratio:.2%}) 偏差过大（偏差 {deviation:.2%} > 允许容差 {difficulty_tolerance:.2%}）"
                    )

    def _persist_spec_table(
        self,
        exam_id: str,
        items: list[SpecTableItem],
        blueprint: ExamBlueprint | None = None,
    ) -> None:
        """将校验通过的双向细目表序列化持久化至 exams.spec_table_json 并流转状态。"""
        spec_json = json.dumps(
            [item.model_dump() for item in items],
            ensure_ascii=False,
        )
        with self._db.connect() as conn:
            conn.execute("BEGIN IMMEDIATE;")
            if blueprint is not None:
                blueprint_json = json.dumps(blueprint.model_dump(), ensure_ascii=False)
                cursor = conn.execute(
                    """
                    UPDATE exams
                    SET spec_table_json = ?,
                        blueprint_json = ?,
                        total_score = ?,
                        duration_minutes = ?,
                        status = CASE WHEN status = 'draft' THEN 'spec_ready' ELSE status END
                    WHERE id = ?
                    """,
                    (
                        spec_json,
                        blueprint_json,
                        float(blueprint.total_score),
                        int(blueprint.duration_minutes),
                        exam_id,
                    ),
                )
            else:
                cursor = conn.execute(
                    """
                    UPDATE exams
                    SET spec_table_json = ?,
                        status = CASE WHEN status = 'draft' THEN 'spec_ready' ELSE status END
                    WHERE id = ?
                    """,
                    (spec_json, exam_id),
                )
            if cursor.rowcount == 0:
                raise ValueError(f"试卷不存在，无法保存双向细目表: {exam_id}")

    async def generate_spec_table(
        self,
        exam_id: str,
        blueprint: ExamBlueprint,
        unit_ids: list[str],
        *,
        task_ctx: TaskContext | None = None,
    ) -> list[SpecTableItem]:
        """调用大模型生成双向细目表，刚性校验并在首次不合规时附带错误信息自动纠偏重试 1 次后落库。"""
        exam_record = load_exam_record_with_units(self._db, exam_id)
        deduped_unit_ids = deduplicate_unit_ids(unit_ids)
        selected_units = fetch_selected_units_with_textbooks(self._db, deduped_unit_ids)
        unit_meta_by_id = {u["unit_id"]: u for u in selected_units}
        unit_to_textbook = {
            uid: str(meta["textbook_id"]) for uid, meta in unit_meta_by_id.items()
        }
        _, forbidden_topics = compute_forbidden_future_topics(self._db, selected_units)

        if task_ctx is not None:
            task_ctx.raise_if_cancelled()
            task_ctx.update_progress(
                0,
                2,
                "正在构建压缩知识点上下文并请求生成双向细目表",
                stage_name="exam_spec_stage",
                checkpoint={"exam_id": exam_record["id"]},
            )

        unit_contexts = self._knowledge_engine.build_compressed_exam_context(deduped_unit_ids)
        base_messages = _build_spec_generation_messages(
            exam_record=exam_record,
            blueprint=blueprint,
            selected_units=selected_units,
            forbidden_future_topics=forbidden_topics,
            unit_contexts=unit_contexts,
        )

        if task_ctx is not None:
            task_ctx.raise_if_cancelled()

        raw_payload, first_usage = await self._llm_router.chat_json("generation", base_messages)
        if task_ctx is not None:
            task_ctx.update_progress(
                1,
                2,
                "已获取初步双向细目表响应，正在执行刚性校验",
                stage_name="exam_spec_stage",
                token_delta=_usage_to_token_delta(first_usage),
            )

        items: list[SpecTableItem]
        try:
            items = _parse_spec_items_from_payload(raw_payload, blueprint, unit_meta_by_id)
            self.validate_spec_table(
                items,
                blueprint,
                deduped_unit_ids,
                unit_to_textbook=unit_to_textbook,
            )
        except SpecValidationError as first_err:
            if task_ctx is not None:
                task_ctx.raise_if_cancelled()
                task_ctx.update_progress(
                    1,
                    2,
                    f"首次细目表未通过校验（{first_err}），正在附带错误纠偏重试 1 次",
                    stage_name="exam_spec_stage",
                )

            retry_messages = _build_retry_correction_messages(
                base_messages, raw_payload, str(first_err)
            )
            retry_payload, retry_usage = await self._llm_router.chat_json(
                "generation", retry_messages
            )
            if task_ctx is not None:
                task_ctx.update_progress(
                    1,
                    2,
                    "已获取纠偏重试结果，正在执行二次刚性校验",
                    stage_name="exam_spec_stage",
                    token_delta=_usage_to_token_delta(retry_usage),
                )

            items = _parse_spec_items_from_payload(retry_payload, blueprint, unit_meta_by_id)
            self.validate_spec_table(
                items,
                blueprint,
                deduped_unit_ids,
                unit_to_textbook=unit_to_textbook,
            )

        self._persist_spec_table(exam_record["id"], items, blueprint=blueprint)

        if task_ctx is not None:
            task_ctx.update_progress(
                2,
                2,
                f"双向细目表校验通过并已落库（共 {len(items)} 条目）",
                stage_name="exam_spec_stage",
                checkpoint={
                    "exam_id": exam_record["id"],
                    "spec_item_count": len(items),
                },
            )
        return items

    def save_spec_table(
        self,
        exam_id: str,
        items: list[SpecTableItem],
    ) -> list[SpecTableItem]:
        """供前端人工调整双向细目表后执行刚性校验并持久化保存。"""
        exam_record = load_exam_record_with_units(self._db, exam_id)
        unit_ids: list[str] = exam_record["unit_ids"]
        if not unit_ids:
            raise SpecValidationError("试卷尚未关联任何教材单元，无法保存双向细目表")

        validated_items: list[SpecTableItem] = []
        unit_book_map = {
            str(u["unit_id"]): str(u["textbook_id"]) for u in exam_record["source_units"]
        }
        for idx, raw_item in enumerate(items, start=1):
            try:
                item = (
                    raw_item
                    if isinstance(raw_item, SpecTableItem)
                    else SpecTableItem.model_validate(raw_item)
                )
            except (ValidationError, ValueError) as exc:
                raise SpecValidationError(f"第 {idx} 条细目表数据格式非法: {exc}") from exc
            validated_items.append(item)

        self.validate_spec_table(
            validated_items,
            exam_record["blueprint"],
            unit_ids,
            unit_to_textbook=unit_book_map,
        )
        self._persist_spec_table(exam_record["id"], validated_items)
        return validated_items
