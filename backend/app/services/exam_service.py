"""模块 3：智能组卷服务（单元/月考/期中/期末、薄弱点加权、双模式二维码与手机标错同步）。"""

from __future__ import annotations

import asyncio
import json
import re
import secrets
import uuid
from pathlib import Path
from typing import Any

from app.ai.figure_helper import (
    audit_and_repair_svgs_with_report,
    backfill_missing_svgs,
    redraw_single_svg,
)
from app.ai.prompts import EXAM_GENERATION_SYSTEM, EXAM_PHOTO_CHECK_SYSTEM
from app.ai.service import AIService
from app.core.config import ConfigLoader
from app.core.database import DatabaseManager
from app.core.network import resolve_mobile_base_url
from app.infra.qr_generator import build_offline_answer_text, generate_qr_data_uri, generate_qr_svg
from app.infra.svg_sanitizer import audit_svg_quality, safe_sanitize_svg, text_references_figure
from app.services.mistake_service import MistakeService
from app.services.textbook_service import TextbookService, compact_chapter_md

EXAM_TYPE_LABELS: dict[str, str] = {
    "unit": "单单元测验",
    "monthly": "多单元综合卷",
    "midterm": "多单元综合卷",
    "final": "全册综合卷",
}

EXAM_TYPE_DEFAULTS: dict[str, dict[str, int]] = {
    "unit": {"question_count": 10, "duration_minutes": 45, "total_score": 100},
    "monthly": {"question_count": 12, "duration_minutes": 60, "total_score": 100},
    "midterm": {"question_count": 14, "duration_minutes": 60, "total_score": 100},
    "final": {"question_count": 16, "duration_minutes": 75, "total_score": 100},
}


_CN_SECTION_NUMERALS = ("一", "二", "三", "四", "五", "六", "七", "八", "九", "十")
_SECTION_PREFIX_RE = re.compile(r"^\s*(?:[一二三四五六七八九十]+[、.．\s]+|[（(][一二三四五六七八九十]+[）)]\s*|\d+[、.．]\s*)")
_SECTION_PARENS_NOTE_RE = re.compile(r"[（(][^）)]*(?:小题|共\s*\d+|每题|每小题|每空|\d+\s*分)[^）)]*[）)]\s*$")


def _safe_svg(raw: str) -> str:
    return safe_sanitize_svg(raw)


def _fmt_score(val: float) -> str:
    rounded = round(float(val), 1)
    if abs(rounded - round(rounded)) < 1e-6:
        return str(int(round(rounded)))
    return f"{rounded:.1f}"


def _clean_section_base_name(raw_title: str) -> str:
    s = _SECTION_PREFIX_RE.sub("", str(raw_title or "").strip()).strip()
    s = _SECTION_PARENS_NOTE_RE.sub("", s).strip()
    return s


def _classify_question(
    raw_section: str,
    raw_qtype: str,
    options: list[Any],
    stem_md: str,
) -> tuple[int, str, str, float]:
    """将任意 AI 输出题目规范归类为标准大题分类，返回 (排序权重, 标准分类名, 规范题型, 缺省分值)。"""
    base = _clean_section_base_name(raw_section)
    qt = str(raw_qtype or "").strip().lower()
    stem = str(stem_md or "")

    # 1. 选择题（有选项时优先判为选择题，避免 AI 误将 question_type 写成 hard 等词）
    if options or qt in ("single_choice", "multiple_choice", "choice") or any(k in base for k in ("选择", "单选", "多选")):
        if qt == "multiple_choice" or "多选" in base:
            return 12, "多项选择题", "multiple_choice", 4.0
        return 10, "选择题", "single_choice", 4.0

    # 2. 判断题
    if qt in ("true_false", "judge", "boolean") or "判断" in base:
        return 20, "判断题", "true_false", 2.0

    # 3. 填空题 / 完形 / 默写
    if qt in ("fill_in_the_blank", "fill_blank", "blank") or any(k in base for k in ("填空", "完形", "默写", "听写")):
        if "完形" in base:
            return 32, "完形填空题", "fill_blank", 4.0
        if "默写" in base:
            return 34, "古诗文默写题", "fill_blank", 4.0
        return 30, "填空题", "fill_blank", 4.0

    # 4. 作图题 / 实验探究题
    if "作图" in base and "实验" not in base and "探究" not in base:
        return 40, "作图题", "drawing", 6.0
    if any(k in base for k in ("实验", "探究")) or qt in ("experiment", "lab"):
        label = "作图与实验探究题" if "作图" in base else "实验探究题"
        return 45, label, "experiment", 10.0
    if "作图" in stem and ("画出" in stem or "标出" in stem):
        return 40, "作图题", "drawing", 6.0

    # 5. 阅读理解 / 古诗文 / 简答题 / 翻译
    if any(k in base for k in ("阅读", "文言文", "古诗", "赏析", "翻译", "辨析", "简答", "问答")) or qt in ("reading", "short_answer"):
        if "文言文" in base or "古诗" in base:
            return 50, "古诗文阅读题", "reading", 10.0
        if "阅读" in base:
            return 52, "阅读理解题", "reading", 10.0
        if "翻译" in base:
            return 54, "翻译题", "short_answer", 8.0
        return 55, "简答题", "short_answer", 8.0

    # 6. 计算与综合解答题 / 写作题
    if any(k in base for k in ("作文", "写作")) or qt == "writing":
        return 70, "写作题", "writing", 20.0
    if "计算" in base or qt == "calculation":
        return 60, "计算题", "calculation", 12.0
    return 65, "综合解答题", "free_response", 12.0


def _build_section_heading(sec_index: int, base_name: str, scores: list[float]) -> tuple[str, str]:
    cn_num = _CN_SECTION_NUMERALS[sec_index - 1] if 1 <= sec_index <= len(_CN_SECTION_NUMERALS) else str(sec_index)
    count = len(scores)
    subtotal = round(sum(scores), 1)
    short_title = f"{cn_num}、{base_name}"
    if count > 0 and len({round(s, 1) for s in scores}) == 1:
        summary = f"共 {count} 题，每题 {_fmt_score(scores[0])} 分，共 {_fmt_score(subtotal)} 分"
    else:
        summary = f"共 {count} 题，共 {_fmt_score(subtotal)} 分"
    return f"{short_title}（{summary}）", summary


def normalize_and_classify_exam_questions(
    raw_questions: list[dict[str, Any]],
    *,
    fallback_kp: str,
    target_total: float = 100.0,
) -> tuple[list[dict[str, Any]], float]:
    """对 AI 试卷题目执行确定性大题分类、类内序号排序、连续编号与分值精确核对（合计总分与大题小计完全一致）。"""
    items: list[dict[str, Any]] = []
    for orig_idx, q in enumerate(raw_questions, start=1):
        if not isinstance(q, dict):
            continue
        stem = str(q.get("stem_md") or "").strip()
        if not stem:
            continue
        opts = [str(o).strip() for o in (q.get("options") if isinstance(q.get("options"), list) else []) if str(o).strip()]
        rank, cat_name, norm_qtype, default_score = _classify_question(
            str(q.get("section_title") or ""),
            str(q.get("question_type") or ""),
            opts,
            stem,
        )
        try:
            raw_sc = float(q.get("score") or 0)
        except Exception:
            raw_sc = 0.0
        score = round(raw_sc, 1) if raw_sc > 0 else default_score
        try:
            orig_no = int(q.get("question_no") or orig_idx)
        except Exception:
            orig_no = orig_idx
        items.append(
            {
                "id": f"eq_{uuid.uuid4().hex[:10]}",
                "_rank": rank,
                "_cat_name": cat_name,
                "_orig_no": orig_no,
                "_orig_idx": orig_idx,
                "question_type": norm_qtype,
                "score": score,
                "difficulty": str(q.get("difficulty") or "medium").strip(),
                "knowledge_point": str(q.get("knowledge_point") or fallback_kp).strip() or fallback_kp,
                "stem_md": stem,
                "options": opts,
                "answer_md": str(q.get("answer_md") or "").strip(),
                "analysis_md": str(q.get("analysis_md") or "").strip(),
                "figure_spec": str(q.get("figure_spec") or "").strip(),
                "svg_content": _safe_svg(str(q.get("svg_content") or "")),
            }
        )

    if not items:
        return [], 0.0

    # 按标准大题顺序排序，每类内部按原题号/出现顺序稳定升序排列
    items.sort(key=lambda it: (it["_rank"], it["_cat_name"], it["_orig_no"], it["_orig_idx"]))

    # 若目标总分为 100 分且 AI 心算出现小偏差（如 98 分或 101 分），微调最后一道大题使其严格等于 100 分
    cur_total = round(sum(it["score"] for it in items), 1)
    if target_total > 0 and len(items) >= 4 and cur_total != target_total and abs(cur_total - target_total) <= 15:
        diff = round(target_total - cur_total, 1)
        # 优先调整最后一道非选择题（解答/实验/填空），尽量保持选择题每题同分
        target_idx = len(items) - 1
        for i in range(len(items) - 1, -1, -1):
            if items[i]["question_type"] not in ("single_choice", "multiple_choice", "true_false"):
                target_idx = i
                break
        if items[target_idx]["score"] + diff >= 2.0:
            items[target_idx]["score"] = round(items[target_idx]["score"] + diff, 1)

    # 按大题分组重算精确中文大题号（一、二、三...）、小计分值及连续题号 1..N
    groups: list[tuple[str, list[dict[str, Any]]]] = []
    for it in items:
        cat = it["_cat_name"]
        if not groups or groups[-1][0] != cat:
            groups.append((cat, [it]))
        else:
            groups[-1][1].append(it)

    global_no = 1
    normalized: list[dict[str, Any]] = []
    for sec_idx, (cat_name, sec_items) in enumerate(groups, start=1):
        full_sec_title, _ = _build_section_heading(sec_idx, cat_name, [x["score"] for x in sec_items])
        for sec_seq, it in enumerate(sec_items, start=1):
            it["section_title"] = full_sec_title
            it["question_no"] = global_no
            it["sort_order"] = global_no
            it["section_seq"] = sec_seq
            global_no += 1
            normalized.append(it)

    final_total = round(sum(it["score"] for it in normalized), 1)
    return normalized, final_total


def build_exam_sections(questions: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """将试卷题目列表按分类聚合为有序大题数组（自动兼容历史已落库试卷并确保大题分值与序号准确）。"""
    if not questions:
        return []
    groups: list[tuple[str, list[dict[str, Any]]]] = []
    for q in questions:
        base = _clean_section_base_name(str(q.get("section_title") or "综合题")) or "综合题"
        if not groups or groups[-1][0] != base:
            groups.append((base, [q]))
        else:
            groups[-1][1].append(q)

    sections: list[dict[str, Any]] = []
    for sec_idx, (base_name, sec_qs) in enumerate(groups, start=1):
        sec_qs.sort(key=lambda x: (int(x.get("question_no") or 0), int(x.get("sort_order") or 0)))
        scores = [float(x.get("score") or 0.0) for x in sec_qs]
        cn_num = _CN_SECTION_NUMERALS[sec_idx - 1] if 1 <= sec_idx <= len(_CN_SECTION_NUMERALS) else str(sec_idx)
        full_title, summary = _build_section_heading(sec_idx, base_name, scores)
        for sec_seq, q in enumerate(sec_qs, start=1):
            q["section_seq"] = sec_seq
        sections.append(
            {
                "index": sec_idx,
                "short_title": f"{cn_num}、{base_name}",
                "title": full_title,
                "summary": summary,
                "question_count": len(sec_qs),
                "subtotal_score": round(sum(scores), 1),
                "questions": sec_qs,
            }
        )
    return sections


class ExamService:
    """管理四类 AI 试卷生成、配图上传、双模式答案二维码构造以及电脑/手机双端错题标错回传。"""

    def __init__(
        self,
        config_loader: ConfigLoader,
        db: DatabaseManager,
        ai: AIService,
        textbooks: TextbookService,
        mistakes: MistakeService,
        tasks: Any = None,
    ) -> None:
        self._config_loader = config_loader
        self._db = db
        self._ai = ai
        self._textbooks = textbooks
        self._mistakes = mistakes
        self._tasks = tasks

    def _figures_dir(self) -> Path:
        settings = self._config_loader.load()
        d = self._config_loader.resolve_path(settings.paths.uploads_dir) / "figures"
        d.mkdir(parents=True, exist_ok=True)
        return d

    def build_qr_bundle(self, exam: dict[str, Any], *, qr_mode: str | None = None) -> dict[str, Any]:
        """为试卷生成双模式答案二维码数据（局域网手机解析页码 + 无网离线简明答案码）。"""
        settings = self._config_loader.load()
        base_url, lan_ip = resolve_mobile_base_url(settings)
        mode = qr_mode or exam.get("qr_mode") or settings.qr.default_mode
        mobile_url = f"{base_url}/m/exam/{exam['share_token']}"
        offline_text = build_offline_answer_text(exam["title"], exam.get("questions") or [])

        return {
            "mode": mode,
            "lan_ip": lan_ip,
            "mobile_url": mobile_url,
            "lan_qr_svg": generate_qr_svg(mobile_url, scale=4),
            "lan_qr_data_uri": generate_qr_data_uri(mobile_url, scale=4),
            "offline_text": offline_text,
            "offline_qr_svg": generate_qr_svg(offline_text, scale=3),
            "offline_qr_data_uri": generate_qr_data_uri(offline_text, scale=3),
        }

    def _hydrate_exam(self, exam_row: Any, question_rows: list[Any]) -> dict[str, Any]:
        exam = dict(exam_row)
        exam["weak_point_weighted"] = bool(exam.get("weak_point_weighted"))
        try:
            exam["chapter_ids"] = json.loads(exam.pop("chapter_ids_json", "[]") or "[]")
        except Exception:
            exam["chapter_ids"] = []
        questions: list[dict[str, Any]] = []
        missing_fig_count = 0
        for qr in question_rows:
            qd = dict(qr)
            qd["is_marked_wrong"] = bool(qd.get("is_marked_wrong"))
            try:
                qd["options"] = json.loads(qd.pop("options_json", "[]") or "[]")
            except Exception:
                qd["options"] = []
            if qd.get("svg_content"):
                # 实时经过安全消毒与防裁切 viewBox 校准，修复历史旧图文字出界问题
                qd["svg_content"] = _safe_svg(str(qd["svg_content"]))
            has_img = bool((qd.get("image_path") or "").strip())
            has_svg = bool((qd.get("svg_content") or "").strip())
            fig_issues = audit_svg_quality(qd.get("svg_content") or "", qd.get("stem_md") or "") if (has_svg and not has_img) else []
            qd["figure_issues"] = fig_issues
            qd["missing_figure"] = bool(fig_issues)
            if qd["missing_figure"]:
                missing_fig_count += 1
            questions.append(qd)
        exam["questions"] = questions
        exam["sections"] = build_exam_sections(questions)
        if questions:
            exam["total_score"] = round(sum(float(q.get("score") or 0.0) for q in questions), 1)
        exam["missing_figure_count"] = missing_fig_count
        exam["latest_figure_report"] = (
            self._tasks.get_latest_figure_report("exam", str(exam["id"])) if self._tasks is not None else None
        )
        exam["qr"] = self.build_qr_bundle(exam)
        return exam

    def list_exams(self, student_id: str, textbook_id: str | None = None) -> list[dict[str, Any]]:
        self._db.run_migrations()
        clauses = ["student_id = ?"]
        params: list[Any] = [student_id]
        if textbook_id:
            clauses.append("textbook_id = ?")
            params.append(textbook_id)
        with self._db.connect() as conn:
            rows = conn.execute(
                f"""
                SELECT e.*,
                       (SELECT COUNT(*) FROM exam_questions q WHERE q.exam_id = e.id) AS question_count,
                       (SELECT COUNT(*) FROM exam_questions q WHERE q.exam_id = e.id AND q.is_marked_wrong = 1) AS wrong_count
                FROM exams e
                WHERE {' AND '.join(clauses)}
                ORDER BY e.created_at DESC, e.rowid DESC
                """,
                params,
            ).fetchall()
        out: list[dict[str, Any]] = []
        for r in rows:
            d = dict(r)
            d["weak_point_weighted"] = bool(d.get("weak_point_weighted"))
            try:
                d["chapter_ids"] = json.loads(d.pop("chapter_ids_json", "[]") or "[]")
            except Exception:
                d["chapter_ids"] = []
            out.append(d)
        return out

    def get_exam(self, exam_id: str) -> dict[str, Any]:
        self._db.run_migrations()
        with self._db.connect() as conn:
            row = conn.execute("SELECT * FROM exams WHERE id = ?", (exam_id,)).fetchone()
            if row is None:
                raise KeyError(f"试卷不存在: {exam_id}")
            q_rows = conn.execute(
                "SELECT * FROM exam_questions WHERE exam_id = ? ORDER BY sort_order ASC, question_no ASC",
                (exam_id,),
            ).fetchall()
        return self._hydrate_exam(row, q_rows)

    def get_exam_by_share_token(self, share_token: str) -> dict[str, Any]:
        self._db.run_migrations()
        with self._db.connect() as conn:
            row = conn.execute("SELECT * FROM exams WHERE share_token = ?", (share_token.strip(),)).fetchone()
            if row is None:
                raise KeyError("未找到对应的试卷解析页，二维码可能已失效")
            q_rows = conn.execute(
                "SELECT * FROM exam_questions WHERE exam_id = ? ORDER BY sort_order ASC, question_no ASC",
                (row["id"],),
            ).fetchall()
        return self._hydrate_exam(row, q_rows)

    def delete_exam(self, exam_id: str) -> None:
        self._db.run_migrations()
        with self._db.connect() as conn:
            conn.execute("DELETE FROM exams WHERE id = ?", (exam_id,))

    async def generate_exam(
        self,
        *,
        student_id: str,
        textbook_id: str,
        exam_type: str = "unit",
        chapter_ids: list[str] | None = None,
        title: str = "",
        difficulty: str = "balanced",
        question_count: int | None = None,
        weak_point_weighted: bool = True,
        qr_mode: str | None = None,
        trigger_reason: str = "manual",
        reuse_entity_id: str | None = None,
    ) -> dict[str, Any]:
        """按指定的单个或多个大单元直接 AI 组卷（无需区分为月考/期中/期末），可选融入薄弱点变式题，并实时落库任务中心与插图报告。"""
        book = self._textbooks.get_textbook(textbook_id)
        all_chapters = book["chapters"]
        if not all_chapters:
            raise ValueError("当前教材尚无单元目录，请先在「系统设置 → 教材书架」识别或添加目录")

        units = [c for c in all_chapters if c["level"] == "unit"] or all_chapters
        chosen_ids = [cid for cid in (chapter_ids or []) if cid]
        if not chosen_ids:
            # 兼容未传 chapter_ids 时的默认兜底
            if exam_type == "monthly":
                chosen_ids = [u["id"] for u in units[: min(2, len(units))]]
            elif exam_type == "midterm":
                half = max(1, (len(units) + 1) // 2)
                chosen_ids = [u["id"] for u in units[:half]]
            elif exam_type == "final":
                chosen_ids = [u["id"] for u in units]
            else:
                chosen_ids = [units[0]["id"]]

        # 按所选单元数量自动确定归类（兼容数据库既有 exam_type 约束，无需用户区分月考/期中/期末）
        if exam_type in EXAM_TYPE_LABELS and not chapter_ids:
            clean_type = exam_type
        elif len(chosen_ids) <= 1:
            clean_type = "unit"
        elif len(chosen_ids) >= len(units) and len(units) > 1:
            clean_type = "final"
        else:
            clean_type = "monthly"

        defaults = EXAM_TYPE_DEFAULTS[clean_type]
        default_q = (
            10
            if len(chosen_ids) <= 1
            else (16 if clean_type == "final" else min(18, 8 + len(chosen_ids) * 2))
        )
        target_q_count = min(max(4, int(question_count or default_q)), 30)

        # 预先分配试卷 ID 与初始标题，实时写入任务中心以便追踪运行中/失败/中断并支持重建
        exam_id = (reuse_entity_id or "").strip() or f"ex_{uuid.uuid4().hex[:10]}"
        ch_title_map = {c["id"]: c["title"] for c in all_chapters}
        preview_titles = [ch_title_map.get(cid, "") for cid in chosen_ids if ch_title_map.get(cid)]
        if title.strip():
            prelim_title = title.strip()
        elif len(preview_titles) == 1:
            prelim_title = f"{book['title']} · {preview_titles[0]} 专项测验"
        elif clean_type == "final":
            prelim_title = f"{book['title']} · 全册综合测验"
        else:
            prelim_title = f"{book['title']} · 多单元综合测验（共 {len(chosen_ids)} 个单元）"

        run_payload = {
            "student_id": student_id,
            "textbook_id": textbook_id,
            "exam_type": clean_type,
            "chapter_ids": chosen_ids,
            "title": title.strip() or prelim_title,
            "difficulty": difficulty,
            "question_count": target_q_count,
            "weak_point_weighted": bool(weak_point_weighted),
            "qr_mode": qr_mode,
        }
        run_id = (
            self._tasks.start_run(
                category="exam_generate",
                entity_type="exam",
                entity_id=exam_id,
                entity_title=prelim_title,
                textbook_id=textbook_id,
                student_id=student_id,
                trigger_reason=trigger_reason,
                summary=f"正在 AI 组卷（目标 {target_q_count} 题，含 2 轮插图视觉核验）...",
                payload=run_payload,
            )
            if self._tasks is not None
            else None
        )

        try:
            # 按需解析所选章节原文并压缩汇总作为防超纲命题语料（精简空白与页码噪声节省 Token）
            content_blocks: list[str] = []
            chosen_titles: list[str] = []
            per_ch_budget = max(1800, 9000 // max(1, len(chosen_ids)))
            for cid in chosen_ids:
                _, ch, md = await self._textbooks.get_chapter_content_md(cid)
                chosen_titles.append(ch["title"])
                compact_md = compact_chapter_md(md, max_chars=per_ch_budget)
                content_blocks.append(f"## {ch['title']}（第 {ch['start_page']}-{ch['end_page']} 页）\n{compact_md}")

            weak_section = ""
            used_weak = False
            if weak_point_weighted:
                weak_kps = self._mistakes.get_weak_knowledge_points(student_id, textbook_id, limit=6)
                if weak_kps:
                    used_weak = True
                    lines = [
                        f"- {k['knowledge_point']}（掌握度 {k['mastery_score']}%，错题 {k['mistake_count']} 道）"
                        for k in weak_kps
                    ]
                    weak_section = (
                        "\n\n【学生近期错题薄弱知识点（请重点增加以下知识点的考查权重，并命制至少 30% 的同类变式检验题）】\n"
                        + "\n".join(lines)
                    )

            diff_desc = {
                "easy": "基础巩固为主（基础题 70%，中等题 25%，拔高题 5%）",
                "balanced": "标准考试梯度（基础题 50%，中等题 35%，压轴拔高题 15%）",
                "hard": "培优拔高为主（基础题 25%，中等题 45%，压轴难题 30%）",
            }.get(difficulty, "标准考试梯度（基础题 50%，中等题 35%，压轴拔高题 15%）")

            if title.strip():
                default_title = title.strip()
            elif len(chosen_titles) == 1:
                default_title = f"{book['title']} · {chosen_titles[0]} 专项测验"
            elif clean_type == "final":
                default_title = f"{book['title']} · 全册综合测验"
            else:
                default_title = f"{book['title']} · 多单元综合测验（共 {len(chosen_titles)} 个单元）"

            scope_label = (
                "单单元专项测验"
                if len(chosen_titles) == 1
                else ("全册综合测验" if clean_type == "final" else f"多单元综合测验（共 {len(chosen_titles)} 个单元）")
            )
            prompt = (
                f"请为教材《{book['title']}》（学科：{book['subject']}，年级：{book['grade']}）命制一份【{scope_label}】。\n"
                f"试卷标题：{default_title}\n"
                f"指定考查单元：{', '.join(chosen_titles)}\n"
                f"目标题量：共 {target_q_count} 道题（涵盖选择题、填空题与综合解答题，总分 100 分，建议时长 {defaults['duration_minutes']} 分钟）。\n"
                f"难度要求：{diff_desc}"
                f"{weak_section}\n\n"
                f"【限定教材原文（严禁超纲）】\n" + "\n\n".join(content_blocks)
            )

            data = await self._ai.complete_json(
                EXAM_GENERATION_SYSTEM,
                prompt,
                role="strong",
                temperature=0.3,
                thinking_budget=1024,
            )
            raw_questions = data.get("questions") if isinstance(data.get("questions"), list) else []
            if not raw_questions:
                raise ValueError("AI 未能生成有效的试卷题目列表")

            settings = self._config_loader.load()
            actual_qr_mode = qr_mode if qr_mode in ("lan_web", "offline_text", "both") else settings.qr.default_mode
            share_token = secrets.token_urlsafe(12)
            final_title = title.strip() or str(data.get("title") or default_title).strip()
            duration = int(data.get("duration_minutes") or defaults["duration_minutes"])

            normalized_qs, total_score = normalize_and_classify_exam_questions(
                raw_questions,
                fallback_kp=chosen_titles[0],
                target_total=100.0,
            )
            if not normalized_qs:
                raise ValueError("AI 未能生成有效的试卷题目列表")

            # 强制有图必配图守护 + 2 轮视觉一致性闭环审查，产出结构化插图核验报告
            fig_report = await audit_and_repair_svgs_with_report(
                self._ai,
                normalized_qs,
                subject=str(book.get("subject") or ""),
                grade=str(book.get("grade") or ""),
                label_fn=lambda q, idx: f"第 {q.get('question_no') or idx + 1} 题",
                visual_audit=True,
                audit_existing=True,
                max_visual_rounds=2,
            )

            prepared_qs: list[tuple[Any, ...]] = [
                (
                    q["id"],
                    exam_id,
                    q["section_title"],
                    q["question_no"],
                    q["question_type"],
                    q["score"],
                    q["difficulty"],
                    q["knowledge_point"],
                    q["stem_md"],
                    json.dumps(q["options"], ensure_ascii=False),
                    q["answer_md"],
                    q["analysis_md"],
                    q["svg_content"],
                    "",
                    q["sort_order"],
                )
                for q in normalized_qs
            ]

            with self._db.connect() as conn:
                conn.execute(
                    """
                    INSERT INTO exams (
                        id, student_id, textbook_id, title, exam_type, chapter_ids_json,
                        difficulty, weak_point_weighted, total_score, duration_minutes, qr_mode, share_token
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        exam_id,
                        student_id,
                        textbook_id,
                        final_title,
                        clean_type,
                        json.dumps(chosen_ids, ensure_ascii=False),
                        difficulty,
                        1 if used_weak else 0,
                        round(total_score, 1),
                        duration,
                        actual_qr_mode,
                        share_token,
                    ),
                )
                conn.executemany(
                    """
                    INSERT INTO exam_questions (
                        id, exam_id, section_title, question_no, question_type, score, difficulty,
                        knowledge_point, stem_md, options_json, answer_md, analysis_md,
                        svg_content, image_path, sort_order
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    prepared_qs,
                )

            svg_cnt = sum(1 for q in normalized_qs if str(q.get("svg_content") or "").strip())
            if self._tasks is not None and run_id is not None:
                self._tasks.finish_run(
                    run_id,
                    status="completed",
                    entity_id=exam_id,
                    entity_title=final_title,
                    summary=f"已生成 {len(normalized_qs)} 道题（满分 {int(round(total_score))} 分，含 {svg_cnt} 张配图）",
                    report=fig_report if fig_report.get("checked_count") else {},
                )
                if fig_report.get("checked_count", 0) > 0:
                    fixed_total = int(fig_report.get("filled_count") or 0) + int(fig_report.get("fixed_count") or 0)
                    rem = int(fig_report.get("remaining_issue_count") or 0)
                    fig_sum = (
                        f"组卷自动核验：共检 {fig_report['checked_count']} 图，已补绘/修正 {fixed_total} 图"
                        + (f"，待复核 {rem} 图" if rem > 0 else "，全部一致")
                    )
                    self._tasks.record_completed_run(
                        category="figure_repair",
                        entity_type="exam",
                        entity_id=exam_id,
                        entity_title=final_title,
                        textbook_id=textbook_id,
                        student_id=student_id,
                        trigger_reason="exam_generate_audit",
                        summary=fig_sum,
                        payload={"scope": "all"},
                        report=fig_report,
                    )

            return self.get_exam(exam_id)
        except Exception as exc:
            if self._tasks is not None and run_id is not None:
                self._tasks.finish_run(
                    run_id,
                    status="failed",
                    summary="AI 组卷失败，可点击重新生成",
                    error_message=str(exc),
                )
            raise

    async def repair_missing_figures(
        self,
        exam_id: str,
        *,
        audit_all: bool = True,
        max_visual_rounds: int = 2,
        trigger_reason: str = "manual_repair",
    ) -> dict[str, Any]:
        """为试卷补绘缺失插图、重绘缺陷图，并逐图渲染 PNG 做 2 轮视觉图文一致性审查与定向重绘，持久化修复报告至任务中心。"""
        exam = self.get_exam(exam_id)
        try:
            book = self._textbooks.get_textbook(exam["textbook_id"])
        except KeyError:
            book = {"subject": "", "grade": ""}
        qs = [dict(q) for q in exam.get("questions") or []]
        orig_svgs = {str(q.get("id") or ""): str(q.get("svg_content") or "") for q in qs}

        run_id = (
            self._tasks.start_run(
                category="figure_repair",
                entity_type="exam",
                entity_id=exam_id,
                entity_title=exam["title"],
                textbook_id=exam["textbook_id"],
                student_id=exam["student_id"],
                trigger_reason=trigger_reason,
                summary="正在进行整卷插图 2 轮视觉一致性检测与修复...",
                payload={"scope": "all"},
            )
            if self._tasks is not None
            else None
        )

        try:
            report = await audit_and_repair_svgs_with_report(
                self._ai,
                qs,
                subject=str(book.get("subject") or ""),
                grade=str(book.get("grade") or ""),
                label_fn=lambda q, idx: f"第 {q.get('question_no') or idx + 1} 题",
                visual_audit=True,
                audit_existing=audit_all,
                fill_missing=False,
                max_visual_rounds=max_visual_rounds,
            )
            changed = [
                q
                for q in qs
                if q.get("svg_content") and str(q.get("svg_content") or "") != orig_svgs.get(str(q.get("id") or ""), "")
            ]
            if changed:
                with self._db.connect() as conn:
                    for q in changed:
                        conn.execute(
                            "UPDATE exam_questions SET svg_content = ? WHERE id = ? AND exam_id = ?",
                            (q["svg_content"], q["id"], exam_id),
                        )
            repaired_count = max(int(report.get("repaired_count") or 0), len(changed))
            if self._tasks is not None and run_id is not None:
                rem = int(report.get("remaining_issue_count") or 0)
                summary = (
                    f"共检 {report['checked_count']} 图：正常 {report['passed_count']}，已修复/补绘 {repaired_count}"
                    + (f"，待复核 {rem}" if rem > 0 else "")
                )
                self._tasks.finish_run(run_id, status="completed", summary=summary, report=report)
            refreshed = self.get_exam(exam_id)
            return {"exam": refreshed, "repaired_count": repaired_count, "report": refreshed.get("latest_figure_report") or report}
        except Exception as exc:
            if self._tasks is not None and run_id is not None:
                self._tasks.finish_run(
                    run_id,
                    status="failed",
                    summary="整卷插图检测修复失败，可点击重试",
                    error_message=str(exc),
                )
            raise

    async def redraw_question_figure(
        self,
        exam_id: str,
        question_id: str,
        *,
        user_hint: str = "",
        trigger_reason: str = "single_redraw",
    ) -> dict[str, Any]:
        """针对试卷中单道题目执行定向重绘（支持可选用户问题说明 + 自动视觉诊断与二次复核），并持久化报告。"""
        exam = self.get_exam(exam_id)
        try:
            book = self._textbooks.get_textbook(exam["textbook_id"])
        except KeyError:
            book = {"subject": "", "grade": ""}
        target = next((dict(q) for q in exam.get("questions") or [] if q["id"] == question_id), None)
        if target is None:
            raise KeyError(f"题目不存在: {question_id}")
        q_label = f"第 {target.get('question_no') or '?'} 题"

        run_id = (
            self._tasks.start_run(
                category="figure_repair",
                entity_type="exam",
                entity_id=exam_id,
                entity_title=exam["title"],
                textbook_id=exam["textbook_id"],
                student_id=exam["student_id"],
                trigger_reason=trigger_reason,
                summary=f"正在定向重绘 {q_label}" + (f"（{user_hint.strip()[:30]}）" if user_hint.strip() else "..."),
                payload={"scope": "single", "question_id": question_id, "user_hint": user_hint.strip()},
            )
            if self._tasks is not None
            else None
        )
        try:
            report = await redraw_single_svg(
                self._ai,
                target,
                subject=str(book.get("subject") or ""),
                grade=str(book.get("grade") or ""),
                user_hint=user_hint,
                label=q_label,
            )
            if target.get("svg_content"):
                with self._db.connect() as conn:
                    conn.execute(
                        "UPDATE exam_questions SET svg_content = ? WHERE id = ? AND exam_id = ?",
                        (target["svg_content"], question_id, exam_id),
                    )
            if self._tasks is not None and run_id is not None:
                self._tasks.finish_run(
                    run_id,
                    status="completed",
                    summary=f"{q_label}：{report.get('issues') or '已重绘'}",
                    report=report,
                )
            refreshed = self.get_exam(exam_id)
            updated_q = next((q for q in refreshed.get("questions") or [] if q["id"] == question_id), None)
            return {"exam": refreshed, "question": updated_q, "report": refreshed.get("latest_figure_report") or report}
        except Exception as exc:
            if self._tasks is not None and run_id is not None:
                self._tasks.finish_run(
                    run_id,
                    status="failed",
                    summary=f"{q_label} 重绘失败",
                    error_message=str(exc),
                )
            raise

    async def backfill_unit_exams(
        self,
        *,
        student_id: str,
        textbook_id: str,
        difficulty: str = "balanced",
        question_count: int = 10,
        weak_point_weighted: bool = True,
        qr_mode: str | None = None,
        concurrency: int = 3,
    ) -> dict[str, Any]:
        """一键增补当前教材尚未出卷的单元测验（已有单单元试卷的单元自动跳过，绝不重复消耗 Token）。"""
        book = self._textbooks.get_textbook(textbook_id)
        all_chapters = book["chapters"]
        if not all_chapters:
            raise ValueError("当前教材尚无单元目录，请先在「系统设置 → 教材书架」识别或添加目录")

        units = [c for c in all_chapters if c["level"] == "unit"] or all_chapters
        existing = self.list_exams(student_id, textbook_id)
        covered_ids = {
            ex["chapter_ids"][0]
            for ex in existing
            if isinstance(ex.get("chapter_ids"), list) and len(ex["chapter_ids"]) == 1
        }
        missing = [u for u in units if u["id"] not in covered_ids]
        if not missing:
            return {
                "total_units": len(units),
                "existing_count": len(units),
                "created_count": 0,
                "failed_count": 0,
                "errors": [],
                "exams": [],
            }

        sem = asyncio.Semaphore(max(1, min(int(concurrency), 4)))
        created: list[dict[str, Any]] = []
        errors: list[str] = []

        async def _gen_one(u: dict[str, Any]) -> None:
            async with sem:
                try:
                    ex = await self.generate_exam(
                        student_id=student_id,
                        textbook_id=textbook_id,
                        exam_type="unit",
                        chapter_ids=[u["id"]],
                        difficulty=difficulty,
                        question_count=question_count,
                        weak_point_weighted=weak_point_weighted,
                        qr_mode=qr_mode,
                    )
                    created.append(ex)
                except Exception as exc:
                    errors.append(f"《{u['title']}》组卷失败: {exc}")

        await asyncio.gather(*(_gen_one(u) for u in missing))
        return {
            "total_units": len(units),
            "existing_count": len(units) - len(missing),
            "created_count": len(created),
            "failed_count": len(errors),
            "errors": errors,
            "exams": created,
        }

    def update_qr_mode(self, exam_id: str, qr_mode: str) -> dict[str, Any]:
        if qr_mode not in ("lan_web", "offline_text", "both"):
            raise ValueError("不支持的二维码模式")
        with self._db.connect() as conn:
            conn.execute("UPDATE exams SET qr_mode = ? WHERE id = ?", (qr_mode, exam_id))
        return self.get_exam(exam_id)

    def attach_question_image(self, exam_id: str, question_id: str, image_bytes: bytes, filename: str) -> dict[str, Any]:
        ext = Path(filename or "fig.png").suffix.lower()
        if ext not in (".png", ".jpg", ".jpeg", ".webp", ".gif"):
            ext = ".png"
        dest = self._figures_dir() / f"{question_id}_{uuid.uuid4().hex[:6]}{ext}"
        dest.write_bytes(image_bytes)
        rel_url = f"/uploads/figures/{dest.name}"
        with self._db.connect() as conn:
            conn.execute(
                "UPDATE exam_questions SET image_path = ? WHERE id = ? AND exam_id = ?",
                (rel_url, question_id, exam_id),
            )
        return self.get_exam(exam_id)

    def mark_question_wrong(
        self,
        exam_id: str,
        question_id: str,
        *,
        is_wrong: bool = True,
        source_type: str = "exam",
        student_answer_md: str = "",
        error_reason: str = "概念不清",
    ) -> dict[str, Any]:
        """电脑端或手机扫码页一键标错：自动同步收录进错题本并触发掌握度算法更新。"""
        exam = self.get_exam(exam_id)
        question = next((q for q in exam["questions"] if q["id"] == question_id), None)
        if question is None:
            raise KeyError(f"题目不存在: {question_id}")

        mistake_id = question.get("mistake_id")
        mistake_obj = None
        if is_wrong:
            first_ch = exam["chapter_ids"][0] if exam.get("chapter_ids") else None
            mistake_obj = self._mistakes.add_mistake(
                student_id=exam["student_id"],
                textbook_id=exam["textbook_id"],
                chapter_id=first_ch,
                source_type=source_type if source_type in ("exam", "exam_mobile") else "exam",
                source_ref_id=f"eq:{question_id}",
                knowledge_point=question.get("knowledge_point") or exam["title"],
                stem_md=question["stem_md"],
                options=question.get("options") or [],
                correct_answer_md=question.get("answer_md") or "",
                analysis_md=question.get("analysis_md") or "",
                student_answer_md=student_answer_md,
                error_reason=error_reason or "概念不清",
                image_path=question.get("image_path") or "",
                svg_content=question.get("svg_content") or "",
            )
            mistake_id = mistake_obj["id"]
            with self._db.connect() as conn:
                conn.execute(
                    "UPDATE exam_questions SET is_marked_wrong = 1, mistake_id = ? WHERE id = ?",
                    (mistake_id, question_id),
                )
        else:
            with self._db.connect() as conn:
                conn.execute(
                    "UPDATE exam_questions SET is_marked_wrong = 0 WHERE id = ?",
                    (question_id,),
                )
        return {"exam": self.get_exam(exam_id), "mistake": mistake_obj}

    def batch_mark_wrong(
        self,
        exam_id: str,
        items: list[dict[str, Any]],
        *,
        source_type: str = "exam",
    ) -> dict[str, Any]:
        """将拍照对照答案核对出的多道错题一键批量标错并同步收入错题本。"""
        marked_ids: list[str] = []
        for it in items:
            qid = str(it.get("question_id") or "").strip()
            if not qid:
                continue
            self.mark_question_wrong(
                exam_id,
                qid,
                is_wrong=True,
                source_type=source_type,
                student_answer_md=str(it.get("student_answer_md") or "").strip(),
                error_reason=str(it.get("error_reason") or "概念不清").strip() or "概念不清",
            )
            marked_ids.append(qid)
        return {"exam": self.get_exam(exam_id), "marked_count": len(marked_ids), "marked_question_ids": marked_ids}

    async def photo_check_exam(
        self,
        exam_id: str,
        image_bytes: bytes,
        filename: str = "exam_check.jpg",
        *,
        auto_mark_wrong: bool = False,
        source_type: str = "exam",
    ) -> dict[str, Any]:
        """拍照对照当前试卷标准答案：视觉 AI 逐题核对学生手写作答，返回正误与错因并支持一键同步标错。"""
        if not image_bytes:
            raise ValueError("请上传清晰的作答试卷照片")
        exam = self.get_exam(exam_id)
        questions = exam.get("questions") or []
        if not questions:
            raise ValueError("当前试卷没有可核对的题目")

        ext = Path(filename or "exam_check.jpg").suffix.lower()
        mime_map = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png", ".webp": "image/webp"}
        if ext not in mime_map:
            ext = ".jpg"
        photos_dir = self._config_loader.resolve_path(self._config_loader.load().paths.uploads_dir) / "photos"
        photos_dir.mkdir(parents=True, exist_ok=True)
        dest = photos_dir / f"exchk_{exam_id}_{uuid.uuid4().hex[:6]}{ext}"
        dest.write_bytes(image_bytes)
        photo_url = f"/uploads/photos/{dest.name}"

        q_by_no: dict[int, dict[str, Any]] = {}
        ref_lines: list[str] = []
        for idx, q in enumerate(questions, start=1):
            qno = int(q.get("question_no") or idx)
            q_by_no[qno] = q
            opts_txt = f" 选项: {' / '.join(q['options'])}" if q.get("options") else ""
            ref_lines.append(
                f"第 {qno} 题（知识点：{q.get('knowledge_point') or ''}）：{q['stem_md']}{opts_txt}\n"
                f"  标准答案：{q.get('answer_md') or ''}"
            )

        user_prompt = (
            f"试卷标题：《{exam['title']}》（共 {len(questions)} 题）。\n"
            f"请仔细识别照片中学生的手写/勾选答案，严格对照下方试卷标准答案逐题判分：\n\n"
            + "\n".join(ref_lines)
        )
        raw = await self._ai.complete_json(
            EXAM_PHOTO_CHECK_SYSTEM,
            user_prompt,
            role="strong_vision",
            images=[(image_bytes, mime_map[ext])],
            temperature=0.1,
            thinking_budget=1024,
        )

        raw_items = raw.get("items") if isinstance(raw.get("items"), list) else []
        checked_items: list[dict[str, Any]] = []
        auto_wrong_payload: list[dict[str, Any]] = []
        for it in raw_items:
            if not isinstance(it, dict):
                continue
            try:
                qno = int(str(it.get("question_no") or "").strip())
            except Exception:
                continue
            matched_q = q_by_no.get(qno)
            if matched_q is None:
                continue
            is_corr = bool(it.get("is_correct"))
            err_reason = "" if is_corr else (str(it.get("error_reason") or "计算失误").strip() or "计算失误")
            stu_ans = str(it.get("student_answer_md") or "").strip()
            entry = {
                "question_id": matched_q["id"],
                "question_no": qno,
                "knowledge_point": matched_q.get("knowledge_point") or "",
                "stem_md": matched_q.get("stem_md") or "",
                "correct_answer_md": matched_q.get("answer_md") or "",
                "analysis_md": matched_q.get("analysis_md") or "",
                "student_answer_md": stu_ans,
                "is_correct": is_corr,
                "error_reason": err_reason,
                "comment_md": str(it.get("comment_md") or "").strip(),
                "matched_status": str(it.get("matched_status") or "checked"),
            }
            checked_items.append(entry)
            if not is_corr:
                auto_wrong_payload.append(
                    {"question_id": matched_q["id"], "student_answer_md": stu_ans, "error_reason": err_reason}
                )

        marked_count = 0
        if auto_mark_wrong and auto_wrong_payload:
            res_mark = self.batch_mark_wrong(exam_id, auto_wrong_payload, source_type=source_type)
            marked_count = res_mark["marked_count"]
            exam = res_mark["exam"]

        correct_cnt = sum(1 for x in checked_items if x["is_correct"])
        wrong_cnt = sum(1 for x in checked_items if not x["is_correct"])
        return {
            "exam": exam,
            "photo_url": photo_url,
            "summary": str(raw.get("summary") or f"共核对 {len(checked_items)} 题，答对 {correct_cnt} 题，答错 {wrong_cnt} 题。").strip(),
            "checked_count": len(checked_items),
            "correct_count": correct_cnt,
            "wrong_count": wrong_cnt,
            "auto_marked_count": marked_count,
            "items": checked_items,
        }
