"""分大题智能命题引擎：支持普通单题、共享材料题组、英语听力脚本、复杂配图提示与 SVG 消毒入库。"""

from __future__ import annotations

import json
import uuid
from typing import Any

from app.db.connection import DatabaseManager
from app.diagram import DiagramManager
from app.exam.models import (
    SCORE_TOLERANCE,
    SpecTableItem,
    apply_pending_svg_assets,
    extract_first_present_str,
    load_exam_record_with_units,
    normalize_knowledge_tags,
    normalize_options_list,
    recalculate_exam_total_score_in_conn,
    renumber_exam_questions_in_conn,
    resolve_figure_payload,
    resolve_group_type,
    usage_to_token_delta,
)
from app.exam.scope_planner import ScopePlanner
from app.knowledge import KnowledgeEngine
from app.llm import LLMRouter, TokenUsage
from app.tasks import TaskContext


def _extract_section_entries(
    raw_payload: dict[str, Any] | list[Any],
    expected_specs: list[SpecTableItem],
) -> list[dict[str, Any]]:
    """从大模型返回 JSON 中提取与细目表大题条目一一对应的题目/题组字典列表。"""
    if isinstance(raw_payload, list):
        entries = [item for item in raw_payload if isinstance(item, dict)]
        if len(entries) != len(raw_payload):
            raise ValueError("大模型返回的命题列表元素必须全部为 JSON 对象")
        return entries

    if not isinstance(raw_payload, dict):
        raise ValueError("大模型返回的大题命题根节点必须为 JSON 对象或数组")

    # 优先匹配统一顺序列表字段 items / entries
    for key in ("items", "entries", "data"):
        candidate = raw_payload.get(key)
        if isinstance(candidate, list):
            entries = [item for item in candidate if isinstance(item, dict)]
            if len(entries) != len(candidate):
                raise ValueError(f"命题字段 '{key}' 内的元素必须全部为 JSON 对象")
            return entries

    # 兼容模型分开返回 questions 与 groups 的情况，按 item_no 或出现顺序合并
    raw_questions = raw_payload.get("questions")
    raw_groups = raw_payload.get("groups")
    if isinstance(raw_questions, list) and isinstance(raw_groups, list):
        by_no: dict[str, dict[str, Any]] = {}
        merged: list[dict[str, Any]] = []
        for entry in [*raw_questions, *raw_groups]:
            if not isinstance(entry, dict):
                raise ValueError("questions/groups 数组元素必须全部为 JSON 对象")
            item_no = str(entry.get("item_no") or "").strip()
            if item_no:
                by_no[item_no] = entry
            merged.append(entry)
        if len(by_no) == len(expected_specs) and all(spec.item_no in by_no for spec in expected_specs):
            return [by_no[spec.item_no] for spec in expected_specs]
        return merged

    if isinstance(raw_questions, list):
        entries = [item for item in raw_questions if isinstance(item, dict)]
        if len(entries) != len(raw_questions):
            raise ValueError("命题字段 'questions' 内的元素必须全部为 JSON 对象")
        return entries

    if isinstance(raw_groups, list):
        entries = [item for item in raw_groups if isinstance(item, dict)]
        if len(entries) != len(raw_groups):
            raise ValueError("命题字段 'groups' 内的元素必须全部为 JSON 对象")
        return entries

    raise ValueError("大模型返回的大题命题 JSON 中未包含有效的 items/questions/groups 列表")


def _allocate_sub_scores(
    raw_sub_items: list[dict[str, Any]],
    group_total_score: float,
) -> list[float]:
    """解析或均分题组内各子题分值，确保子题分值均为正数且之和严格对齐题组总分。"""
    count = len(raw_sub_items)
    if count <= 0:
        raise ValueError("共享材料题组必须至少包含 1 道子题")

    parsed_scores: list[float | None] = []
    for sub in raw_sub_items:
        raw_val = sub.get("score")
        if raw_val is None or isinstance(raw_val, bool):
            parsed_scores.append(None)
            continue
        try:
            numeric = float(raw_val)
        except (TypeError, ValueError):
            parsed_scores.append(None)
            continue
        parsed_scores.append(numeric if numeric > 0 else None)

    if all(val is not None for val in parsed_scores):
        concrete = [float(val) for val in parsed_scores if val is not None]
        if abs(sum(concrete) - group_total_score) <= SCORE_TOLERANCE:
            return concrete
        raise ValueError(
            f"材料题组子题分值合计 ({sum(concrete)}) 与细目表题组总分 ({group_total_score}) 不一致"
        )

    # 未显式标注各子题分值时，按题组总分等额切分并由最后一题吸收浮点尾差
    base = round(group_total_score / count, 2)
    allocated = [base for _ in range(count - 1)]
    last_score = round(group_total_score - sum(allocated), 6)
    if last_score <= 0:
        base = group_total_score / count
        allocated = [base for _ in range(count - 1)]
        last_score = group_total_score - sum(allocated)
    allocated.append(last_score)
    return allocated


def _build_section_generation_messages(
    *,
    exam_record: dict[str, Any],
    section_index: int,
    section_specs: list[SpecTableItem],
    unit_contexts: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """构造单道大题的分层命题 Prompt（注入压缩知识点、未学禁区、材料/听力与配图规范）。"""
    blueprint = exam_record["blueprint"]
    section_title = section_specs[0].section_title
    section_instructions = ""
    if 0 <= section_index < len(blueprint.sections):
        section_cfg = blueprint.sections[section_index]
        section_title = section_cfg.title
        section_instructions = section_cfg.instructions

    spec_lines: list[str] = []
    for idx, spec in enumerate(section_specs, start=1):
        mode_desc = (
            f"共享材料题组（is_grouped=true, is_listening={spec.is_listening}, 必须包含 {spec.sub_question_count} 道子题）"
            if spec.is_grouped
            else "普通单题（is_grouped=false）"
        )
        fig_desc = "允许配图（若复杂图形请标 needs_manual_image 并写 figure_hint；若基础图形可附简单干净 SVG）" if spec.allow_figure else "无需配图（figure_status='none'）"
        spec_lines.append(
            f"{idx}. item_no=\"{spec.item_no}\" | 结构={mode_desc} | 题型={spec.question_type} | "
            f"总分={spec.score} | 难度={spec.difficulty} | 考点={spec.knowledge_point} | "
            f"能力层次={spec.ability_level} | 配图策略={fig_desc}"
        )

    forbidden_topics: list[str] = list(exam_record.get("forbidden_future_topics") or [])
    forbidden_block = (
        "以下为本学期后续未学教材单元（严禁超纲禁区），命题、选项与解析均严禁涉及：\n"
        + "\n".join(f"- {topic}" for topic in forbidden_topics)
        if forbidden_topics
        else "无后续未学单元禁区。"
    )

    involved_unit_ids = {spec.unit_id for spec in section_specs}
    prioritized_contexts = [c for c in unit_contexts if c["unit_id"] in involved_unit_ids]
    if not prioritized_contexts:
        prioritized_contexts = unit_contexts
    knowledge_block = "\n\n".join(
        f"【单元：{ctx['unit_title']} (unit_id={ctx['unit_id']})】\n{ctx['summary_md']}"
        for ctx in prioritized_contexts
    )

    user_prompt = (
        f"请为试卷「{exam_record['title']}」命题第 {section_index + 1} 大题：{section_title}\n"
        f"学段：{exam_record['stage']} | 年级：{exam_record['grade']} | 学科：{exam_record['subject']} | "
        f"考试类型：{exam_record['exam_type']}\n"
        + (f"大题说明：{section_instructions}\n" if section_instructions else "")
        + "\n### 一、本大题细目表约束（必须严格逐条对应，数量与分值零偏差）\n"
        + "\n".join(spec_lines)
        + f"\n\n### 二、跨册防超纲禁区\n{forbidden_block}"
        + f"\n\n### 三、已确认教材知识点与核心内容参考\n{knowledge_block}"
        + "\n\n### 四、输出 JSON 结构与质量铁律\n"
        "请只输出严格合法的 JSON 对象 `{\"items\": [...]}`，数组长度与细目表条目一一对应：\n"
        "1. 当细目表条目为普通单题（is_grouped=false）时，输出字段：\n"
        "   - item_no, question_type, score, difficulty, knowledge_tags（字符串数组）\n"
        "   - stem_md（题干，公式一律使用配对的 $...$ 或 $$...$$）\n"
        "   - options（选择题必须提供4个无重复选项如 [\"A. ...\", \"B. ...\", \"C. ...\", \"D. ...\"]，非选择题传 []）\n"
        "   - answer_md（标准答案；选择题直接写选项字母如 \"A\"）\n"
        "   - analysis_md（清晰严谨的中文解析）\n"
        "   - scoring_rubric_md（分步评分细则）\n"
        "   - figure_status（\"none\" | \"needs_manual_image\" | \"svg_generated\"）与 figure_hint（文字配图提示）\n"
        "   - 若为简单几何/坐标系/数轴/统计图且可准确绘制，可附带 svg_content 与 figure_caption；若为复杂图形，严禁乱画 SVG，必须设为 figure_status=\"needs_manual_image\" 并写清 figure_hint！\n"
        "2. 当细目表条目为共享材料/听力题组（is_grouped=true）时，输出字段：\n"
        "   - item_no, group_type（\"listening\" | \"reading\" | \"cloze\" | \"material\"）, title\n"
        "   - material_md（阅读短文、材料文本或听力题面引导语）\n"
        "   - listening_script_md（当 is_listening=true 时必填完整英文听力原文脚本，其余传 \"\"）\n"
        "   - sub_questions（子题数组，长度必须严格等于细目表 sub_question_count，且各子题 score 之和等于本组总分；每道子题字段同上）"
    )

    return [
        {
            "role": "system",
            "content": (
                "你是精通天津中小学全学段教研与命题标准的资深命题专家。"
                "严守教学进度边界与公式 LaTeX 配对规范，严禁编造复杂图形 SVG。"
                "请只输出合法 JSON 对象，不要附加额外解释。"
            ),
        },
        {"role": "user", "content": user_prompt},
    ]


class QuestionGenerator:
    """分大题智能命题引擎：逐大题调用 generation 角色命题、消毒配图并支持断点续跑。"""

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
        """优先经 ScopePlanner 或公共查询加载试卷详情、蓝图、细目表及禁区。"""
        if self._scope_planner is not None:
            return self._scope_planner.get_exam(exam_id)
        return load_exam_record_with_units(self._db, exam_id)

    def _delete_section_figures(
        self,
        exam_id: str,
        section_index: int | None = None,
    ) -> None:
        """在开启数据库写事务前，清理指定大题（或整卷）下关联的配图资产及磁盘文件。"""
        with self._db.connect() as conn:
            if section_index is None:
                q_ids = [
                    str(r["id"])
                    for r in conn.execute(
                        "SELECT id FROM exam_questions WHERE exam_id = ?",
                        (exam_id,),
                    ).fetchall()
                ]
                g_ids = [
                    str(r["id"])
                    for r in conn.execute(
                        "SELECT id FROM exam_question_groups WHERE exam_id = ?",
                        (exam_id,),
                    ).fetchall()
                ]
            else:
                q_ids = [
                    str(r["id"])
                    for r in conn.execute(
                        "SELECT id FROM exam_questions WHERE exam_id = ? AND section_index = ?",
                        (exam_id, section_index),
                    ).fetchall()
                ]
                g_ids = [
                    str(r["id"])
                    for r in conn.execute(
                        "SELECT id FROM exam_question_groups WHERE exam_id = ? AND section_index = ?",
                        (exam_id, section_index),
                    ).fetchall()
                ]

        for qid in q_ids:
            for asset in self._diagram_manager.list_figures("question", qid):
                self._diagram_manager.delete_figure(asset["id"])
        for gid in g_ids:
            for asset in self._diagram_manager.list_figures("question_group", gid):
                self._diagram_manager.delete_figure(asset["id"])

    def _section_has_persisted_items(self, exam_id: str, section_index: int) -> bool:
        """校验数据库中指定大题是否确实存在已落库的题目记录。"""
        with self._db.connect() as conn:
            row = conn.execute(
                "SELECT 1 FROM exam_questions WHERE exam_id = ? AND section_index = ? LIMIT 1",
                (exam_id, section_index),
            ).fetchone()
        return row is not None

    def _parse_section_payload(
        self,
        raw_payload: dict[str, Any] | list[Any],
        section_index: int,
        section_specs: list[SpecTableItem],
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[tuple[str, str, str, str, int]]]:
        """解析单大题命题响应，返回 (待插入题组列表, 待插入题目列表, 待消毒SVG列表)。"""
        raw_entries = _extract_section_entries(raw_payload, section_specs)
        if len(raw_entries) != len(section_specs):
            raise ValueError(
                f"第 {section_index + 1} 大题生成的条目数量 ({len(raw_entries)}) "
                f"与细目表要求 ({len(section_specs)}) 不一致"
            )

        # 如果大题内条目均带有可匹配的 item_no，按细目表 item_no 精确对齐排序
        spec_nos = [spec.item_no for spec in section_specs]
        entry_by_no = {
            extract_first_present_str(entry, ("item_no",)): entry
            for entry in raw_entries
            if extract_first_present_str(entry, ("item_no",))
        }
        if len(entry_by_no) == len(section_specs) and all(no in entry_by_no for no in spec_nos):
            ordered_pairs = [(spec, entry_by_no[spec.item_no]) for spec in section_specs]
        else:
            ordered_pairs = list(zip(section_specs, raw_entries, strict=True))

        groups_to_insert: list[dict[str, Any]] = []
        questions_to_insert: list[dict[str, Any]] = []
        pending_svgs: list[tuple[str, str, str, str, int]] = []

        for top_sort_order, (spec, entry) in enumerate(ordered_pairs):
            if spec.is_grouped:
                raw_subs = (
                    entry["sub_questions"]
                    if "sub_questions" in entry and entry["sub_questions"] is not None
                    else entry.get("questions")
                )
                if not isinstance(raw_subs, list) or len(raw_subs) != spec.sub_question_count:
                    actual_cnt = len(raw_subs) if isinstance(raw_subs, list) else 0
                    raise ValueError(
                        f"第 {section_index + 1} 大题题组 item_no='{spec.item_no}' 要求 "
                        f"{spec.sub_question_count} 道子题，当前返回 {actual_cnt} 道"
                    )
                if not all(isinstance(s, dict) for s in raw_subs):
                    raise ValueError(f"题组 item_no='{spec.item_no}' 的 sub_questions 元素必须全为对象")

                group_id = uuid.uuid4().hex
                group_type = resolve_group_type(
                    entry.get("group_type"),
                    question_type=spec.question_type,
                    is_listening=spec.is_listening,
                )
                listening_script_md = extract_first_present_str(entry, ("listening_script_md",))
                if spec.is_listening and not listening_script_md:
                    raise ValueError(
                        f"第 {section_index + 1} 大题听力题组 item_no='{spec.item_no}' "
                        "缺少必填的听力原文脚本 listening_script_md"
                    )

                group_title = extract_first_present_str(entry, ("title",), default=spec.section_title)
                material_md = extract_first_present_str(entry, ("material_md",))

                _, _, grp_svg, grp_caption, grp_width = resolve_figure_payload(entry)
                if grp_svg:
                    pending_svgs.append(("question_group", group_id, grp_svg, grp_caption, grp_width))

                groups_to_insert.append(
                    {
                        "id": group_id,
                        "exam_id": "",  # 落库时统一填充
                        "section_index": section_index,
                        "section_title": spec.section_title,
                        "group_type": group_type,
                        "title": group_title,
                        "material_md": material_md,
                        "listening_script_md": listening_script_md,
                        "sort_order": top_sort_order,
                    }
                )

                sub_scores = _allocate_sub_scores(raw_subs, spec.score)
                for sub_idx, (sub_raw, sub_score) in enumerate(zip(raw_subs, sub_scores, strict=True)):
                    q_row, q_svg = self._build_question_row_dict(
                        raw_entry=sub_raw,
                        spec=spec,
                        section_index=section_index,
                        group_id=group_id,
                        score=sub_score,
                        sort_order=sub_idx,
                    )
                    questions_to_insert.append(q_row)
                    if q_svg is not None:
                        pending_svgs.append(q_svg)
            else:
                q_row, q_svg = self._build_question_row_dict(
                    raw_entry=entry,
                    spec=spec,
                    section_index=section_index,
                    group_id=None,
                    score=spec.score,
                    sort_order=top_sort_order,
                )
                questions_to_insert.append(q_row)
                if q_svg is not None:
                    pending_svgs.append(q_svg)

        return groups_to_insert, questions_to_insert, pending_svgs

    def _build_question_row_dict(
        self,
        *,
        raw_entry: dict[str, Any],
        spec: SpecTableItem,
        section_index: int,
        group_id: str | None,
        score: float,
        sort_order: int,
    ) -> tuple[dict[str, Any], tuple[str, str, str, str, int] | None]:
        """构建待写入 exam_questions 的字典及可选的待消毒 SVG 元组。"""
        question_id = uuid.uuid4().hex
        stem_md = extract_first_present_str(raw_entry, ("stem_md", "stem"))
        if not stem_md:
            raise ValueError(f"第 {section_index + 1} 大题存在题干 stem_md 为空的题目")

        question_type = extract_first_present_str(
            raw_entry, ("question_type",), default=spec.question_type
        )
        difficulty = extract_first_present_str(
            raw_entry, ("difficulty",), default=spec.difficulty
        ).lower()
        if difficulty not in ("easy", "medium", "hard"):
            difficulty = spec.difficulty

        raw_options = (
            raw_entry["options"]
            if "options" in raw_entry and raw_entry["options"] is not None
            else raw_entry.get("options_json")
        )
        options = normalize_options_list(raw_options)
        raw_tags = (
            raw_entry["knowledge_tags"]
            if "knowledge_tags" in raw_entry and raw_entry["knowledge_tags"] is not None
            else raw_entry.get("knowledge_tags_json")
        )
        knowledge_tags = normalize_knowledge_tags(raw_tags, fallback=spec.knowledge_point)
        answer_md = extract_first_present_str(raw_entry, ("answer_md", "answer"))
        analysis_md = extract_first_present_str(raw_entry, ("analysis_md", "analysis"))
        scoring_rubric_md = extract_first_present_str(
            raw_entry,
            ("scoring_rubric_md", "rubric"),
            default=f"答对得 {score:g} 分。",
        )

        figure_status, figure_hint, raw_svg, figure_caption, width_percent = resolve_figure_payload(raw_entry)
        pending_svg = (
            ("question", question_id, raw_svg, figure_caption, width_percent)
            if raw_svg
            else None
        )

        row_dict = {
            "id": question_id,
            "group_id": group_id,
            "section_index": section_index,
            "section_title": spec.section_title,
            "question_type": question_type,
            "score": float(score),
            "difficulty": difficulty,
            "knowledge_tags_json": json.dumps(knowledge_tags, ensure_ascii=False),
            "stem_md": stem_md,
            "options_json": json.dumps(options, ensure_ascii=False),
            "answer_md": answer_md,
            "analysis_md": analysis_md,
            "scoring_rubric_md": scoring_rubric_md,
            "figure_status": figure_status,
            "figure_hint": figure_hint,
            "sort_order": sort_order,
        }
        return row_dict, pending_svg

    def _persist_section_items(
        self,
        exam_id: str,
        section_index: int,
        groups: list[dict[str, Any]],
        questions: list[dict[str, Any]],
        pending_svgs: list[tuple[str, str, str, str, int]],
    ) -> None:
        """幂等写入单个大题的题组与题目，并在写锁外调用 DiagramManager 消毒入库 SVG。"""
        with self._db.connect() as conn:
            conn.execute("BEGIN IMMEDIATE;")
            conn.execute(
                "DELETE FROM exam_questions WHERE exam_id = ? AND section_index = ?",
                (exam_id, section_index),
            )
            conn.execute(
                "DELETE FROM exam_question_groups WHERE exam_id = ? AND section_index = ?",
                (exam_id, section_index),
            )

            for grp in groups:
                conn.execute(
                    """
                    INSERT INTO exam_question_groups (
                        id, exam_id, section_index, section_title, group_type,
                        title, material_md, listening_script_md, sort_order
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        grp["id"],
                        exam_id,
                        grp["section_index"],
                        grp["section_title"],
                        grp["group_type"],
                        grp["title"],
                        grp["material_md"],
                        grp["listening_script_md"],
                        grp["sort_order"],
                    ),
                )

            for q in questions:
                conn.execute(
                    """
                    INSERT INTO exam_questions (
                        id, exam_id, group_id, section_index, section_title, question_no,
                        question_type, score, difficulty, knowledge_tags_json, stem_md,
                        options_json, answer_md, analysis_md, scoring_rubric_md,
                        figure_status, figure_hint, audit_status, audit_notes, sort_order
                    ) VALUES (?, ?, ?, ?, ?, 1, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending', '', ?)
                    """,
                    (
                        q["id"],
                        exam_id,
                        q["group_id"],
                        q["section_index"],
                        q["section_title"],
                        q["question_type"],
                        q["score"],
                        q["difficulty"],
                        q["knowledge_tags_json"],
                        q["stem_md"],
                        q["options_json"],
                        q["answer_md"],
                        q["analysis_md"],
                        q["scoring_rubric_md"],
                        q["figure_status"],
                        q["figure_hint"],
                        q["sort_order"],
                    ),
                )

        # 事务写锁已释放后，逐一消毒 SVG 并写回题目配图状态（防嵌套 SQLite 连接死锁）
        apply_pending_svg_assets(self._db, self._diagram_manager, pending_svgs)

    async def generate_exam_questions(
        self,
        exam_id: str,
        *,
        task_ctx: TaskContext | None = None,
    ) -> dict[str, Any]:
        """按细目表大题分组命题，逐大题即时落库并更新检查点，全部完成后重排连续题号。"""
        exam_record = self._load_exam_record(exam_id)
        spec_table: list[SpecTableItem] = list(exam_record["spec_table"])
        if not spec_table:
            raise ValueError(f"试卷 {exam_record['id']} 尚未生成双向细目表，无法进行分大题命题")

        grouped_specs: dict[int, list[SpecTableItem]] = {}
        for item in spec_table:
            grouped_specs.setdefault(item.section_index, []).append(item)
        ordered_section_indices = sorted(grouped_specs.keys())
        total_sections = len(ordered_section_indices)

        # 收集整卷与细目表涉及的所有单元构建压缩知识点上下文
        context_unit_ids: list[str] = []
        seen_uids: set[str] = set()
        for uid in [*exam_record["unit_ids"], *(s.unit_id for s in spec_table)]:
            if uid and uid not in seen_uids:
                seen_uids.add(uid)
                context_unit_ids.append(uid)
        unit_contexts = (
            self._knowledge_engine.build_compressed_exam_context(context_unit_ids)
            if context_unit_ids
            else []
        )

        completed_sections: list[int] = []
        if task_ctx is not None:
            task_ctx.raise_if_cancelled()
            cp = task_ctx.get_checkpoint()
            completed_sections = [int(s) for s in cp.get("completed_sections", [])]

        completed_set = set(completed_sections)
        if not completed_set:
            # 全新开始生成时先清理旧题与旧配图资产
            self._delete_section_figures(exam_record["id"])
            with self._db.connect() as conn:
                conn.execute("BEGIN IMMEDIATE;")
                conn.execute("DELETE FROM exam_questions WHERE exam_id = ?", (exam_record["id"],))
                conn.execute("DELETE FROM exam_question_groups WHERE exam_id = ?", (exam_record["id"],))

        if task_ctx is not None:
            task_ctx.update_progress(
                0,
                total_sections,
                f"开始按 {total_sections} 个大题依次生成试卷题目",
                stage_name="exam_question_generation",
                checkpoint={"exam_id": exam_record["id"], "completed_sections": completed_sections},
            )

        total_usage = TokenUsage()
        for step_idx, sec_idx in enumerate(ordered_section_indices, start=1):
            if task_ctx is not None:
                task_ctx.raise_if_cancelled()

            sec_specs = grouped_specs[sec_idx]
            sec_title = sec_specs[0].section_title

            if sec_idx in completed_set and self._section_has_persisted_items(exam_record["id"], sec_idx):
                if task_ctx is not None:
                    task_ctx.update_progress(
                        step_idx,
                        total_sections,
                        f"第 {sec_idx + 1} 大题「{sec_title}」命中检查点，已跳过",
                        stage_name="exam_question_generation",
                        checkpoint={
                            "exam_id": exam_record["id"],
                            "completed_sections": completed_sections,
                        },
                    )
                continue

            messages = _build_section_generation_messages(
                exam_record=exam_record,
                section_index=sec_idx,
                section_specs=sec_specs,
                unit_contexts=unit_contexts,
            )
            raw_payload, usage = await self._llm_router.chat_json("generation", messages)
            total_usage.add(usage)

            groups, questions, pending_svgs = self._parse_section_payload(
                raw_payload, sec_idx, sec_specs
            )

            # 若此前有失败残留，先清理对应大题旧配图再原子写入本大题
            self._delete_section_figures(exam_record["id"], sec_idx)
            self._persist_section_items(
                exam_record["id"], sec_idx, groups, questions, pending_svgs
            )

            if sec_idx not in completed_set:
                completed_set.add(sec_idx)
                completed_sections.append(sec_idx)

            if task_ctx is not None:
                task_ctx.update_progress(
                    step_idx,
                    total_sections,
                    f"已完成第 {sec_idx + 1} 大题「{sec_title}」命题并落库",
                    stage_name="exam_question_generation",
                    checkpoint={
                        "exam_id": exam_record["id"],
                        "completed_sections": completed_sections,
                    },
                    token_delta=usage_to_token_delta(usage),
                )

        with self._db.connect() as conn:
            conn.execute("BEGIN IMMEDIATE;")
            assignments = renumber_exam_questions_in_conn(conn, exam_record["id"])
            total_score = recalculate_exam_total_score_in_conn(conn, exam_record["id"])
            group_cnt_row = conn.execute(
                "SELECT COUNT(*) AS cnt FROM exam_question_groups WHERE exam_id = ?",
                (exam_record["id"],),
            ).fetchone()
            group_count = int(group_cnt_row["cnt"]) if group_cnt_row is not None else 0
            conn.execute(
                "UPDATE exams SET status = 'generated' WHERE id = ?",
                (exam_record["id"],),
            )

        return {
            "exam_id": exam_record["id"],
            "status": "generated",
            "question_count": len(assignments),
            "group_count": group_count,
            "total_score": total_score,
            "token_usage": total_usage.model_dump(),
        }
