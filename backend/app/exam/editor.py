"""试卷精编引擎：完整详情视图、单题/题组在线编辑与联动总分、审校驱动重出、原子防拆散调序。"""

from __future__ import annotations

import json
import math
from typing import Any

from app.db.connection import DatabaseManager
from app.diagram import DiagramManager
from app.exam.models import (
    VALID_AUDIT_STATUSES,
    VALID_DIFFICULTIES,
    VALID_FIGURE_STATUSES,
    VALID_GROUP_TYPES,
    apply_pending_svg_assets,
    extract_first_present_str,
    fetch_exam_figures_map,
    load_exam_record_with_units,
    normalize_knowledge_tags,
    normalize_options_list,
    recalculate_exam_total_score_in_conn,
    renumber_exam_questions_in_conn,
    resolve_figure_payload,
    row_to_group_dict,
    row_to_question_dict,
)
from app.exam.scope_planner import ScopePlanner
from app.knowledge import KnowledgeEngine
from app.llm import LLMRouter

_ALLOWED_QUESTION_PATCH_KEYS: frozenset[str] = frozenset(
    {
        "stem_md",
        "options",
        "options_json",
        "answer_md",
        "analysis_md",
        "scoring_rubric_md",
        "score",
        "difficulty",
        "knowledge_tags",
        "knowledge_tags_json",
        "figure_status",
        "figure_hint",
        "audit_status",
        "audit_notes",
    }
)
_ALLOWED_GROUP_PATCH_KEYS: frozenset[str] = frozenset(
    {"title", "material_md", "listening_script_md", "group_type"}
)


def _coerce_non_empty_id(value: str, label: str) -> str:
    """校验并清理主键 ID。"""
    clean = (value or "").strip()
    if not clean:
        raise ValueError(f"{label} 不能为空")
    return clean


def _prepare_regenerated_question_update(
    payload: dict[str, Any],
    orig_question: dict[str, Any],
    *,
    error_prefix: str,
    has_uploaded_asset: bool = False,
) -> tuple[tuple[Any, ...], tuple[str, str, str, str, int] | None]:
    """从重出响应提取标准题目更新 SQL 参数，并抽取可选的待消毒 SVG 资产描述。"""
    new_stem = extract_first_present_str(payload, ("stem_md", "stem"))
    if not new_stem:
        raise ValueError(f"{error_prefix}的 stem_md 不能为空")

    raw_opts = (
        payload["options"]
        if "options" in payload and payload["options"] is not None
        else payload.get("options_json", orig_question["options"])
    )
    new_options = normalize_options_list(raw_opts)
    new_answer = extract_first_present_str(payload, ("answer_md", "answer"))
    new_analysis = extract_first_present_str(payload, ("analysis_md", "analysis"))
    new_rubric = extract_first_present_str(
        payload,
        ("scoring_rubric_md", "rubric"),
        default=orig_question["scoring_rubric_md"],
    )
    raw_tags = (
        payload["knowledge_tags"]
        if "knowledge_tags" in payload and payload["knowledge_tags"] is not None
        else orig_question["knowledge_tags"]
    )
    new_tags = normalize_knowledge_tags(raw_tags)
    fig_status, fig_hint, raw_svg, fig_caption, width_percent = resolve_figure_payload(payload)
    # 若该题仍挂有用户手工上传的图片且本次无新生成 SVG，保持 figure_status='uploaded' 以防状态与资产脱节
    if has_uploaded_asset and not raw_svg:
        fig_status = "uploaded"
    pending_svg = (
        ("question", orig_question["id"], raw_svg, fig_caption, width_percent)
        if raw_svg
        else None
    )
    sql_params = (
        new_stem,
        json.dumps(new_options, ensure_ascii=False),
        new_answer,
        new_analysis,
        new_rubric,
        json.dumps(new_tags, ensure_ascii=False),
        fig_status,
        fig_hint,
        orig_question["id"],
    )
    return sql_params, pending_svg


class ExamEditor:
    """试卷精编与安全调序引擎：管理单题/题组编辑、AI 重出与原子防拆散排序。"""

    def __init__(
        self,
        db: DatabaseManager,
        llm_router: LLMRouter,
        knowledge_engine: KnowledgeEngine,
        diagram_manager: DiagramManager,
        scope_planner: ScopePlanner | None = None,
    ) -> None:
        self._db = db
        self._llm_router = llm_router
        self._knowledge_engine = knowledge_engine
        self._diagram_manager = diagram_manager
        self._scope_planner = scope_planner

    def _load_exam_record(self, exam_id: str) -> dict[str, Any]:
        """加载试卷主表、蓝图、细目表及跨册源单元信息。"""
        if self._scope_planner is not None:
            return self._scope_planner.get_exam(exam_id)
        return load_exam_record_with_units(self._db, exam_id)

    def _delete_svg_assets_for_owner(self, owner_type: str, owner_id: str) -> None:
        """仅清理归属对象的旧 AI 生成 SVG 配图资产，保留用户手工上传图片。"""
        for asset in self._diagram_manager.list_figures(owner_type, owner_id):
            if asset.get("source_type") == "svg":
                self._diagram_manager.delete_figure(asset["id"])

    def _fetch_question_row(self, question_id: str) -> dict[str, Any]:
        """按 ID 查询单道题目并附带挂接的配图资产列表。"""
        clean_id = _coerce_non_empty_id(question_id, "题目 ID question_id")
        with self._db.connect() as conn:
            row = conn.execute(
                "SELECT * FROM exam_questions WHERE id = ?",
                (clean_id,),
            ).fetchone()
            if row is None:
                raise ValueError(f"题目不存在: {clean_id}")
            q_figs, _ = fetch_exam_figures_map(conn, [clean_id], [])
        return row_to_question_dict(row, q_figs.get(clean_id, []))

    def _fetch_group_with_questions(self, group_id: str) -> dict[str, Any]:
        """按 ID 查询共享材料题组、全部下属子题及挂接配图资产。"""
        clean_id = _coerce_non_empty_id(group_id, "题组 ID group_id")
        with self._db.connect() as conn:
            grp_row = conn.execute(
                "SELECT * FROM exam_question_groups WHERE id = ?",
                (clean_id,),
            ).fetchone()
            if grp_row is None:
                raise ValueError(f"共享材料题组不存在: {clean_id}")
            child_rows = conn.execute(
                """
                SELECT * FROM exam_questions
                WHERE group_id = ?
                ORDER BY sort_order ASC, question_no ASC, rowid ASC
                """,
                (clean_id,),
            ).fetchall()
            child_ids = [str(r["id"]) for r in child_rows]
            q_figs, g_figs = fetch_exam_figures_map(conn, child_ids, [clean_id])

        children = [
            row_to_question_dict(r, q_figs.get(str(r["id"]), [])) for r in child_rows
        ]
        return row_to_group_dict(grp_row, g_figs.get(clean_id, []), questions=children)

    def _build_knowledge_context_text(self, exam_record: dict[str, Any]) -> str:
        """为重出单题或题组构造压缩知识点上下文文本。"""
        unit_ids = list(exam_record.get("unit_ids") or [])
        if not unit_ids:
            return "暂无关联教材单元讲义。"
        contexts = self._knowledge_engine.build_compressed_exam_context(unit_ids)
        return "\n\n".join(
            f"【{ctx['unit_title']}】\n{ctx['summary_md']}" for ctx in contexts
        )

    def get_exam_detail(self, exam_id: str) -> dict[str, Any]:
        """返回完整试卷详情：元信息、关联单元、按大题分组的顶层项（单题/题组）与挂接配图资产。"""
        exam_record = self._load_exam_record(exam_id)
        clean_exam_id = exam_record["id"]

        with self._db.connect() as conn:
            group_rows = conn.execute(
                """
                SELECT * FROM exam_question_groups
                WHERE exam_id = ?
                ORDER BY section_index ASC, sort_order ASC, rowid ASC
                """,
                (clean_exam_id,),
            ).fetchall()
            question_rows = conn.execute(
                """
                SELECT * FROM exam_questions
                WHERE exam_id = ?
                ORDER BY section_index ASC, sort_order ASC, question_no ASC, rowid ASC
                """,
                (clean_exam_id,),
            ).fetchall()
            q_ids = [str(r["id"]) for r in question_rows]
            g_ids = [str(r["id"]) for r in group_rows]
            q_figs, g_figs = fetch_exam_figures_map(conn, q_ids, g_ids)

        questions = [
            row_to_question_dict(r, q_figs.get(str(r["id"]), [])) for r in question_rows
        ]
        children_by_group: dict[str, list[dict[str, Any]]] = {}
        for q in questions:
            if q["group_id"] is not None:
                children_by_group.setdefault(q["group_id"], []).append(q)
        for child_list in children_by_group.values():
            child_list.sort(key=lambda item: (item["sort_order"], item["question_no"]))

        groups = [
            row_to_group_dict(
                r,
                g_figs.get(str(r["id"]), []),
                questions=children_by_group.get(str(r["id"]), []),
            )
            for r in group_rows
        ]

        blueprint = exam_record["blueprint"]
        section_indices = sorted(
            {idx for idx in range(len(blueprint.sections))}
            | {g["section_index"] for g in groups}
            | {q["section_index"] for q in questions}
        )

        sections_payload: list[dict[str, Any]] = []
        ordered_flat_questions: list[dict[str, Any]] = []
        for sec_idx in section_indices:
            sec_title = (
                blueprint.sections[sec_idx].title
                if 0 <= sec_idx < len(blueprint.sections)
                else ""
            )
            top_items: list[tuple[int, int, dict[str, Any]]] = []
            for q in questions:
                if q["section_index"] == sec_idx and q["group_id"] is None:
                    if not sec_title:
                        sec_title = q["section_title"]
                    top_items.append(
                        (
                            q["sort_order"],
                            0,
                            {
                                "kind": "question",
                                "id": q["id"],
                                "sort_order": q["sort_order"],
                                "question": q,
                            },
                        )
                    )
            for g in groups:
                if g["section_index"] == sec_idx:
                    if not sec_title:
                        sec_title = g["section_title"]
                    top_items.append(
                        (
                            g["sort_order"],
                            1,
                            {
                                "kind": "group",
                                "id": g["id"],
                                "sort_order": g["sort_order"],
                                "group": g,
                                "questions": g["questions"],
                            },
                        )
                    )
            top_items.sort(key=lambda entry: (entry[0], entry[1]))
            rendered_items = [entry[2] for entry in top_items]
            for item in rendered_items:
                if item["kind"] == "question":
                    ordered_flat_questions.append(item["question"])
                else:
                    ordered_flat_questions.extend(item["questions"])

            sections_payload.append(
                {
                    "section_index": sec_idx,
                    "section_title": sec_title,
                    "items": rendered_items,
                }
            )

        return {
            **exam_record,
            "sections": sections_payload,
            "groups": groups,
            "questions": ordered_flat_questions,
        }

    def update_question(self, question_id: str, patch: dict[str, Any]) -> dict[str, Any]:
        """更新单道题目内容/分值/配图状态/审校确认，并实时联动重算 exams.total_score。"""
        clean_id = _coerce_non_empty_id(question_id, "题目 ID question_id")
        if not isinstance(patch, dict) or not patch:
            raise ValueError("更新内容 patch 必须为非空字典")

        unknown_keys = sorted(set(patch.keys()) - _ALLOWED_QUESTION_PATCH_KEYS)
        if unknown_keys:
            raise ValueError(f"不允许直接修改题目受保护或未知字段: {', '.join(unknown_keys)}")

        assignments: list[str] = []
        params: list[Any] = []

        for key in ("stem_md", "answer_md", "analysis_md", "scoring_rubric_md", "figure_hint", "audit_notes"):
            if key in patch:
                val = patch[key]
                if val is None or isinstance(val, bool):
                    raise ValueError(f"字段 '{key}' 必须为字符串")
                assignments.append(f"{key} = ?")
                params.append(str(val))

        if "options" in patch or "options_json" in patch:
            raw_opts = patch["options"] if "options" in patch else patch["options_json"]
            normalized_opts = normalize_options_list(raw_opts)
            assignments.append("options_json = ?")
            params.append(json.dumps(normalized_opts, ensure_ascii=False))

        if "knowledge_tags" in patch or "knowledge_tags_json" in patch:
            raw_tags = (
                patch["knowledge_tags"]
                if "knowledge_tags" in patch
                else patch["knowledge_tags_json"]
            )
            normalized_tags = normalize_knowledge_tags(raw_tags)
            assignments.append("knowledge_tags_json = ?")
            params.append(json.dumps(normalized_tags, ensure_ascii=False))

        if "score" in patch:
            raw_score = patch["score"]
            if isinstance(raw_score, bool):
                raise ValueError("分值 score 不能为布尔值")
            try:
                numeric_score = float(raw_score)
            except (TypeError, ValueError) as exc:
                raise ValueError(f"分值 score 必须为数字: {raw_score!r}") from exc
            if not math.isfinite(numeric_score) or numeric_score <= 0:
                raise ValueError(f"分值 score 必须大于 0，当前为: {numeric_score}")
            assignments.append("score = ?")
            params.append(numeric_score)

        if "difficulty" in patch:
            diff = str(patch["difficulty"] or "").strip().lower()
            if diff not in VALID_DIFFICULTIES:
                raise ValueError(f"不支持的难度值 '{patch['difficulty']}'，仅允许 easy/medium/hard")
            assignments.append("difficulty = ?")
            params.append(diff)

        if "figure_status" in patch:
            fig_st = str(patch["figure_status"] or "").strip().lower()
            if fig_st not in VALID_FIGURE_STATUSES:
                raise ValueError(f"非法的配图状态 figure_status: '{patch['figure_status']}'")
            assignments.append("figure_status = ?")
            params.append(fig_st)

        if "audit_status" in patch:
            audit_st = str(patch["audit_status"] or "").strip().lower()
            if audit_st not in VALID_AUDIT_STATUSES:
                raise ValueError(f"非法的审校状态 audit_status: '{patch['audit_status']}'")
            assignments.append("audit_status = ?")
            params.append(audit_st)

        if not assignments:
            raise ValueError("未提供任何有效的题目更新字段")

        with self._db.connect() as conn:
            conn.execute("BEGIN IMMEDIATE;")
            existing = conn.execute(
                "SELECT id, exam_id FROM exam_questions WHERE id = ?",
                (clean_id,),
            ).fetchone()
            if existing is None:
                raise ValueError(f"题目不存在: {clean_id}")

            exam_id = str(existing["exam_id"])
            sql = f"UPDATE exam_questions SET {', '.join(assignments)} WHERE id = ?"
            conn.execute(sql, (*params, clean_id))
            new_total_score = recalculate_exam_total_score_in_conn(conn, exam_id)

        updated = self._fetch_question_row(clean_id)
        updated["exam_total_score"] = new_total_score
        return updated

    def update_group(self, group_id: str, patch: dict[str, Any]) -> dict[str, Any]:
        """更新共享材料题组的标题、材料正文、英语听力原文脚本或类型。"""
        clean_id = _coerce_non_empty_id(group_id, "题组 ID group_id")
        if not isinstance(patch, dict) or not patch:
            raise ValueError("更新内容 patch 必须为非空字典")

        unknown_keys = sorted(set(patch.keys()) - _ALLOWED_GROUP_PATCH_KEYS)
        if unknown_keys:
            raise ValueError(f"不允许直接修改题组受保护或未知字段: {', '.join(unknown_keys)}")

        assignments: list[str] = []
        params: list[Any] = []
        for key in ("title", "material_md", "listening_script_md"):
            if key in patch:
                val = patch[key]
                if val is None or isinstance(val, bool):
                    raise ValueError(f"字段 '{key}' 必须为字符串")
                assignments.append(f"{key} = ?")
                params.append(str(val))

        if "group_type" in patch:
            gt = str(patch["group_type"] or "").strip().lower()
            if gt not in VALID_GROUP_TYPES:
                raise ValueError(f"非法的题组类型 group_type: '{patch['group_type']}'")
            assignments.append("group_type = ?")
            params.append(gt)

        if not assignments:
            raise ValueError("未提供任何有效的题组更新字段")

        with self._db.connect() as conn:
            conn.execute("BEGIN IMMEDIATE;")
            cursor = conn.execute(
                f"UPDATE exam_question_groups SET {', '.join(assignments)} WHERE id = ?",
                (*params, clean_id),
            )
            if cursor.rowcount == 0:
                raise ValueError(f"共享材料题组不存在: {clean_id}")

        return self._fetch_group_with_questions(clean_id)

    async def regenerate_question(
        self,
        question_id: str,
        instruction: str = "",
    ) -> dict[str, Any]:
        """依据原考点、审校意见与用户修订指令重写单题并重置 audit_status = 'pending'。"""
        current_q = self._fetch_question_row(question_id)
        exam_record = self._load_exam_record(current_q["exam_id"])
        group_ctx = (
            self._fetch_group_with_questions(current_q["group_id"])
            if current_q["group_id"] is not None
            else None
        )

        knowledge_text = self._build_knowledge_context_text(exam_record)
        forbidden_topics = list(exam_record.get("forbidden_future_topics") or [])
        forbidden_block = (
            "\n".join(f"- {t}" for t in forbidden_topics)
            if forbidden_topics
            else "无未学禁区。"
        )

        prompt_parts = [
            f"请重新编写试卷「{exam_record['title']}」第 {current_q['question_no']} 题。",
            f"学段：{exam_record['stage']} | 年级：{exam_record['grade']} | 学科：{exam_record['subject']} | "
            f"题型：{current_q['question_type']} | 分值：{current_q['score']:g} 分 | 难度：{current_q['difficulty']}",
            f"原考点标签：{', '.join(current_q['knowledge_tags'])}",
        ]
        if group_ctx is not None:
            prompt_parts.append(
                f"### 所属共享材料上下文（不得与材料矛盾）\n标题：{group_ctx['title']}\n"
                f"材料：{group_ctx['material_md']}\n"
                + (
                    f"听力原文：{group_ctx['listening_script_md']}\n"
                    if group_ctx["listening_script_md"]
                    else ""
                )
            )
        prompt_parts.append(
            f"### 原题内容（供参考避错）\n题干：{current_q['stem_md']}\n"
            f"选项：{json.dumps(current_q['options'], ensure_ascii=False)}\n"
            f"原答案：{current_q['answer_md']}\n原解析：{current_q['analysis_md']}"
        )
        if current_q["audit_notes"] or current_q["audit_status"] != "pending":
            prompt_parts.append(
                f"### 审校反馈意见（当前状态：{current_q['audit_status']}）\n"
                f"{current_q['audit_notes'] or '无附加说明'}"
            )
        if instruction and instruction.strip():
            prompt_parts.append(f"### 用户修改指令\n{instruction.strip()}")

        prompt_parts.append(f"### 跨册防超纲禁区\n{forbidden_block}")
        prompt_parts.append(f"### 教材核心知识点参考\n{knowledge_text}")
        prompt_parts.append(
            "### 输出要求\n"
            "请只输出严格合法的 JSON 对象，包含字段：stem_md, options（选择题4项列表，否则 []）, "
            "answer_md, analysis_md, scoring_rubric_md, knowledge_tags, figure_status, figure_hint, "
            "以及可选 svg_content, figure_caption。公式使用配对的 $...$ 或 $$...$$。"
        )

        messages = [
            {
                "role": "system",
                "content": (
                    "你是资深中小学教研命题专家，擅长根据审校意见与修改要求精准重写单道试题，"
                    "确保答案绝对正确、无逻辑矛盾、不超纲且格式严格合规。只输出合法 JSON 对象。"
                ),
            },
            {"role": "user", "content": "\n\n".join(prompt_parts)},
        ]

        payload, _ = await self._llm_router.chat_json("generation", messages)
        if not isinstance(payload, dict):
            raise ValueError("大模型重出单题返回结果必须为 JSON 对象")

        self._delete_svg_assets_for_owner("question", current_q["id"])
        has_uploaded = any(
            asset.get("source_type") == "upload"
            for asset in self._diagram_manager.list_figures("question", current_q["id"])
        )
        sql_params, pending_svg = _prepare_regenerated_question_update(
            payload,
            current_q,
            error_prefix="大模型重出单题返回",
            has_uploaded_asset=has_uploaded,
        )

        with self._db.connect() as conn:
            conn.execute("BEGIN IMMEDIATE;")
            conn.execute(
                """
                UPDATE exam_questions
                SET stem_md = ?,
                    options_json = ?,
                    answer_md = ?,
                    analysis_md = ?,
                    scoring_rubric_md = ?,
                    knowledge_tags_json = ?,
                    figure_status = ?,
                    figure_hint = ?,
                    audit_status = 'pending',
                    audit_notes = ''
                WHERE id = ?
                """,
                sql_params,
            )

        if pending_svg is not None:
            apply_pending_svg_assets(self._db, self._diagram_manager, [pending_svg])

        return self._fetch_question_row(current_q["id"])

    async def regenerate_group(
        self,
        group_id: str,
        instruction: str = "",
    ) -> dict[str, Any]:
        """整组重出共享材料/听力原文脚本及全部下属子题，严格保持原题量与各子题分值不变。"""
        current_group = self._fetch_group_with_questions(group_id)
        children = list(current_group["questions"])
        if not children:
            raise ValueError(f"共享材料题组 {group_id} 下没有子题，无法整组重出")

        exam_record = self._load_exam_record(current_group["exam_id"])
        knowledge_text = self._build_knowledge_context_text(exam_record)
        forbidden_topics = list(exam_record.get("forbidden_future_topics") or [])
        forbidden_block = (
            "\n".join(f"- {t}" for t in forbidden_topics)
            if forbidden_topics
            else "无未学禁区。"
        )

        sub_reqs = "\n".join(
            f"- 子题 {idx}（第 {c['question_no']} 题）：题型={c['question_type']}, 分值={c['score']:g}, "
            f"难度={c['difficulty']}, 考点={', '.join(c['knowledge_tags'])}"
            + (f", 原审校意见={c['audit_notes']}" if c["audit_notes"] else "")
            for idx, c in enumerate(children, start=1)
        )

        is_listening = current_group["group_type"] == "listening"
        prompt_parts = [
            f"请为试卷「{exam_record['title']}」整组重出共享材料题组（原题组类型：{current_group['group_type']}）。",
            f"学段：{exam_record['stage']} | 年级：{exam_record['grade']} | 学科：{exam_record['subject']}",
            f"### 子题数量与分值约束（必须严格产出 {len(children)} 道子题）\n{sub_reqs}",
            f"### 原题组材料参考\n标题：{current_group['title']}\n材料：{current_group['material_md']}\n"
            + (
                f"原听力原文：{current_group['listening_script_md']}\n"
                if current_group["listening_script_md"]
                else ""
            ),
        ]
        if instruction and instruction.strip():
            prompt_parts.append(f"### 用户整组重出指令\n{instruction.strip()}")
        prompt_parts.append(f"### 跨册防超纲禁区\n{forbidden_block}")
        prompt_parts.append(f"### 教材核心知识点参考\n{knowledge_text}")
        prompt_parts.append(
            "### 输出要求\n"
            "请只输出严格合法的 JSON 对象，包含：\n"
            "- title: 题组标题\n"
            "- material_md: 共享材料或导语正文\n"
            + (
                "- listening_script_md: 完整英语听力原文脚本（必填非空）\n"
                if is_listening
                else "- listening_script_md: \"\"\n"
            )
            + f"- sub_questions: 长度为 {len(children)} 的数组，每题包含 stem_md, options, answer_md, analysis_md, scoring_rubric_md, knowledge_tags, figure_status, figure_hint, 可选 svg_content"
        )

        messages = [
            {
                "role": "system",
                "content": (
                    "你是资深中小学教研命题专家，擅长整组编写材料阅读、完形填空与英语听力题组。"
                    "确保材料与所有子题严密配合、数量精确匹配、绝不超纲。只输出合法 JSON 对象。"
                ),
            },
            {"role": "user", "content": "\n\n".join(prompt_parts)},
        ]

        payload, _ = await self._llm_router.chat_json("generation", messages)
        if not isinstance(payload, dict):
            raise ValueError("大模型整组重出返回结果必须为 JSON 对象")

        raw_subs = (
            payload["sub_questions"]
            if "sub_questions" in payload and payload["sub_questions"] is not None
            else payload.get("questions")
        )
        if not isinstance(raw_subs, list) or len(raw_subs) != len(children):
            actual_cnt = len(raw_subs) if isinstance(raw_subs, list) else 0
            raise ValueError(
                f"整组重出要求产出 {len(children)} 道子题，大模型实际返回 {actual_cnt} 道"
            )
        if not all(isinstance(item, dict) for item in raw_subs):
            raise ValueError("整组重出的 sub_questions 元素必须全部为 JSON 对象")

        new_title = extract_first_present_str(
            payload, ("title",), default=current_group["title"]
        )
        new_material = extract_first_present_str(payload, ("material_md",))
        new_script = extract_first_present_str(payload, ("listening_script_md",))
        if is_listening and not new_script:
            raise ValueError("英语听力题组整组重出时，listening_script_md 不能为空")

        # 清理题组与旧子题的 AI SVG 资产
        self._delete_svg_assets_for_owner("question_group", current_group["id"])
        for child in children:
            self._delete_svg_assets_for_owner("question", child["id"])

        pending_svgs: list[tuple[str, str, str, str, int]] = []
        _, _, grp_svg, grp_caption, grp_width = resolve_figure_payload(payload)
        if grp_svg:
            pending_svgs.append(
                ("question_group", current_group["id"], grp_svg, grp_caption, grp_width)
            )

        sub_updates: list[tuple[Any, ...]] = []
        for orig_child, new_sub in zip(children, raw_subs, strict=True):
            child_has_upload = any(
                asset.get("source_type") == "upload"
                for asset in self._diagram_manager.list_figures("question", orig_child["id"])
            )
            params, sub_svg = _prepare_regenerated_question_update(
                new_sub,
                orig_child,
                error_prefix=f"整组重出子题（第 {orig_child['question_no']} 题）",
                has_uploaded_asset=child_has_upload,
            )
            sub_updates.append(params)
            if sub_svg is not None:
                pending_svgs.append(sub_svg)

        with self._db.connect() as conn:
            conn.execute("BEGIN IMMEDIATE;")
            conn.execute(
                """
                UPDATE exam_question_groups
                SET title = ?, material_md = ?, listening_script_md = ?
                WHERE id = ?
                """,
                (new_title, new_material, new_script, current_group["id"]),
            )
            for params in sub_updates:
                conn.execute(
                    """
                    UPDATE exam_questions
                    SET stem_md = ?,
                        options_json = ?,
                        answer_md = ?,
                        analysis_md = ?,
                        scoring_rubric_md = ?,
                        knowledge_tags_json = ?,
                        figure_status = ?,
                        figure_hint = ?,
                        audit_status = 'pending',
                        audit_notes = ''
                    WHERE id = ?
                    """,
                    params,
                )

        # 在写锁外部安全消毒写入新 SVG
        apply_pending_svg_assets(self._db, self._diagram_manager, pending_svgs)

        return self._fetch_group_with_questions(current_group["id"])

    def reorder_section_items(
        self,
        exam_id: str,
        section_index: int,
        ordered_entries: list[dict[str, str]],
    ) -> list[dict[str, Any]]:
        """以大题内顶层单题或整组材料题组为原子单位安全重排，严禁拆散 group_id 子题，并重排全卷连续题号。"""
        clean_exam_id = _coerce_non_empty_id(exam_id, "试卷 ID exam_id")
        if isinstance(section_index, bool) or not isinstance(section_index, int) or section_index < 0:
            raise ValueError(f"大题索引 section_index 必须为非负整数: {section_index!r}")
        if not isinstance(ordered_entries, list):
            raise ValueError("ordered_entries 必须为包含 {'kind': 'question'|'group', 'id': ...} 的列表")

        # 确认试卷存在
        self._load_exam_record(clean_exam_id)

        with self._db.connect() as conn:
            top_q_rows = conn.execute(
                """
                SELECT id FROM exam_questions
                WHERE exam_id = ? AND section_index = ? AND group_id IS NULL
                """,
                (clean_exam_id, section_index),
            ).fetchall()
            top_g_rows = conn.execute(
                """
                SELECT id FROM exam_question_groups
                WHERE exam_id = ? AND section_index = ?
                """,
                (clean_exam_id, section_index),
            ).fetchall()
            grouped_child_rows = conn.execute(
                """
                SELECT id, group_id FROM exam_questions
                WHERE exam_id = ? AND group_id IS NOT NULL
                """,
                (clean_exam_id,),
            ).fetchall()

        top_question_ids = {str(r["id"]) for r in top_q_rows}
        top_group_ids = {str(r["id"]) for r in top_g_rows}
        grouped_child_map = {str(r["id"]): str(r["group_id"]) for r in grouped_child_rows}

        expected_pairs: set[tuple[str, str]] = {("question", qid) for qid in top_question_ids} | {
            ("group", gid) for gid in top_group_ids
        }
        if not expected_pairs:
            raise ValueError(f"试卷 {clean_exam_id} 第 {section_index + 1} 大题不包含任何可排序顶层项")

        normalized_entries: list[tuple[str, str]] = []
        seen_pairs: set[tuple[str, str]] = set()
        for idx, raw_entry in enumerate(ordered_entries):
            if not isinstance(raw_entry, dict):
                raise ValueError(f"第 {idx + 1} 个排序条目必须为字典对象")
            kind = str(raw_entry.get("kind") or "").strip()
            item_id = str(raw_entry.get("id") or "").strip()
            if kind not in ("question", "group"):
                raise ValueError(f"非法的条目类型 kind='{kind}'，仅允许 'question' 或 'group'")
            if not item_id:
                raise ValueError(f"第 {idx + 1} 个排序条目的 id 不能为空")

            # 钉死 Review Focus #4 后半：严禁将属于共享材料题组的子题拆散为独立单题
            if kind == "question" and item_id in grouped_child_map:
                raise ValueError(
                    f"禁止将隶属于共享材料题组（group_id={grouped_child_map[item_id]}）的子题 "
                    f"'{item_id}' 拆散作为独立单题移动，必须整组移动"
                )

            pair = (kind, item_id)
            if pair in seen_pairs:
                raise ValueError(f"排序列表存在重复顶层项: {kind} '{item_id}'")
            if pair not in expected_pairs:
                raise ValueError(
                    f"排序条目 {kind} '{item_id}' 不属于试卷 {clean_exam_id} 第 {section_index + 1} 大题的顶层项"
                )
            seen_pairs.add(pair)
            normalized_entries.append(pair)

        missing_pairs = expected_pairs - seen_pairs
        if missing_pairs:
            missing_desc = ", ".join(f"{k}:{i}" for k, i in sorted(missing_pairs))
            raise ValueError(
                f"排序条目必须完整覆盖本大题全部顶层项，当前遗漏: {missing_desc}"
            )

        # 全部校验通过后开启事务原子更新排序与全卷连续题号
        with self._db.connect() as conn:
            conn.execute("BEGIN IMMEDIATE;")
            for new_order, (kind, item_id) in enumerate(normalized_entries):
                if kind == "question":
                    conn.execute(
                        "UPDATE exam_questions SET sort_order = ? WHERE id = ?",
                        (new_order, item_id),
                    )
                else:
                    conn.execute(
                        "UPDATE exam_question_groups SET sort_order = ? WHERE id = ?",
                        (new_order, item_id),
                    )
            renumber_exam_questions_in_conn(conn, clean_exam_id)

        detail = self.get_exam_detail(clean_exam_id)
        for sec in detail["sections"]:
            if sec["section_index"] == section_index:
                return sec["items"]
        return []
