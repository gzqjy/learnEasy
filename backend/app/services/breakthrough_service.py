"""模块 2：难点提高服务（高频重难点模型、通法陷阱、一题多解、互动变式题及薄弱点定向强化）。"""

from __future__ import annotations

import json
import uuid
from typing import Any

from app.ai.figure_helper import (
    audit_and_repair_svgs_with_report,
    backfill_missing_svgs,
    merge_figure_reports,
    redraw_single_svg,
)
from app.ai.prompts import BREAKTHROUGH_DIFF_SYNC_SYSTEM, BREAKTHROUGH_GUIDE_SYSTEM
from app.ai.service import AIService
from app.core.database import DatabaseManager
from app.infra.svg_sanitizer import safe_sanitize_svg
from app.services.mistake_service import MistakeService
from app.services.textbook_service import TextbookService, compact_chapter_md, compute_content_hash


def _safe_svg(raw: str) -> str:
    return safe_sanitize_svg(raw)


class BreakthroughService:
    """生成并管理模块 2「难点提高」内容，支持结合学生薄弱错题定向强化并打通错题收录。"""

    def __init__(
        self,
        db: DatabaseManager,
        ai: AIService,
        textbooks: TextbookService,
        mistakes: MistakeService,
    ) -> None:
        self._db = db
        self._ai = ai
        self._textbooks = textbooks
        self._mistakes = mistakes
        self._tasks: Any = None

    def bind_task_center(self, tasks: Any) -> None:
        self._tasks = tasks

    def _hydrate(self, row: Any) -> dict[str, Any]:
        d = dict(row)
        d["targeted_weak_points"] = bool(d.get("targeted_weak_points"))
        for field in ("models", "methods", "traps", "multi_solutions", "practices"):
            raw = d.pop(f"{field}_json", "[]") or "[]"
            try:
                d[field] = json.loads(raw)
            except Exception:
                d[field] = []
        d["latest_figure_report"] = (
            self._tasks.get_latest_figure_report("breakthrough_guide", str(d["id"])) if self._tasks is not None else None
        )
        return d

    def get_guide(self, student_id: str, chapter_id: str, *, auto_clone: bool = True) -> dict[str, Any] | None:
        self._db.run_migrations()
        with self._db.connect() as conn:
            row = conn.execute(
                "SELECT * FROM breakthrough_guides WHERE student_id = ? AND chapter_id = ?",
                (student_id, chapter_id),
            ).fetchone()
            if row is not None:
                return self._hydrate(row)
            if not auto_clone or not student_id:
                return None

            # 多学生自动复用基线：若其他学生已生成该章节难点提高，优先克隆通用基线给当前学生（各自保留独立定向重生成）
            stu = conn.execute("SELECT id FROM students WHERE id = ?", (student_id,)).fetchone()
            if stu is None:
                return None
            donor = conn.execute(
                """
                SELECT * FROM breakthrough_guides
                WHERE chapter_id = ?
                ORDER BY targeted_weak_points ASC, updated_at DESC
                LIMIT 1
                """,
                (chapter_id,),
            ).fetchone()
            if donor is None:
                return None

            new_id = f"bg_{uuid.uuid4().hex[:10]}"
            conn.execute(
                """
                INSERT OR IGNORE INTO breakthrough_guides (
                    id, student_id, textbook_id, chapter_id, title, targeted_weak_points,
                    models_json, methods_json, traps_json, multi_solutions_json, practices_json, source_hash, updated_at
                ) VALUES (?, ?, ?, ?, ?, 0, ?, ?, ?, ?, ?, ?, datetime('now'))
                """,
                (
                    new_id,
                    student_id,
                    donor["textbook_id"],
                    chapter_id,
                    donor["title"],
                    donor["models_json"],
                    donor["methods_json"],
                    donor["traps_json"],
                    donor["multi_solutions_json"],
                    donor["practices_json"],
                    donor["source_hash"] if "source_hash" in donor.keys() else "",
                ),
            )
            cloned = conn.execute(
                "SELECT * FROM breakthrough_guides WHERE student_id = ? AND chapter_id = ?",
                (student_id, chapter_id),
            ).fetchone()
            return self._hydrate(cloned) if cloned else None

    def get_guide_by_id(self, guide_id: str) -> dict[str, Any]:
        self._db.run_migrations()
        with self._db.connect() as conn:
            row = conn.execute("SELECT * FROM breakthrough_guides WHERE id = ?", (guide_id,)).fetchone()
        if row is None:
            raise KeyError(f"难点提高方案不存在: {guide_id}")
        return self._hydrate(row)

    async def generate_guide(
        self,
        *,
        student_id: str,
        chapter_id: str,
        target_weak_points: bool = True,
        force: bool = False,
        full_overwrite: bool = False,
    ) -> dict[str, Any]:
        """基于章节教材内容 + 可选当前学生薄弱错题，生成难点提高与互动变式题（已存在时重新生成默认仅做增量增删）。"""
        existing = self.get_guide(student_id, chapter_id)
        if existing is not None and not force:
            return existing
        if existing is not None and force and not full_overwrite:
            return await self.sync_guide_diff(
                student_id=student_id,
                chapter_id=chapter_id,
                target_weak_points=target_weak_points,
                force_diff=True,
            )

        book, ch, content_md = await self._textbooks.get_chapter_content_md(chapter_id)
        weak_hint = ""
        used_weak = False
        if target_weak_points:
            weak_kps = self._mistakes.get_weak_knowledge_points(student_id, book["id"], limit=6)
            if weak_kps:
                used_weak = True
                weak_lines = [
                    f"- {k['knowledge_point']}（当前掌握度 {k['mastery_score']}%，累计错题 {k['mistake_count']} 道）"
                    for k in weak_kps
                ]
                weak_hint = "\n\n【学生近期薄弱知识点（请重点针对这些薄弱环节拆解模型并命制变式训练）】\n" + "\n".join(weak_lines)

        compact_md = compact_chapter_md(content_md, max_chars=9000)
        src_hash = compute_content_hash(content_md)
        prompt = (
            f"教材：《{book['title']}》（学科：{book['subject']}，年级：{book['grade']}）\n"
            f"当前单元/章节：{ch['title']}（第 {ch['start_page']}-{ch['end_page']} 页）"
            f"{weak_hint}\n\n"
            f"【教材原文内容】\n{compact_md}"
        )
        data = await self._ai.complete_json(
            BREAKTHROUGH_GUIDE_SYSTEM,
            prompt,
            role="strong",
            temperature=0.3,
            thinking_budget=1024,
        )

        raw_models = data.get("models") if isinstance(data.get("models"), list) else []
        cleaned_models: list[dict[str, Any]] = []
        for m in raw_models:
            if not isinstance(m, dict):
                continue
            item = dict(m)
            item["svg_content"] = _safe_svg(str(item.get("svg_content") or ""))
            cleaned_models.append(item)
        await backfill_missing_svgs(
            self._ai,
            cleaned_models,
            subject=str(book.get("subject") or ""),
            grade=str(book.get("grade") or ""),
            text_key="pattern_md",
            options_key=None,
            answer_key="key_idea_md",
            analysis_key=None,
            visual_audit=True,
            audit_existing=True,
            max_visual_rounds=2,
        )

        raw_multi = data.get("multi_solutions") if isinstance(data.get("multi_solutions"), list) else []
        cleaned_multi: list[dict[str, Any]] = []
        for ms in raw_multi:
            if not isinstance(ms, dict):
                continue
            mitem = dict(ms)
            mitem["svg_content"] = _safe_svg(str(mitem.get("svg_content") or ""))
            cleaned_multi.append(mitem)
        await backfill_missing_svgs(
            self._ai,
            cleaned_multi,
            subject=str(book.get("subject") or ""),
            grade=str(book.get("grade") or ""),
            text_key="problem_md",
            options_key=None,
            answer_key=None,
            analysis_key=None,
            visual_audit=True,
            audit_existing=True,
            max_visual_rounds=2,
        )

        practices = data.get("practices") if isinstance(data.get("practices"), list) else []
        cleaned_practices: list[dict[str, Any]] = []
        for idx, p in enumerate(practices, start=1):
            if not isinstance(p, dict):
                continue
            cleaned_practices.append(
                {
                    "id": str(p.get("id") or f"bp_{idx}"),
                    "difficulty": str(p.get("difficulty") or "medium"),
                    "knowledge_point": str(p.get("knowledge_point") or ch["title"]).strip(),
                    "stem_md": str(p.get("stem_md") or "").strip(),
                    "options": p.get("options") if isinstance(p.get("options"), list) else [],
                    "answer_md": str(p.get("answer_md") or "").strip(),
                    "analysis_md": str(p.get("analysis_md") or "").strip(),
                    "svg_content": _safe_svg(str(p.get("svg_content") or "")),
                }
            )
        await backfill_missing_svgs(
            self._ai,
            cleaned_practices,
            subject=str(book.get("subject") or ""),
            grade=str(book.get("grade") or ""),
            visual_audit=True,
            audit_existing=True,
            max_visual_rounds=2,
        )

        guide_id = existing["id"] if existing else f"bg_{uuid.uuid4().hex[:10]}"
        title = f"{ch['title']} · 难点提高"
        with self._db.connect() as conn:
            conn.execute(
                """
                INSERT INTO breakthrough_guides (
                    id, student_id, textbook_id, chapter_id, title, targeted_weak_points,
                    models_json, methods_json, traps_json, multi_solutions_json, practices_json, source_hash, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, datetime('now'))
                ON CONFLICT(student_id, chapter_id) DO UPDATE SET
                    title = excluded.title,
                    targeted_weak_points = excluded.targeted_weak_points,
                    models_json = excluded.models_json,
                    methods_json = excluded.methods_json,
                    traps_json = excluded.traps_json,
                    multi_solutions_json = excluded.multi_solutions_json,
                    practices_json = excluded.practices_json,
                    source_hash = excluded.source_hash,
                    updated_at = datetime('now')
                """,
                (
                    guide_id,
                    student_id,
                    book["id"],
                    chapter_id,
                    title,
                    1 if used_weak else 0,
                    json.dumps(cleaned_models, ensure_ascii=False),
                    json.dumps(data.get("methods") if isinstance(data.get("methods"), list) else [], ensure_ascii=False),
                    json.dumps(data.get("traps") if isinstance(data.get("traps"), list) else [], ensure_ascii=False),
                    json.dumps(cleaned_multi, ensure_ascii=False),
                    json.dumps(cleaned_practices, ensure_ascii=False),
                    src_hash,
                ),
            )
        return self.get_guide_by_id(guide_id)

    async def sync_guide_diff(
        self,
        *,
        student_id: str,
        chapter_id: str,
        target_weak_points: bool = True,
        force_diff: bool = False,
    ) -> dict[str, Any]:
        """难点提高智能增量增删同步：默认原文未变零 Token 跳过；force_diff=True（重新生成）时强制比对教材仅做增删，原样保留未改动条目与插图。"""
        existing = self.get_guide(student_id, chapter_id)
        if existing is None:
            return await self.generate_guide(
                student_id=student_id,
                chapter_id=chapter_id,
                target_weak_points=target_weak_points,
                force=False,
            )

        book, ch, content_md = await self._textbooks.get_chapter_content_md(chapter_id)
        new_hash = compute_content_hash(content_md)
        old_hash = str(existing.get("source_hash") or "").strip()
        if not force_diff and old_hash and old_hash == new_hash:
            return existing

        weak_hint = ""
        used_weak = False
        if target_weak_points:
            weak_kps = self._mistakes.get_weak_knowledge_points(student_id, book["id"], limit=6)
            if weak_kps:
                used_weak = True
                weak_lines = [
                    f"- {k['knowledge_point']}（当前掌握度 {k['mastery_score']}%，累计错题 {k['mistake_count']} 道）"
                    for k in weak_kps
                ]
                weak_hint = "\n\n【学生近期薄弱知识点（仅当当前方案尚未覆盖时补充对应模型或变式题，切勿删掉已有良好条目）】\n" + "\n".join(weak_lines)

        existing_models = list(existing.get("models") or [])
        existing_methods = list(existing.get("methods") or [])
        existing_traps = list(existing.get("traps") or [])
        existing_multi = list(existing.get("multi_solutions") or [])
        existing_practices = list(existing.get("practices") or [])
        compact_existing = {
            "models": [m.get("title", "") for m in existing_models if isinstance(m, dict)],
            "methods": [m.get("title", "") for m in existing_methods if isinstance(m, dict)],
            "traps": [t.get("title", "") for t in existing_traps if isinstance(t, dict)],
            "multi_solutions": [ms.get("title", "") for ms in existing_multi if isinstance(ms, dict)],
            "practices": [{"id": p.get("id", ""), "knowledge_point": p.get("knowledge_point", "")} for p in existing_practices if isinstance(p, dict)],
        }
        compact_md = compact_chapter_md(content_md, max_chars=9000)
        prompt = (
            f"教材：《{book['title']}》（学科：{book['subject']}，年级：{book['grade']}）\n"
            f"章节：{ch['title']}（第 {ch['start_page']}-{ch['end_page']} 页）"
            f"{weak_hint}\n\n"
            f"【当前已有难点清单】\n{json.dumps(compact_existing, ensure_ascii=False)}\n\n"
            f"【教材原文内容】\n{compact_md}"
        )
        diff = await self._ai.complete_json(
            BREAKTHROUGH_DIFF_SYNC_SYSTEM,
            prompt,
            role="strong",
            temperature=0.2,
            thinking_budget=1024,
        )

        rm_models = {str(t).strip() for t in (diff.get("remove_model_titles") or []) if str(t).strip()}
        rm_methods = {str(t).strip() for t in (diff.get("remove_method_titles") or []) if str(t).strip()}
        rm_traps = {str(t).strip() for t in (diff.get("remove_trap_titles") or []) if str(t).strip()}
        rm_multi = {str(t).strip() for t in (diff.get("remove_multi_titles") or []) if str(t).strip()}
        rm_pids = {str(pid).strip() for pid in (diff.get("remove_practice_ids") or []) if str(pid).strip()}

        next_models = [m for m in existing_models if isinstance(m, dict) and str(m.get("title") or "").strip() not in rm_models]
        removed_models = len([m for m in existing_models if isinstance(m, dict)]) - len(next_models)
        seen_m = {str(m.get("title") or "").strip() for m in next_models}
        added_models: list[dict[str, Any]] = []
        for am in diff.get("add_models") or []:
            if isinstance(am, dict) and str(am.get("title") or "").strip() and str(am.get("title")).strip() not in seen_m:
                added_models.append({**am, "svg_content": _safe_svg(str(am.get("svg_content") or ""))})
                seen_m.add(str(am.get("title")).strip())
        if any(m.get("svg_content") for m in added_models):
            await backfill_missing_svgs(
                self._ai,
                added_models,
                subject=str(book.get("subject") or ""),
                grade=str(book.get("grade") or ""),
                text_key="pattern_md",
                options_key=None,
                answer_key="key_idea_md",
                analysis_key=None,
                visual_audit=True,
                audit_existing=True,
                fill_missing=False,
                max_visual_rounds=2,
            )
        next_models.extend(added_models)

        next_methods = [m for m in existing_methods if isinstance(m, dict) and str(m.get("title") or "").strip() not in rm_methods]
        removed_methods = len([m for m in existing_methods if isinstance(m, dict)]) - len(next_methods)
        seen_me = {str(m.get("title") or "").strip() for m in next_methods}
        added_methods = 0
        for ame in diff.get("add_methods") or []:
            if isinstance(ame, dict) and str(ame.get("title") or "").strip() and str(ame.get("title")).strip() not in seen_me:
                next_methods.append(ame)
                seen_me.add(str(ame.get("title")).strip())
                added_methods += 1

        next_traps = [t for t in existing_traps if isinstance(t, dict) and str(t.get("title") or "").strip() not in rm_traps]
        removed_traps = len([t for t in existing_traps if isinstance(t, dict)]) - len(next_traps)
        seen_t = {str(t.get("title") or "").strip() for t in next_traps}
        added_traps = 0
        for at in diff.get("add_traps") or []:
            if isinstance(at, dict) and str(at.get("title") or "").strip() and str(at.get("title")).strip() not in seen_t:
                next_traps.append(at)
                seen_t.add(str(at.get("title")).strip())
                added_traps += 1

        next_multi = [ms for ms in existing_multi if isinstance(ms, dict) and str(ms.get("title") or "").strip() not in rm_multi]
        removed_multi = len([ms for ms in existing_multi if isinstance(ms, dict)]) - len(next_multi)
        seen_ms = {str(ms.get("title") or "").strip() for ms in next_multi}
        added_multi: list[dict[str, Any]] = []
        for ams in diff.get("add_multi_solutions") or []:
            if isinstance(ams, dict) and str(ams.get("title") or "").strip() and str(ams.get("title")).strip() not in seen_ms:
                added_multi.append({**ams, "svg_content": _safe_svg(str(ams.get("svg_content") or ""))})
                seen_ms.add(str(ams.get("title")).strip())
        if any(ms.get("svg_content") for ms in added_multi):
            await backfill_missing_svgs(
                self._ai,
                added_multi,
                subject=str(book.get("subject") or ""),
                grade=str(book.get("grade") or ""),
                text_key="problem_md",
                options_key=None,
                answer_key=None,
                analysis_key=None,
                visual_audit=True,
                audit_existing=True,
                fill_missing=False,
                max_visual_rounds=2,
            )
        next_multi.extend(added_multi)

        next_practices = [p for p in existing_practices if isinstance(p, dict) and str(p.get("id") or "").strip() not in rm_pids]
        removed_practices = len([p for p in existing_practices if isinstance(p, dict)]) - len(next_practices)
        used_pids = {str(p.get("id") or "").strip() for p in next_practices}
        added_practices: list[dict[str, Any]] = []
        for idx, ap in enumerate(diff.get("add_practices") or [], start=1):
            if not isinstance(ap, dict) or not str(ap.get("stem_md") or "").strip():
                continue
            pid = str(ap.get("id") or f"bp_add_{uuid.uuid4().hex[:5]}_{idx}").strip()
            if pid in used_pids:
                pid = f"bp_add_{uuid.uuid4().hex[:5]}_{idx}"
            used_pids.add(pid)
            added_practices.append(
                {
                    "id": pid,
                    "difficulty": str(ap.get("difficulty") or "medium"),
                    "knowledge_point": str(ap.get("knowledge_point") or ch["title"]).strip(),
                    "stem_md": str(ap.get("stem_md") or "").strip(),
                    "options": ap.get("options") if isinstance(ap.get("options"), list) else [],
                    "answer_md": str(ap.get("answer_md") or "").strip(),
                    "analysis_md": str(ap.get("analysis_md") or "").strip(),
                    "svg_content": _safe_svg(str(ap.get("svg_content") or "")),
                }
            )
        if any(p.get("svg_content") for p in added_practices):
            await backfill_missing_svgs(
                self._ai,
                added_practices,
                subject=str(book.get("subject") or ""),
                grade=str(book.get("grade") or ""),
                visual_audit=True,
                audit_existing=True,
                fill_missing=False,
                max_visual_rounds=2,
            )
        next_practices.extend(added_practices)

        targeted_flag = 1 if (used_weak or bool(existing.get("targeted_weak_points"))) else 0
        with self._db.connect() as conn:
            conn.execute(
                """
                UPDATE breakthrough_guides
                SET targeted_weak_points = ?, models_json = ?, methods_json = ?, traps_json = ?,
                    multi_solutions_json = ?, practices_json = ?, source_hash = ?, updated_at = datetime('now')
                WHERE id = ?
                """,
                (
                    targeted_flag,
                    json.dumps(next_models, ensure_ascii=False),
                    json.dumps(next_methods, ensure_ascii=False),
                    json.dumps(next_traps, ensure_ascii=False),
                    json.dumps(next_multi, ensure_ascii=False),
                    json.dumps(next_practices, ensure_ascii=False),
                    new_hash,
                    existing["id"],
                ),
            )
        refreshed = self.get_guide_by_id(existing["id"])
        added_total = len(added_models) + added_methods + added_traps + len(added_multi) + len(added_practices)
        removed_total = removed_models + removed_methods + removed_traps + removed_multi + removed_practices
        refreshed["diff_summary"] = {
            "mode": "diff",
            "added_count": added_total,
            "removed_count": removed_total,
            "details": {
                "models": {"added": len(added_models), "removed": removed_models},
                "methods": {"added": added_methods, "removed": removed_methods},
                "traps": {"added": added_traps, "removed": removed_traps},
                "multi_solutions": {"added": len(added_multi), "removed": removed_multi},
                "practices": {"added": len(added_practices), "removed": removed_practices},
            },
        }
        return refreshed

    def send_practice_to_mistakes(
        self,
        guide_id: str,
        practice_id: str,
        *,
        student_answer_md: str = "",
        error_reason: str = "思路卡壳",
    ) -> dict[str, Any]:
        """将难点提高互动变式题一键收入该学生的错题本。"""
        guide = self.get_guide_by_id(guide_id)
        practice = next((p for p in guide["practices"] if p["id"] == practice_id), None)
        if practice is None:
            raise KeyError(f"变式练习题不存在: {practice_id}")
        return self._mistakes.add_mistake(
            student_id=guide["student_id"],
            textbook_id=guide["textbook_id"],
            chapter_id=guide["chapter_id"],
            source_type="breakthrough",
            source_ref_id=f"bt:{guide_id}:{practice_id}",
            knowledge_point=practice.get("knowledge_point") or guide["title"],
            stem_md=practice["stem_md"],
            options=practice.get("options") or [],
            correct_answer_md=practice.get("answer_md") or "",
            analysis_md=practice.get("analysis_md") or "",
            student_answer_md=student_answer_md,
            error_reason=error_reason,
            svg_content=practice.get("svg_content") or "",
        )

    async def repair_figures(self, guide_id: str, *, max_visual_rounds: int = 2, trigger_reason: str = "manual_repair") -> dict[str, Any]:
        """对难点提高讲义中模型、一题多解与变式练习的全部插图执行 2 轮视觉一致性检测与定向修复，并落库修复报告。"""
        guide = self.get_guide_by_id(guide_id)
        try:
            book = self._textbooks.get_textbook(guide["textbook_id"])
        except KeyError:
            book = {"subject": "", "grade": ""}
        subject = str(book.get("subject") or "")
        grade = str(book.get("grade") or "")

        run_id = (
            self._tasks.start_run(
                category="figure_repair",
                entity_type="breakthrough_guide",
                entity_id=guide_id,
                entity_title=guide["title"],
                textbook_id=guide["textbook_id"],
                student_id=guide["student_id"],
                trigger_reason=trigger_reason,
                summary="正在检测修复难点提高全部插图...",
                payload={"scope": "all"},
            )
            if self._tasks is not None
            else None
        )
        try:
            models = [dict(m) for m in guide.get("models") or [] if isinstance(m, dict)]
            multi = [dict(ms) for ms in guide.get("multi_solutions") or [] if isinstance(ms, dict)]
            practices = [dict(p) for p in guide.get("practices") or [] if isinstance(p, dict)]

            r_models = await audit_and_repair_svgs_with_report(
                self._ai,
                models,
                subject=subject,
                grade=grade,
                text_key="pattern_md",
                options_key=None,
                answer_key="key_idea_md",
                analysis_key=None,
                label_fn=lambda m, idx: f"重难点模型 {idx + 1}：{str(m.get('title') or '')[:20]}",
                visual_audit=True,
                audit_existing=True,
                fill_missing=False,
                max_visual_rounds=max_visual_rounds,
            )
            for it in r_models["items"]:
                it["section"] = "models"
            r_multi = await audit_and_repair_svgs_with_report(
                self._ai,
                multi,
                subject=subject,
                grade=grade,
                text_key="problem_md",
                options_key=None,
                answer_key=None,
                analysis_key=None,
                label_fn=lambda ms, idx: f"一题多解 {idx + 1}：{str(ms.get('title') or '')[:20]}",
                visual_audit=True,
                audit_existing=True,
                fill_missing=False,
                max_visual_rounds=max_visual_rounds,
            )
            for it in r_multi["items"]:
                it["section"] = "multi_solutions"
            r_practices = await audit_and_repair_svgs_with_report(
                self._ai,
                practices,
                subject=subject,
                grade=grade,
                label_fn=lambda p, idx: f"变式题 {idx + 1}",
                visual_audit=True,
                audit_existing=True,
                fill_missing=False,
                max_visual_rounds=max_visual_rounds,
            )
            for it in r_practices["items"]:
                it["section"] = "practices"
            merged = merge_figure_reports([r_models, r_multi, r_practices])
            with self._db.connect() as conn:
                conn.execute(
                    """
                    UPDATE breakthrough_guides
                    SET models_json = ?, multi_solutions_json = ?, practices_json = ?, updated_at = datetime('now')
                    WHERE id = ?
                    """,
                    (
                        json.dumps(models, ensure_ascii=False),
                        json.dumps(multi, ensure_ascii=False),
                        json.dumps(practices, ensure_ascii=False),
                        guide_id,
                    ),
                )
            if self._tasks is not None and run_id is not None:
                rem = int(merged.get("remaining_issue_count") or 0)
                summary = (
                    f"共检 {merged['checked_count']} 图：正常 {merged['passed_count']}，已修复/补绘 {merged['repaired_count']}"
                    + (f"，待复核 {rem}" if rem > 0 else "")
                )
                self._tasks.finish_run(run_id, status="completed", summary=summary, report=merged)
            refreshed = self.get_guide_by_id(guide_id)
            return {"guide": refreshed, "repaired_count": int(merged["repaired_count"]), "report": refreshed.get("latest_figure_report") or merged}
        except Exception as exc:
            if self._tasks is not None and run_id is not None:
                self._tasks.finish_run(run_id, status="failed", summary="难点提高插图检测修复失败", error_message=str(exc))
            raise

    async def redraw_figure(
        self,
        guide_id: str,
        *,
        section: str,
        item_index: int,
        user_hint: str = "",
        trigger_reason: str = "single_redraw",
    ) -> dict[str, Any]:
        """针对难点提高讲义中的单个模型、一题多解或变式练习题执行定向重绘（支持可选问题说明）并记录任务。"""
        guide = self.get_guide_by_id(guide_id)
        if section not in ("models", "multi_solutions", "practices"):
            raise ValueError(f"不支持的分区: {section}")
        try:
            book = self._textbooks.get_textbook(guide["textbook_id"])
        except KeyError:
            book = {"subject": "", "grade": ""}
        items = [dict(x) for x in guide.get(section) or [] if isinstance(x, dict)]
        if item_index < 0 or item_index >= len(items):
            raise KeyError(f"目标条目不存在: {section}[{item_index}]")
        target = items[item_index]
        item_label = (
            f"重难点模型 {item_index + 1}：{str(target.get('title') or '')[:20]}"
            if section == "models"
            else (
                f"一题多解 {item_index + 1}：{str(target.get('title') or '')[:20]}"
                if section == "multi_solutions"
                else f"变式题 {item_index + 1}"
            )
        )

        run_id = (
            self._tasks.start_run(
                category="figure_repair",
                entity_type="breakthrough_guide",
                entity_id=guide_id,
                entity_title=guide["title"],
                textbook_id=guide["textbook_id"],
                student_id=guide["student_id"],
                trigger_reason=trigger_reason,
                summary=f"正在定向重绘 {item_label}...",
                payload={"scope": "single", "section": section, "item_index": item_index, "user_hint": user_hint.strip()},
            )
            if self._tasks is not None
            else None
        )
        try:
            if section == "models":
                report = await redraw_single_svg(
                    self._ai,
                    target,
                    subject=str(book.get("subject") or ""),
                    grade=str(book.get("grade") or ""),
                    user_hint=user_hint,
                    text_key="pattern_md",
                    options_key=None,
                    answer_key="key_idea_md",
                    analysis_key=None,
                    label=item_label,
                )
                col = "models_json"
            elif section == "multi_solutions":
                report = await redraw_single_svg(
                    self._ai,
                    target,
                    subject=str(book.get("subject") or ""),
                    grade=str(book.get("grade") or ""),
                    user_hint=user_hint,
                    text_key="problem_md",
                    options_key=None,
                    answer_key=None,
                    analysis_key=None,
                    label=item_label,
                )
                col = "multi_solutions_json"
            else:
                report = await redraw_single_svg(
                    self._ai,
                    target,
                    subject=str(book.get("subject") or ""),
                    grade=str(book.get("grade") or ""),
                    user_hint=user_hint,
                    label=item_label,
                )
                col = "practices_json"
            for it in report.get("items") or []:
                it["section"] = section
                it["index"] = item_index

            with self._db.connect() as conn:
                conn.execute(
                    f"UPDATE breakthrough_guides SET {col} = ?, updated_at = datetime('now') WHERE id = ?",
                    (json.dumps(items, ensure_ascii=False), guide_id),
                )
            if self._tasks is not None and run_id is not None:
                self._tasks.finish_run(
                    run_id,
                    status="completed",
                    summary=f"{item_label}：{report.get('issues') or '已重绘'}",
                    report=report,
                )
            refreshed = self.get_guide_by_id(guide_id)
            return {"guide": refreshed, "report": refreshed.get("latest_figure_report") or report}
        except Exception as exc:
            if self._tasks is not None and run_id is not None:
                self._tasks.finish_run(run_id, status="failed", summary=f"{item_label} 重绘失败", error_message=str(exc))
            raise
