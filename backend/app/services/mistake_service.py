"""模块 4：错题收集、FSRS 间隔复习队列、AI 同类变式防背答案验证与知识点掌握度聚合服务。"""

from __future__ import annotations

import json
import uuid
from typing import Any

from app.ai.prompts import MISTAKE_VARIANT_SYSTEM
from app.ai.service import AIService
from app.core.database import DatabaseManager
from app.infra.svg_sanitizer import safe_sanitize_svg
from app.services.fsrs import (
    FSRSState,
    compute_knowledge_point_mastery,
    compute_retrievability,
    format_iso_utc,
    parse_iso_utc,
    update_fsrs_schedule,
    utc_now,
)


def _safe_svg(raw: str) -> str:
    return safe_sanitize_svg(raw)


class MistakeService:
    """管理多源错题入库、FSRS 复习调度、变式题生成与校验、知识点掌握度热力统计。"""

    def __init__(self, db: DatabaseManager, ai: AIService) -> None:
        self._db = db
        self._ai = ai

    def _hydrate_row(self, row: Any) -> dict[str, Any]:
        d = dict(row)
        try:
            d["options"] = json.loads(d.pop("options_json", "[]") or "[]")
        except Exception:
            d["options"] = []
        raw_var = d.pop("pending_variant_json", "") or ""
        try:
            d["pending_variant"] = json.loads(raw_var) if raw_var else None
        except Exception:
            d["pending_variant"] = None

        now = utc_now()
        last_dt = parse_iso_utc(d.get("last_review_at")) or parse_iso_utc(d.get("created_at"))
        elapsed = max(0.0, (now - last_dt).total_seconds() / 86400.0) if last_dt else 0.0
        d["retrievability"] = round(compute_retrievability(elapsed, float(d.get("fsrs_stability") or 1.0)), 3)
        next_dt = parse_iso_utc(d.get("next_review_at"))
        d["is_due"] = bool(
            d["state"] != "mastered"
            and (d["state"] == "variant_check" or next_dt is None or next_dt <= now)
        )
        return d

    def recalculate_knowledge_mastery(
        self,
        student_id: str,
        textbook_id: str | None,
        knowledge_point: str,
        chapter_id: str | None = None,
    ) -> dict[str, Any]:
        """重新聚合指定知识点下的所有错题与变式验证表现，刷新 knowledge_mastery 表。"""
        kp = (knowledge_point or "综合知识点").strip() or "综合知识点"
        tb_id = (textbook_id or "").strip()
        self._db.run_migrations()

        with self._db.connect() as conn:
            if tb_id:
                rows = conn.execute(
                    "SELECT * FROM mistakes WHERE student_id = ? AND COALESCE(textbook_id, '') = ? AND knowledge_point = ?",
                    (student_id, tb_id, kp),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM mistakes WHERE student_id = ? AND knowledge_point = ?",
                    (student_id, kp),
                ).fetchall()

            mistake_list = [dict(r) for r in rows]
            if not mistake_list:
                conn.execute(
                    "DELETE FROM knowledge_mastery WHERE student_id = ? AND textbook_id = ? AND knowledge_point = ?",
                    (student_id, tb_id, kp),
                )
                return {"knowledge_point": kp, "mastery_score": 100.0, "mistake_count": 0}

            ids = [m["id"] for m in mistake_list]
            placeholders = ",".join("?" for _ in ids)
            var_rows = conn.execute(
                f"SELECT * FROM mistake_reviews WHERE review_mode = 'variant' AND mistake_id IN ({placeholders})",
                ids,
            ).fetchall()

            stats = compute_knowledge_point_mastery(mistake_list, [dict(v) for v in var_rows])
            ch_id = chapter_id or next((m.get("chapter_id") or "" for m in mistake_list if m.get("chapter_id")), "")
            conn.execute(
                """
                INSERT INTO knowledge_mastery (
                    id, student_id, textbook_id, chapter_id, knowledge_point,
                    mastery_score, mistake_count, mastered_count, variant_pass_rate, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, datetime('now'))
                ON CONFLICT(student_id, textbook_id, knowledge_point) DO UPDATE SET
                    chapter_id = CASE WHEN excluded.chapter_id != '' THEN excluded.chapter_id ELSE knowledge_mastery.chapter_id END,
                    mastery_score = excluded.mastery_score,
                    mistake_count = excluded.mistake_count,
                    mastered_count = excluded.mastered_count,
                    variant_pass_rate = excluded.variant_pass_rate,
                    updated_at = datetime('now')
                """,
                (
                    f"km_{uuid.uuid4().hex[:10]}",
                    student_id,
                    tb_id,
                    ch_id,
                    kp,
                    stats["mastery_score"],
                    stats["mistake_count"],
                    stats["mastered_count"],
                    stats["variant_pass_rate"],
                ),
            )
        return {"knowledge_point": kp, **stats}

    def add_mistake(
        self,
        *,
        student_id: str,
        stem_md: str,
        correct_answer_md: str = "",
        analysis_md: str = "",
        student_answer_md: str = "",
        knowledge_point: str = "综合知识点",
        error_reason: str = "概念不清",
        options: list[str] | None = None,
        textbook_id: str | None = None,
        chapter_id: str | None = None,
        source_type: str = "manual",
        source_ref_id: str = "",
        image_path: str = "",
        svg_content: str = "",
    ) -> dict[str, Any]:
        """收录一道新错题（同一来源 source_ref_id 自动幂等更新），并刷新知识点掌握度。"""
        self._db.run_migrations()
        clean_stem = (stem_md or "").strip()
        if not clean_stem:
            raise ValueError("错题题干不能为空")
        kp = (knowledge_point or "综合知识点").strip() or "综合知识点"
        safe_svg = _safe_svg(svg_content)
        now_str = format_iso_utc(utc_now())

        with self._db.connect() as conn:
            if source_ref_id:
                existing = conn.execute(
                    "SELECT id FROM mistakes WHERE student_id = ? AND source_ref_id = ?",
                    (student_id, source_ref_id),
                ).fetchone()
                if existing is not None:
                    mid = existing["id"]
                    conn.execute(
                        """
                        UPDATE mistakes
                        SET error_reason = ?, student_answer_md = ?, state = 'learning',
                            fsrs_stability = MAX(0.5, fsrs_stability * 0.5),
                            fsrs_lapses = fsrs_lapses + 1,
                            next_review_at = ?, updated_at = datetime('now')
                        WHERE id = ?
                        """,
                        (error_reason or "概念不清", student_answer_md, now_str, mid),
                    )
                    row = conn.execute("SELECT * FROM mistakes WHERE id = ?", (mid,)).fetchone()
                    self.recalculate_knowledge_mastery(student_id, textbook_id, kp, chapter_id)
                    return self._hydrate_row(row)

            mid = f"mis_{uuid.uuid4().hex[:10]}"
            conn.execute(
                """
                INSERT INTO mistakes (
                    id, student_id, textbook_id, chapter_id, source_type, source_ref_id,
                    knowledge_point, stem_md, options_json, correct_answer_md, analysis_md,
                    student_answer_md, error_reason, image_path, svg_content,
                    state, fsrs_stability, fsrs_difficulty, fsrs_reps, fsrs_lapses, next_review_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'new', 1.0, 5.5, 0, 0, ?)
                """,
                (
                    mid,
                    student_id,
                    textbook_id or None,
                    chapter_id or None,
                    source_type,
                    source_ref_id,
                    kp,
                    clean_stem,
                    json.dumps(options or [], ensure_ascii=False),
                    correct_answer_md,
                    analysis_md,
                    student_answer_md,
                    error_reason or "概念不清",
                    image_path,
                    safe_svg,
                    now_str,
                ),
            )
            row = conn.execute("SELECT * FROM mistakes WHERE id = ?", (mid,)).fetchone()

        self.recalculate_knowledge_mastery(student_id, textbook_id, kp, chapter_id)
        return self._hydrate_row(row)

    def list_mistakes(
        self,
        *,
        student_id: str,
        textbook_id: str | None = None,
        state: str | None = None,
        due_only: bool = False,
        knowledge_point: str | None = None,
    ) -> list[dict[str, Any]]:
        self._db.run_migrations()
        clauses = ["student_id = ?"]
        params: list[Any] = [student_id]
        if textbook_id:
            clauses.append("textbook_id = ?")
            params.append(textbook_id)
        if state:
            clauses.append("state = ?")
            params.append(state)
        if knowledge_point:
            clauses.append("knowledge_point = ?")
            params.append(knowledge_point)

        with self._db.connect() as conn:
            rows = conn.execute(
                f"SELECT * FROM mistakes WHERE {' AND '.join(clauses)} ORDER BY next_review_at ASC, created_at DESC",
                params,
            ).fetchall()
        items = [self._hydrate_row(r) for r in rows]
        if due_only:
            items = [x for x in items if x["is_due"]]
        return items

    def get_mistake(self, mistake_id: str) -> dict[str, Any]:
        self._db.run_migrations()
        with self._db.connect() as conn:
            row = conn.execute("SELECT * FROM mistakes WHERE id = ?", (mistake_id,)).fetchone()
            if row is None:
                raise KeyError(f"错题不存在: {mistake_id}")
            reviews = conn.execute(
                "SELECT * FROM mistake_reviews WHERE mistake_id = ? ORDER BY reviewed_at DESC LIMIT 20",
                (mistake_id,),
            ).fetchall()
        item = self._hydrate_row(row)
        item["reviews"] = [dict(r) for r in reviews]
        return item

    def delete_mistake(self, mistake_id: str) -> None:
        self._db.run_migrations()
        with self._db.connect() as conn:
            row = conn.execute(
                "SELECT student_id, textbook_id, knowledge_point FROM mistakes WHERE id = ?",
                (mistake_id,),
            ).fetchone()
            conn.execute("DELETE FROM mistakes WHERE id = ?", (mistake_id,))
        if row:
            self.recalculate_knowledge_mastery(row["student_id"], row["textbook_id"], row["knowledge_point"])

    async def generate_variant_for_mistake(self, mistake_id: str, *, force: bool = False) -> dict[str, Any]:
        """为错题生成 AI 同类变式题（防“背答案”验证核心步骤）。"""
        item = self.get_mistake(mistake_id)
        if item.get("pending_variant") and not force:
            return item["pending_variant"]

        prompt = (
            f"原题知识点：{item['knowledge_point']}\n"
            f"原题题干：{item['stem_md']}\n"
            f"原题选项：{json.dumps(item['options'], ensure_ascii=False)}\n"
            f"原题参考答案：{item['correct_answer_md']}\n"
            f"原题解析：{item['analysis_md']}\n"
            f"学生常见错因：{item['error_reason']}\n"
            "请命制一道更换条件/数值但考查同一方法的高质量同类变式检验题。"
        )
        result = await self._ai.complete_json(
            MISTAKE_VARIANT_SYSTEM,
            prompt,
            role="strong",
            temperature=0.35,
            thinking_budget=1024,
        )
        variant = {
            "knowledge_point": str(result.get("knowledge_point") or item["knowledge_point"]).strip(),
            "variation_note": str(result.get("variation_note") or "更换条件与数据，验证同类方法迁移能力").strip(),
            "stem_md": str(result.get("stem_md") or "").strip(),
            "options": result.get("options") if isinstance(result.get("options"), list) else [],
            "answer_md": str(result.get("answer_md") or "").strip(),
            "analysis_md": str(result.get("analysis_md") or "").strip(),
            "svg_content": _safe_svg(str(result.get("svg_content") or "")),
        }
        if not variant["stem_md"]:
            raise ValueError("AI 未能生成有效的变式题题干")

        with self._db.connect() as conn:
            conn.execute(
                "UPDATE mistakes SET pending_variant_json = ?, updated_at = datetime('now') WHERE id = ?",
                (json.dumps(variant, ensure_ascii=False), mistake_id),
            )
        return variant

    def submit_review(
        self,
        mistake_id: str,
        *,
        rating: int,
        review_mode: str = "original",
        student_response_md: str = "",
    ) -> dict[str, Any]:
        """提交一次原题或变式题复习结果，驱动 FSRS 调度更新与知识点掌握度重算。"""
        item = self.get_mistake(mistake_id)
        mode = "variant" if review_mode == "variant" else "original"
        now = utc_now()
        cur_state = FSRSState(
            state=item["state"],
            stability=float(item["fsrs_stability"]),
            difficulty=float(item["fsrs_difficulty"]),
            reps=int(item["fsrs_reps"]),
            lapses=int(item["fsrs_lapses"]),
            last_review_at=parse_iso_utc(item.get("last_review_at")),
            next_review_at=parse_iso_utc(item.get("next_review_at")) or now,
        )
        upd = update_fsrs_schedule(cur_state, rating=rating, review_mode=mode, now=now)
        is_correct = 1 if int(rating) >= 2 else 0

        # 通过变式题后清空待检验变式缓存；若下次再次进入门禁再生成全新变式题
        clear_variant = mode == "variant"
        with self._db.connect() as conn:
            conn.execute(
                """
                INSERT INTO mistake_reviews (
                    id, mistake_id, student_id, review_mode, rating, is_correct,
                    variant_question_json, student_response_md,
                    stability_before, stability_after, difficulty_before, difficulty_after, reviewed_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    f"rev_{uuid.uuid4().hex[:10]}",
                    mistake_id,
                    item["student_id"],
                    mode,
                    int(rating),
                    is_correct,
                    json.dumps(item["pending_variant"], ensure_ascii=False) if (mode == "variant" and item.get("pending_variant")) else "",
                    student_response_md,
                    cur_state.stability,
                    upd.stability,
                    cur_state.difficulty,
                    upd.difficulty,
                    format_iso_utc(now),
                ),
            )
            conn.execute(
                """
                UPDATE mistakes
                SET state = ?, fsrs_stability = ?, fsrs_difficulty = ?, fsrs_reps = ?, fsrs_lapses = ?,
                    last_review_at = ?, next_review_at = ?,
                    pending_variant_json = CASE WHEN ? THEN '' ELSE pending_variant_json END,
                    updated_at = datetime('now')
                WHERE id = ?
                """,
                (
                    upd.state,
                    upd.stability,
                    upd.difficulty,
                    upd.reps,
                    upd.lapses,
                    format_iso_utc(now),
                    format_iso_utc(upd.next_review_at),
                    1 if clear_variant else 0,
                    mistake_id,
                ),
            )

        mastery = self.recalculate_knowledge_mastery(
            item["student_id"], item.get("textbook_id"), item["knowledge_point"], item.get("chapter_id")
        )
        updated_item = self.get_mistake(mistake_id)
        return {
            "mistake": updated_item,
            "schedule": {
                "state": upd.state,
                "stability_days": upd.stability,
                "difficulty": upd.difficulty,
                "interval_days": upd.interval_days,
                "next_review_at": format_iso_utc(upd.next_review_at),
                "requires_variant_check": upd.requires_variant_check,
            },
            "knowledge_mastery": mastery,
        }

    def get_mastery_overview(self, student_id: str, textbook_id: str | None = None) -> dict[str, Any]:
        """返回学生当前错题统计、到期数量与知识点 0-100% 掌握度热力分布。"""
        all_items = self.list_mistakes(student_id=student_id, textbook_id=textbook_id)
        due_count = sum(1 for x in all_items if x["is_due"])
        variant_count = sum(1 for x in all_items if x["state"] == "variant_check")
        mastered_count = sum(1 for x in all_items if x["state"] == "mastered")

        with self._db.connect() as conn:
            if textbook_id:
                kp_rows = conn.execute(
                    """
                    SELECT * FROM knowledge_mastery
                    WHERE student_id = ? AND textbook_id = ?
                    ORDER BY mastery_score ASC, mistake_count DESC
                    """,
                    (student_id, textbook_id),
                ).fetchall()
            else:
                kp_rows = conn.execute(
                    """
                    SELECT * FROM knowledge_mastery
                    WHERE student_id = ?
                    ORDER BY mastery_score ASC, mistake_count DESC
                    """,
                    (student_id,),
                ).fetchall()

        knowledge_points = [dict(r) for r in kp_rows]
        avg_mastery = (
            round(sum(k["mastery_score"] for k in knowledge_points) / len(knowledge_points), 1)
            if knowledge_points
            else 100.0
        )
        return {
            "total_mistakes": len(all_items),
            "due_count": due_count,
            "variant_check_count": variant_count,
            "mastered_count": mastered_count,
            "average_mastery": avg_mastery,
            "knowledge_points": knowledge_points,
        }

    def get_weak_knowledge_points(
        self,
        student_id: str,
        textbook_id: str | None = None,
        *,
        limit: int = 8,
    ) -> list[dict[str, Any]]:
        """供「难点提高」与「试卷组卷」拉取最薄弱的知识点列表及其权重。"""
        overview = self.get_mastery_overview(student_id=student_id, textbook_id=textbook_id)
        weak = [k for k in overview["knowledge_points"] if float(k["mastery_score"]) < 85.0]
        return weak[:limit]
