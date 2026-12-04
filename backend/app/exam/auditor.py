"""独立二次验算与程序规则校验引擎：严禁透传原标答解析的独立重解核验与 LaTeX/分值/选项校验。"""

from __future__ import annotations

import json
import math
import re
from typing import Any

from app.db.connection import DatabaseManager
from app.exam.models import (
    SCORE_TOLERANCE,
    check_latex_delimiters,
    coerce_bool_value,
    extract_first_present_str,
    is_choice_question_type,
    load_exam_record_with_units,
    row_to_group_dict,
    row_to_question_dict,
    strip_option_prefix,
    usage_to_token_delta,
)
from app.exam.scope_planner import ScopePlanner
from app.llm import LLMRouter, TokenUsage
from app.tasks import TaskContext

_TRUE_TOKENS: frozenset[str] = frozenset({"true", "t", "1", "正确", "对", "是", "√"})
_FALSE_TOKENS: frozenset[str] = frozenset({"false", "f", "0", "错误", "错", "否", "×"})
_WRITING_SKIP_TOKENS: frozenset[str] = frozenset({"略", "参考范文略", "见评分标准"})
_ANSWER_PREFIX_RE = re.compile(r"^(?:参考答案|标准答案|答案|答|解)\s*[:：]\s*")
_FRACTION_RE = re.compile(r"^\s*([+-]?\d+)\s*/\s*(\d+)\s*$")
_LATEX_FRAC_RE = re.compile(r"^\s*([+-]?)\\d?frac\{([^{}]+)\}\{([^{}]+)\}\s*$")


def _extract_choice_letters(text: str, *, allow_multi: bool) -> str | None:
    """从选择类题目答案字符串中抽取标准大写选项字母，无法确定时返回 None。"""
    cleaned = _ANSWER_PREFIX_RE.sub("", (text or "").strip())
    cleaned = cleaned.strip("$").strip()
    if not cleaned:
        return None

    # 匹配如 "A", "A.", "选B", "(C)" 等明确选项表达
    single_match = re.fullmatch(
        r"(?:选|答案为|选项)?\s*\(?([A-Ha-h])\)?(?:[.)、:：\s].*)?",
        cleaned,
        flags=re.DOTALL,
    )
    if single_match and not allow_multi:
        return single_match.group(1).upper()

    if allow_multi:
        compact = re.sub(r"[\s,，、;；.]+", "", cleaned)
        if re.fullmatch(r"[A-Ha-h]+", compact):
            return "".join(sorted(set(compact.upper())))

    if not allow_multi and len(cleaned) == 1 and cleaned.upper() in "ABCDEFGH":
        return cleaned.upper()
    return None


def _try_parse_numeric(text: str) -> float | None:
    """尝试将简短数字、小数或常见分式（1/2、\\frac{1}{2}）解析为浮点数用于等价比对。"""
    cleaned = text.strip().strip("$").strip()
    if not cleaned:
        return None
    frac_match = _FRACTION_RE.match(cleaned)
    if frac_match:
        num, den = int(frac_match.group(1)), int(frac_match.group(2))
        if den != 0:
            return num / den
    latex_frac = _LATEX_FRAC_RE.match(cleaned)
    if latex_frac:
        sign = -1.0 if latex_frac.group(1) == "-" else 1.0
        try:
            num = float(latex_frac.group(2))
            den = float(latex_frac.group(3))
            if den != 0:
                return sign * (num / den)
        except ValueError:
            pass
    try:
        val = float(cleaned)
        return val if math.isfinite(val) else None
    except ValueError:
        return None


def _normalize_general_answer(text: str) -> str:
    """将一般文本或数学公式答案规范化为去空白、全角转半角的紧致字符串。"""
    cleaned = _ANSWER_PREFIX_RE.sub("", (text or "").strip())
    cleaned = cleaned.replace("（", "(").replace("）", ")").replace("，", ",").replace("＝", "=")
    cleaned = cleaned.strip("$").strip()
    cleaned = re.sub(r"\s+", "", cleaned).lower()
    return cleaned


def _compare_answers(
    question_type: str,
    original_answer: str,
    independent_answer: str,
    *,
    has_options: bool = False,
) -> bool | None:
    """比对独立重算答案与原答案：一致返回 True，确定不一致返回 False，需二轮语义核对返回 None。"""
    orig = (original_answer or "").strip()
    indep = (independent_answer or "").strip()
    qt = (question_type or "").strip().lower()

    # 写作题属于开放式主观题，通常无唯一客观答案；优先豁免答案字符串比对，避免因 independent_answer="" 误标 warning
    if qt == "writing":
        return True

    if not indep:
        return None

    if is_choice_question_type(qt) or has_options:
        is_multi = "multi" in qt
        orig_letters = _extract_choice_letters(orig, allow_multi=is_multi)
        indep_letters = _extract_choice_letters(indep, allow_multi=is_multi)
        if orig_letters is not None and indep_letters is not None:
            return orig_letters == indep_letters
        return _normalize_general_answer(orig) == _normalize_general_answer(indep)

    if qt == "true_false":
        norm_orig = _normalize_general_answer(orig)
        norm_indep = _normalize_general_answer(indep)
        orig_bool = True if norm_orig in _TRUE_TOKENS else (False if norm_orig in _FALSE_TOKENS else None)
        indep_bool = True if norm_indep in _TRUE_TOKENS else (False if norm_indep in _FALSE_TOKENS else None)
        if orig_bool is not None and indep_bool is not None:
            return orig_bool == indep_bool
        return norm_orig == norm_indep

    norm_orig = _normalize_general_answer(orig)
    norm_indep = _normalize_general_answer(indep)
    if norm_orig == norm_indep:
        return True

    num_orig = _try_parse_numeric(orig)
    num_indep = _try_parse_numeric(indep)
    if num_orig is not None and num_indep is not None:
        return abs(num_orig - num_indep) <= 1e-6

    # 紧凑简短答案直接判定为不一致，避免对客观题或短填空/计算题触发额外二轮请求
    if len(orig) <= 60 and len(indep) <= 60:
        return False

    return None


def _build_verification_solve_messages(
    *,
    stage: str,
    grade: str,
    subject: str,
    question_no: int,
    question_type: str,
    score: float,
    stem_md: str,
    options: list[str],
    group_context: dict[str, Any] | None,
    forbidden_future_topics: list[str],
) -> list[dict[str, Any]]:
    """构造独立验算首轮求解 Prompt（函数签名物理隔离原答案与原解析，绝不透传）。"""
    parts: list[str] = [
        f"学段：{stage} | 年级：{grade} | 学科：{subject}",
        f"第 {question_no} 题 | 题型：{question_type} | 分值：{score:g} 分",
    ]

    if group_context is not None:
        grp_title = str(group_context.get("title") or "").strip()
        mat_md = str(group_context.get("material_md") or "").strip()
        script_md = str(group_context.get("listening_script_md") or "").strip()
        material_lines: list[str] = []
        if grp_title:
            material_lines.append(f"材料标题：{grp_title}")
        if mat_md:
            material_lines.append(f"共享材料正文：\n{mat_md}")
        if script_md:
            material_lines.append(f"听力原文脚本：\n{script_md}")
        if material_lines:
            parts.append("### 所属共享材料/听力背景\n" + "\n\n".join(material_lines))

    parts.append(f"### 题目题干\n{stem_md}")
    if options:
        parts.append("### 选项列表\n" + "\n".join(options))

    if forbidden_future_topics:
        forbidden_text = "\n".join(f"- {t}" for t in forbidden_future_topics)
        parts.append(
            "### 跨册未学禁区（超纲检查清单）\n"
            f"下列章节尚未讲授，请核查本题题意或解法是否超纲触及：\n{forbidden_text}"
        )
    else:
        parts.append("### 跨册未学禁区\n当前无未学章节禁区。")

    parts.append(
        "### 独立审校任务\n"
        "请完全独立地审题并完成求解，不要猜测未提供信息。输出严格合法的 JSON 对象：\n"
        "- independent_answer: 字符串，独立求解得到的最终答案（选择题只填选项字母如 \"A\"）\n"
        "- solving_steps: 字符串，完整独立的推理解答步骤\n"
        "- has_contradiction: 布尔值，题干/选项条件是否存在矛盾、缺失必要条件、选择题多解或无解\n"
        "- contradiction_reason: 字符串，若存在矛盾/多解/无解请说明原因，否则为空字符串\n"
        "- out_of_scope: 布尔值，题目或解题所需知识是否触及上述未学禁区或明显超纲\n"
        "- out_of_scope_reason: 字符串，若超纲请指明具体涉及的未学知识点，否则为空字符串"
    )

    return [
        {
            "role": "system",
            "content": (
                "你是严谨的中小学学科试题独立审校专家。请仅根据题干、选项、背景材料与教学进度禁区，"
                "独立演算作答并排查逻辑矛盾与超纲隐患。只输出合法 JSON 对象。"
            ),
        },
        {"role": "user", "content": "\n\n".join(parts)},
    ]


def _build_semantic_compare_messages(
    *,
    subject: str,
    stem_md: str,
    original_answer: str,
    independent_answer: str,
    solving_steps: str,
) -> list[dict[str, Any]]:
    """针对长文本主观题构造二轮语义结论一致性核对 Prompt。"""
    return [
        {
            "role": "system",
            "content": (
                "你是教研审校比对助手。请判断独立求解结论与待核查标答的核心结论是否数学/语义等价。"
                "只输出合法 JSON 对象：{\"is_consistent\": true|false, \"diff_reason\": \"...\"}。"
            ),
        },
        {
            "role": "user",
            "content": (
                f"学科：{subject}\n题干：{stem_md}\n\n"
                f"独立求解答案：{independent_answer}\n"
                f"独立求解过程摘要：{solving_steps[:500]}\n\n"
                f"待核查原标答：{original_answer}\n\n"
                "请判定两者核心结论是否一致。"
            ),
        },
    ]


class ExamAuditor:
    """独立二次验算与纯程序规则校验引擎。"""

    def __init__(
        self,
        db: DatabaseManager,
        llm_router: LLMRouter,
        scope_planner: ScopePlanner | None = None,
    ) -> None:
        self._db = db
        self._llm_router = llm_router
        self._scope_planner = scope_planner

    def _load_exam_with_items(
        self, exam_id: str
    ) -> tuple[dict[str, Any], list[dict[str, Any]], list[dict[str, Any]]]:
        """加载试卷主信息、题组列表（按大题及排序）与题目列表（按大题顶层与组内顺序）。"""
        exam_record = (
            self._scope_planner.get_exam(exam_id)
            if self._scope_planner is not None
            else load_exam_record_with_units(self._db, exam_id)
        )
        with self._db.connect() as conn:
            group_rows = conn.execute(
                """
                SELECT * FROM exam_question_groups
                WHERE exam_id = ?
                ORDER BY section_index ASC, sort_order ASC, rowid ASC
                """,
                (exam_record["id"],),
            ).fetchall()
            question_rows = conn.execute(
                """
                SELECT * FROM exam_questions
                WHERE exam_id = ?
                ORDER BY section_index ASC, sort_order ASC, question_no ASC, rowid ASC
                """,
                (exam_record["id"],),
            ).fetchall()

        groups = [row_to_group_dict(row) for row in group_rows]
        questions = [row_to_question_dict(row) for row in question_rows]

        # 按权威树状展现顺序重排（section_index -> 顶层 sort_order -> 组内子题 sort_order）
        children_by_group: dict[str, list[dict[str, Any]]] = {}
        for q in questions:
            if q["group_id"] is not None:
                children_by_group.setdefault(q["group_id"], []).append(q)
        for child_list in children_by_group.values():
            child_list.sort(key=lambda item: (item["sort_order"], item["question_no"]))

        section_indices = sorted(
            {g["section_index"] for g in groups} | {q["section_index"] for q in questions}
        )
        ordered_questions: list[dict[str, Any]] = []
        for sec_idx in section_indices:
            top_entries: list[tuple[int, int, str, Any]] = []
            for q in questions:
                if q["section_index"] == sec_idx and q["group_id"] is None:
                    top_entries.append((q["sort_order"], 0, "question", q))
            for g in groups:
                if g["section_index"] == sec_idx:
                    top_entries.append((g["sort_order"], 1, "group", g))
            top_entries.sort(key=lambda x: (x[0], x[1]))
            for _, _, kind, payload in top_entries:
                if kind == "question":
                    ordered_questions.append(payload)
                else:
                    ordered_questions.extend(children_by_group.get(payload["id"], []))

        return exam_record, groups, ordered_questions

    def run_rule_checks(self, exam_id: str) -> dict[str, Any]:
        """执行纯 Python 刚性规则校验（总分、大题合计、题号连续、选项完整去重、LaTeX 定界符配对）。"""
        exam_record, groups, ordered_questions = self._load_exam_with_items(exam_id)
        exam_errors: list[str] = []
        question_issues: dict[str, list[str]] = {}
        group_issues: dict[str, list[str]] = {}

        def _add_q_issue(qid: str, msg: str) -> None:
            question_issues.setdefault(qid, []).append(msg)

        if not ordered_questions:
            exam_errors.append("试卷中尚未包含任何题目，无法通过校验")
            return {
                "ok": False,
                "exam_errors": exam_errors,
                "question_issues": question_issues,
                "group_issues": group_issues,
                "expected_total_score": float(exam_record["total_score"]),
                "actual_total_score": 0.0,
                "question_count": 0,
            }

        # 1. 分值与全卷总分、大题小计校验
        actual_total_score = 0.0
        section_scores: dict[int, float] = {}
        for q in ordered_questions:
            score = float(q["score"])
            if not math.isfinite(score) or score <= 0.0:
                _add_q_issue(q["id"], f"第 {q['question_no']} 题分值必须大于 0（当前为 {score}）")
            actual_total_score += score
            section_scores[q["section_index"]] = section_scores.get(q["section_index"], 0.0) + score

        recorded_total = float(exam_record["total_score"])
        if abs(actual_total_score - recorded_total) > SCORE_TOLERANCE:
            exam_errors.append(
                f"全卷题目分值合计 ({actual_total_score:g}) 与试卷记录总分 ({recorded_total:g}) 不一致"
            )

        blueprint = exam_record["blueprint"]
        if abs(recorded_total - float(blueprint.total_score)) <= SCORE_TOLERANCE:
            for sec_idx, sec_cfg in enumerate(blueprint.sections):
                sec_actual = section_scores.get(sec_idx, 0.0)
                if abs(sec_actual - sec_cfg.effective_total_score) > SCORE_TOLERANCE:
                    exam_errors.append(
                        f"第 {sec_idx + 1} 大题「{sec_cfg.title}」分值合计 ({sec_actual:g}) "
                        f"与蓝图设定 ({sec_cfg.effective_total_score:g}) 不一致"
                    )

        # 2. 题号连续性校验（必须按权威顺序严格为 1..N）
        expected_nos = list(range(1, len(ordered_questions) + 1))
        actual_nos = [int(q["question_no"]) for q in ordered_questions]
        if actual_nos != expected_nos:
            exam_errors.append(
                f"试卷题号不连续或顺序错位：期望 {expected_nos}，实际 {actual_nos}"
            )
            for exp_no, q in zip(expected_nos, ordered_questions, strict=True):
                if int(q["question_no"]) != exp_no:
                    _add_q_issue(
                        q["id"],
                        f"题号连续性异常：当前为第 {q['question_no']} 题，期望应为第 {exp_no} 题",
                    )

        # 3. 题目级校验：选择题选项完整性、去重与 LaTeX 定界符配对
        for q in ordered_questions:
            qid = q["id"]
            options: list[str] = q["options"]
            must_have_options = is_choice_question_type(q["question_type"])
            if must_have_options and len(options) < 2:
                _add_q_issue(
                    qid,
                    f"第 {q['question_no']} 题为选择题（{q['question_type']}），有效选项数量不足（当前 {len(options)} 个）",
                )

            if must_have_options or options:
                seen_bodies: set[str] = set()
                for opt_idx, opt_raw in enumerate(options, start=1):
                    body = strip_option_prefix(opt_raw)
                    if not body:
                        _add_q_issue(qid, f"第 {q['question_no']} 题第 {opt_idx} 个选项内容为空")
                        continue
                    norm_body = body.lower()
                    if norm_body in seen_bodies:
                        _add_q_issue(qid, f"第 {q['question_no']} 题存在重复选项内容: '{body}'")
                    else:
                        seen_bodies.add(norm_body)

            field_checks: list[tuple[str, str]] = [
                ("题干", q["stem_md"]),
                ("答案", q["answer_md"]),
                ("解析", q["analysis_md"]),
                ("评分细则", q["scoring_rubric_md"]),
            ]
            for opt_idx, opt_raw in enumerate(options, start=1):
                field_checks.append((f"选项{opt_idx}", opt_raw))

            for label, content in field_checks:
                for latex_err in check_latex_delimiters(content):
                    _add_q_issue(qid, f"第 {q['question_no']} 题{label}{latex_err}")

        # 4. 题组共享材料与听力脚本 LaTeX 定界符校验
        for grp in groups:
            gid = grp["id"]
            for label, content in (
                ("材料正文", grp["material_md"]),
                ("听力原文脚本", grp["listening_script_md"]),
            ):
                for latex_err in check_latex_delimiters(content):
                    msg = f"题组「{grp['title']}」{label}{latex_err}"
                    group_issues.setdefault(gid, []).append(msg)
                    exam_errors.append(msg)

        ok = not exam_errors and not question_issues and not group_issues
        return {
            "ok": ok,
            "exam_errors": exam_errors,
            "question_issues": question_issues,
            "group_issues": group_issues,
            "expected_total_score": recorded_total,
            "actual_total_score": round(actual_total_score, 6),
            "question_count": len(ordered_questions),
        }

    async def audit_exam(
        self,
        exam_id: str,
        *,
        task_ctx: TaskContext | None = None,
    ) -> dict[str, Any]:
        """先跑程序刚性规则校验，再以物理隔离原标答的独立上下文调用 verification 角色验算并落库。"""
        rule_report = self.run_rule_checks(exam_id)
        exam_record, groups, ordered_questions = self._load_exam_with_items(exam_id)
        if not ordered_questions:
            raise ValueError("试卷尚无任何题目，无法执行审校")

        groups_by_id = {g["id"]: g for g in groups}
        forbidden_topics: list[str] = list(exam_record.get("forbidden_future_topics") or [])
        total_questions = len(ordered_questions)

        audited_ids: list[str] = []
        if task_ctx is not None:
            task_ctx.raise_if_cancelled()
            cp = task_ctx.get_checkpoint()
            audited_ids = [str(qid) for qid in cp.get("audited_question_ids", [])]
            task_ctx.update_progress(
                0,
                max(1, total_questions),
                f"开始对 {total_questions} 道试题执行独立二次验算",
                stage_name="exam_audit",
                checkpoint={"exam_id": exam_record["id"], "audited_question_ids": audited_ids},
            )

        audited_set = set(audited_ids)
        total_usage = TokenUsage()
        rule_q_issues: dict[str, list[str]] = rule_report["question_issues"]
        rule_g_issues: dict[str, list[str]] = rule_report["group_issues"]

        for step_idx, q in enumerate(ordered_questions, start=1):
            if task_ctx is not None:
                task_ctx.raise_if_cancelled()

            qid = q["id"]
            if qid in audited_set and q["audit_status"] != "pending":
                if task_ctx is not None:
                    task_ctx.update_progress(
                        step_idx,
                        total_questions,
                        f"第 {q['question_no']} 题命中验算检查点，已跳过",
                        stage_name="exam_audit",
                        checkpoint={
                            "exam_id": exam_record["id"],
                            "audited_question_ids": audited_ids,
                        },
                    )
                continue

            group_ctx = groups_by_id.get(q["group_id"]) if q["group_id"] is not None else None
            solve_messages = _build_verification_solve_messages(
                stage=exam_record["stage"],
                grade=exam_record["grade"],
                subject=exam_record["subject"],
                question_no=int(q["question_no"]),
                question_type=q["question_type"],
                score=float(q["score"]),
                stem_md=q["stem_md"],
                options=q["options"],
                group_context=group_ctx,
                forbidden_future_topics=forbidden_topics,
            )

            verify_payload, usage = await self._llm_router.chat_json("verification", solve_messages)
            total_usage.add(usage)
            if not isinstance(verify_payload, dict):
                raise ValueError("verification 角色返回的验算结果必须为 JSON 对象")

            indep_answer = extract_first_present_str(
                verify_payload, ("independent_answer", "solved_answer", "answer")
            )
            solving_steps = extract_first_present_str(
                verify_payload, ("solving_steps", "reasoning")
            )
            has_contradiction = coerce_bool_value(verify_payload.get("has_contradiction", False))
            contradiction_reason = extract_first_present_str(
                verify_payload, ("contradiction_reason",)
            )
            out_of_scope = coerce_bool_value(verify_payload.get("out_of_scope", False))
            out_of_scope_reason = extract_first_present_str(
                verify_payload, ("out_of_scope_reason",)
            )

            answers_match = _compare_answers(
                q["question_type"],
                q["answer_md"],
                indep_answer,
                has_options=len(q["options"]) >= 2,
            )
            diff_reason = ""
            if answers_match is None and indep_answer and q["answer_md"].strip():
                cmp_messages = _build_semantic_compare_messages(
                    subject=exam_record["subject"],
                    stem_md=q["stem_md"],
                    original_answer=q["answer_md"],
                    independent_answer=indep_answer,
                    solving_steps=solving_steps,
                )
                cmp_payload, cmp_usage = await self._llm_router.chat_json("verification", cmp_messages)
                total_usage.add(cmp_usage)
                usage = usage + cmp_usage
                if isinstance(cmp_payload, dict) and "is_consistent" in cmp_payload:
                    answers_match = coerce_bool_value(cmp_payload["is_consistent"])
                    diff_reason = extract_first_present_str(cmp_payload, ("diff_reason",))

            q_errors = list(rule_q_issues.get(qid, []))
            g_errors = list(rule_g_issues.get(q["group_id"], [])) if q["group_id"] else []

            failed_reasons: list[str] = []
            warning_reasons: list[str] = []

            if q_errors:
                failed_reasons.append("程序规则校验未通过：" + "；".join(q_errors))
            if g_errors:
                failed_reasons.append("所属材料题组规则校验未通过：" + "；".join(g_errors))
            if answers_match is False:
                detail = (
                    f"独立验算答案不一致（独立重算：{indep_answer}；原标答：{q['answer_md']}）"
                )
                if diff_reason:
                    detail += f"：{diff_reason}"
                failed_reasons.append(detail)
            if has_contradiction:
                failed_reasons.append(
                    f"题干条件矛盾或多解/无解：{contradiction_reason or '存在逻辑冲突'}"
                )

            if out_of_scope:
                warning_reasons.append(
                    f"疑似触及跨册未学禁区超纲：{out_of_scope_reason or '超出已选单元范围'}"
                )
            if answers_match is None and not failed_reasons:
                warning_reasons.append("独立求解未能确定唯一等价结论，建议人工复核")

            if failed_reasons:
                audit_status = "failed"
                audit_notes = " | ".join([*failed_reasons, *warning_reasons])
            elif warning_reasons:
                audit_status = "warning"
                audit_notes = " | ".join(warning_reasons)
            else:
                audit_status = "passed"
                audit_notes = "独立重算与原标答一致，程序规则与进度边界校验通过。"

            with self._db.connect() as conn:
                conn.execute(
                    "UPDATE exam_questions SET audit_status = ?, audit_notes = ? WHERE id = ?",
                    (audit_status, audit_notes, qid),
                )

            if qid not in audited_set:
                audited_set.add(qid)
                audited_ids.append(qid)
            if task_ctx is not None:
                task_ctx.update_progress(
                    step_idx,
                    total_questions,
                    f"第 {q['question_no']} 题验算完成（{audit_status}）",
                    stage_name="exam_audit",
                    checkpoint={
                        "exam_id": exam_record["id"],
                        "audited_question_ids": audited_ids,
                    },
                    token_delta=usage_to_token_delta(usage),
                )

        exam_errors = list(rule_report["exam_errors"])
        rule_ok = bool(rule_report["ok"])

        # 先查询当前各题审校结果再决定试卷状态流转（若存在整卷级 rule error 则拒绝置为 audited）
        with self._db.connect() as conn:
            final_rows = conn.execute(
                """
                SELECT id, question_no, audit_status, audit_notes
                FROM exam_questions
                WHERE exam_id = ?
                ORDER BY question_no ASC
                """,
                (exam_record["id"],),
            ).fetchall()

        counts = {"passed": 0, "warning": 0, "failed": 0}
        question_results: list[dict[str, Any]] = []
        for row in final_rows:
            st = str(row["audit_status"])
            if st in counts:
                counts[st] += 1
            question_results.append(
                {
                    "id": str(row["id"]),
                    "question_no": int(row["question_no"]),
                    "audit_status": st,
                    "audit_notes": str(row["audit_notes"]),
                }
            )

        if exam_errors or counts["failed"] > 0:
            overall_result = "failed"
        elif counts["warning"] > 0:
            overall_result = "warning"
        else:
            overall_result = "passed"

        if exam_errors:
            # 存在整卷总分/大题分值/连续题号等致命级规则错误时，保持非 audited 状态以防带病放行
            next_status = (
                exam_record["status"] if exam_record["status"] != "audited" else "generated"
            )
            summary_message = (
                f"整卷规则校验未通过（{len(exam_errors)} 项整卷错误）："
                + "；".join(exam_errors)
            )
        else:
            next_status = "audited"
            if counts["failed"] > 0:
                summary_message = (
                    f"已完成全卷审校：共 {counts['passed']} 题通过，"
                    f"{counts['warning']} 题预警，{counts['failed']} 题未通过需修订。"
                )
            elif counts["warning"] > 0:
                summary_message = (
                    f"已完成全卷审校：共 {counts['passed']} 题通过，{counts['warning']} 题触发预警建议复核。"
                )
            else:
                summary_message = f"已完成全卷审校：全部 {counts['passed']} 道试题通过校验。"

        with self._db.connect() as conn:
            conn.execute("BEGIN IMMEDIATE;")
            conn.execute(
                "UPDATE exams SET status = ? WHERE id = ?",
                (next_status, exam_record["id"]),
            )

        return {
            "exam_id": exam_record["id"],
            "status": next_status,
            "rule_ok": rule_ok,
            "exam_errors": exam_errors,
            "overall_result": overall_result,
            "summary_message": summary_message,
            "rule_check": rule_report,
            "counts": counts,
            "questions": question_results,
            "token_usage": total_usage.model_dump(),
        }
