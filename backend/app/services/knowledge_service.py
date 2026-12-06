"""模块 1：知识点梳理服务（基于教材单元/章节按需解析结果生成结构化讲义与掌握状态）。"""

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
from app.ai.prompts import KNOWLEDGE_DIFF_SYNC_SYSTEM, KNOWLEDGE_GUIDE_SYSTEM
from app.ai.service import AIService
from app.core.database import DatabaseManager
from app.infra.svg_sanitizer import safe_sanitize_svg
from app.services.textbook_service import TextbookService, compact_chapter_md, compute_content_hash


class KnowledgeService:
    """生成、缓存与管理每个学生在指定教材单元/章节的知识点梳理讲义。"""

    def __init__(self, db: DatabaseManager, ai: AIService, textbooks: TextbookService) -> None:
        self._db = db
        self._ai = ai
        self._textbooks = textbooks
        self._tasks: Any = None

    def bind_task_center(self, tasks: Any) -> None:
        self._tasks = tasks

    def _hydrate(self, row: Any) -> dict[str, Any]:
        d = dict(row)
        for field in ("concepts", "formulas", "pitfalls", "examples"):
            raw = d.pop(f"{field}_json", "[]") or "[]"
            try:
                d[field] = json.loads(raw)
            except Exception:
                d[field] = []
        raw_map = d.pop("mastery_map_json", "{}") or "{}"
        try:
            d["mastery_map"] = json.loads(raw_map)
        except Exception:
            d["mastery_map"] = {}
        d["latest_figure_report"] = (
            self._tasks.get_latest_figure_report("knowledge_guide", str(d["id"])) if self._tasks is not None else None
        )
        return d

    def get_guide(self, student_id: str, chapter_id: str, *, auto_clone: bool = True) -> dict[str, Any] | None:
        self._db.run_migrations()
        with self._db.connect() as conn:
            row = conn.execute(
                "SELECT * FROM knowledge_guides WHERE student_id = ? AND chapter_id = ?",
                (student_id, chapter_id),
            ).fetchone()
            if row is not None:
                return self._hydrate(row)
            if not auto_clone or not student_id:
                return None

            # 多学生自动复用基线：若其他学生已生成该章节知识点梳理，自动克隆一份给当前学生（保留独立掌握度）
            stu = conn.execute("SELECT id FROM students WHERE id = ?", (student_id,)).fetchone()
            if stu is None:
                return None
            donor = conn.execute(
                "SELECT * FROM knowledge_guides WHERE chapter_id = ? ORDER BY updated_at DESC LIMIT 1",
                (chapter_id,),
            ).fetchone()
            if donor is None:
                return None

            new_id = f"kg_{uuid.uuid4().hex[:10]}"
            conn.execute(
                """
                INSERT OR IGNORE INTO knowledge_guides (
                    id, student_id, textbook_id, chapter_id, title, summary_md,
                    concepts_json, formulas_json, mindmap_mermaid, pitfalls_json, examples_json,
                    mastery_map_json, source_hash, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, '{}', ?, datetime('now'))
                """,
                (
                    new_id,
                    student_id,
                    donor["textbook_id"],
                    chapter_id,
                    donor["title"],
                    donor["summary_md"],
                    donor["concepts_json"],
                    donor["formulas_json"],
                    donor["mindmap_mermaid"],
                    donor["pitfalls_json"],
                    donor["examples_json"],
                    donor["source_hash"] if "source_hash" in donor.keys() else "",
                ),
            )
            cloned = conn.execute(
                "SELECT * FROM knowledge_guides WHERE student_id = ? AND chapter_id = ?",
                (student_id, chapter_id),
            ).fetchone()
            return self._hydrate(cloned) if cloned else None

    def get_guide_by_id(self, guide_id: str) -> dict[str, Any]:
        self._db.run_migrations()
        with self._db.connect() as conn:
            row = conn.execute("SELECT * FROM knowledge_guides WHERE id = ?", (guide_id,)).fetchone()
        if row is None:
            raise KeyError(f"知识点讲义不存在: {guide_id}")
        return self._hydrate(row)

    async def generate_guide(
        self,
        *,
        student_id: str,
        chapter_id: str,
        force: bool = False,
        full_overwrite: bool = False,
    ) -> dict[str, Any]:
        """为指定学生和章节生成知识点梳理（已存在时点击重新生成默认仅做增量增删，保留未改动内容与掌握进度）。"""
        existing = self.get_guide(student_id, chapter_id)
        if existing is not None and not force:
            return existing
        if existing is not None and force and not full_overwrite:
            return await self.sync_guide_diff(
                student_id=student_id,
                chapter_id=chapter_id,
                force_diff=True,
            )

        book, ch, content_md = await self._textbooks.get_chapter_content_md(chapter_id)
        compact_md = compact_chapter_md(content_md, max_chars=9000)
        src_hash = compute_content_hash(content_md)
        prompt = (
            f"教材：《{book['title']}》（学科：{book['subject']}，年级：{book['grade']}）\n"
            f"当前单元/章节：{ch['title']}（第 {ch['start_page']}-{ch['end_page']} 页）\n\n"
            f"【教材原文内容】\n{compact_md}"
        )
        data = await self._ai.complete_json(
            KNOWLEDGE_GUIDE_SYSTEM,
            prompt,
            role="text",
            temperature=0.2,
            thinking_budget=512,
        )

        concepts = data.get("concepts") if isinstance(data.get("concepts"), list) else []
        cleaned_concepts: list[dict[str, Any]] = []
        for idx, c in enumerate(concepts, start=1):
            if not isinstance(c, dict):
                continue
            item = dict(c)
            if not item.get("key"):
                item["key"] = f"kp_{idx}"
            item["svg_content"] = safe_sanitize_svg(str(item.get("svg_content") or ""))
            cleaned_concepts.append(item)

        # 知识点概念图与例题图自动走 2 轮视觉一致性审查闭环
        await backfill_missing_svgs(
            self._ai,
            cleaned_concepts,
            subject=str(book.get("subject") or ""),
            grade=str(book.get("grade") or ""),
            text_key="detail_md",
            options_key=None,
            answer_key="title",
            analysis_key=None,
            visual_audit=True,
            audit_existing=True,
            max_visual_rounds=2,
        )

        raw_examples = data.get("examples") if isinstance(data.get("examples"), list) else []
        cleaned_examples: list[dict[str, Any]] = []
        for idx, ex in enumerate(raw_examples, start=1):
            if not isinstance(ex, dict):
                continue
            eitem = dict(ex)
            eitem["svg_content"] = safe_sanitize_svg(str(eitem.get("svg_content") or ""))
            cleaned_examples.append(eitem)
        # 若例题中提到“如图/下图”却缺失 SVG，自动补绘插图并走 2 轮视觉一致性复核
        await backfill_missing_svgs(
            self._ai,
            cleaned_examples,
            subject=str(book.get("subject") or ""),
            grade=str(book.get("grade") or ""),
            text_key="problem_md",
            options_key=None,
            answer_key="solution_md",
            analysis_key="takeaway_md",
            visual_audit=True,
            audit_existing=True,
            max_visual_rounds=2,
        )

        guide_id = existing["id"] if existing else f"kg_{uuid.uuid4().hex[:10]}"
        mastery_map = existing["mastery_map"] if existing else {}
        title = f"{ch['title']} · 知识点梳理"

        with self._db.connect() as conn:
            conn.execute(
                """
                INSERT INTO knowledge_guides (
                    id, student_id, textbook_id, chapter_id, title, summary_md,
                    concepts_json, formulas_json, mindmap_mermaid, pitfalls_json, examples_json,
                    mastery_map_json, source_hash, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, datetime('now'))
                ON CONFLICT(student_id, chapter_id) DO UPDATE SET
                    title = excluded.title,
                    summary_md = excluded.summary_md,
                    concepts_json = excluded.concepts_json,
                    formulas_json = excluded.formulas_json,
                    mindmap_mermaid = excluded.mindmap_mermaid,
                    pitfalls_json = excluded.pitfalls_json,
                    examples_json = excluded.examples_json,
                    source_hash = excluded.source_hash,
                    updated_at = datetime('now')
                """,
                (
                    guide_id,
                    student_id,
                    book["id"],
                    chapter_id,
                    title,
                    str(data.get("summary_md") or "").strip(),
                    json.dumps(cleaned_concepts, ensure_ascii=False),
                    json.dumps(data.get("formulas") if isinstance(data.get("formulas"), list) else [], ensure_ascii=False),
                    str(data.get("mindmap_mermaid") or "").strip(),
                    json.dumps(data.get("pitfalls") if isinstance(data.get("pitfalls"), list) else [], ensure_ascii=False),
                    json.dumps(cleaned_examples, ensure_ascii=False),
                    json.dumps(mastery_map, ensure_ascii=False),
                    src_hash,
                ),
            )
        return self.get_guide_by_id(guide_id)

    async def sync_guide_diff(
        self,
        *,
        student_id: str,
        chapter_id: str,
        force_diff: bool = False,
    ) -> dict[str, Any]:
        """智能增量增删同步：默认仅在原文哈希变化时执行；force_diff=True（重新生成）时强制对照教材原文只做增删，保留未改动条目、插图与掌握度。"""
        existing = self.get_guide(student_id, chapter_id)
        if existing is None:
            return await self.generate_guide(student_id=student_id, chapter_id=chapter_id, force=False)

        book, ch, content_md = await self._textbooks.get_chapter_content_md(chapter_id)
        new_hash = compute_content_hash(content_md)
        old_hash = str(existing.get("source_hash") or "").strip()
        if not force_diff and old_hash and old_hash == new_hash:
            return existing

        existing_concepts = list(existing.get("concepts") or [])
        existing_formulas = list(existing.get("formulas") or [])
        existing_pitfalls = list(existing.get("pitfalls") or [])
        existing_examples = list(existing.get("examples") or [])
        compact_existing = {
            "concepts": [{"key": c.get("key", ""), "title": c.get("title", "")} for c in existing_concepts if isinstance(c, dict)],
            "formulas": [f.get("name", "") for f in existing_formulas if isinstance(f, dict)],
            "pitfalls": [p.get("title", "") for p in existing_pitfalls if isinstance(p, dict)],
            "examples": [e.get("title", "") for e in existing_examples if isinstance(e, dict)],
        }
        compact_md = compact_chapter_md(content_md, max_chars=9000)
        prompt = (
            f"教材：《{book['title']}》（学科：{book['subject']}，年级：{book['grade']}）\n"
            f"章节：{ch['title']}（第 {ch['start_page']}-{ch['end_page']} 页）\n\n"
            f"【当前已有知识点目录】\n{json.dumps(compact_existing, ensure_ascii=False)}\n\n"
            f"【教材原文内容】\n{compact_md}"
        )
        diff = await self._ai.complete_json(
            KNOWLEDGE_DIFF_SYNC_SYSTEM,
            prompt,
            role="text",
            temperature=0.15,
            thinking_budget=512,
        )

        rm_keys = {str(k).strip() for k in (diff.get("remove_concept_keys") or []) if str(k).strip()}
        rm_formulas = {str(n).strip() for n in (diff.get("remove_formula_names") or []) if str(n).strip()}
        rm_pitfalls = {str(t).strip() for t in (diff.get("remove_pitfall_titles") or []) if str(t).strip()}
        rm_examples = {str(t).strip() for t in (diff.get("remove_example_titles") or []) if str(t).strip()}

        next_concepts = [c for c in existing_concepts if isinstance(c, dict) and str(c.get("key") or "") not in rm_keys]
        removed_concepts = len([c for c in existing_concepts if isinstance(c, dict)]) - len(next_concepts)
        used_keys = {str(c.get("key") or "") for c in next_concepts}
        used_titles = {str(c.get("title") or "").strip() for c in next_concepts}
        added_concepts: list[dict[str, Any]] = []
        for idx, add_c in enumerate(diff.get("add_concepts") or [], start=1):
            if not isinstance(add_c, dict) or not str(add_c.get("title") or "").strip():
                continue
            title_c = str(add_c.get("title")).strip()
            if title_c in used_titles:
                continue
            ckey = str(add_c.get("key") or f"kp_add_{uuid.uuid4().hex[:4]}").strip()
            if ckey in used_keys:
                ckey = f"kp_add_{idx}_{uuid.uuid4().hex[:4]}"
            used_keys.add(ckey)
            used_titles.add(title_c)
            item_c = {
                **add_c,
                "key": ckey,
                "title": title_c,
                "svg_content": safe_sanitize_svg(str(add_c.get("svg_content") or "")),
            }
            added_concepts.append(item_c)
        if any(c.get("svg_content") for c in added_concepts):
            await backfill_missing_svgs(
                self._ai,
                added_concepts,
                subject=str(book.get("subject") or ""),
                grade=str(book.get("grade") or ""),
                text_key="detail_md",
                options_key=None,
                answer_key="title",
                analysis_key=None,
                visual_audit=True,
                audit_existing=True,
                fill_missing=False,
                max_visual_rounds=2,
            )
        next_concepts.extend(added_concepts)

        next_formulas = [f for f in existing_formulas if isinstance(f, dict) and str(f.get("name") or "").strip() not in rm_formulas]
        removed_formulas = len([f for f in existing_formulas if isinstance(f, dict)]) - len(next_formulas)
        seen_f = {str(f.get("name") or "").strip() for f in next_formulas}
        added_formulas = 0
        for af in diff.get("add_formulas") or []:
            if isinstance(af, dict) and str(af.get("name") or "").strip() and str(af.get("name")).strip() not in seen_f:
                next_formulas.append(af)
                seen_f.add(str(af.get("name")).strip())
                added_formulas += 1

        next_pitfalls = [p for p in existing_pitfalls if isinstance(p, dict) and str(p.get("title") or "").strip() not in rm_pitfalls]
        removed_pitfalls = len([p for p in existing_pitfalls if isinstance(p, dict)]) - len(next_pitfalls)
        seen_p = {str(p.get("title") or "").strip() for p in next_pitfalls}
        added_pitfalls = 0
        for ap in diff.get("add_pitfalls") or []:
            if isinstance(ap, dict) and str(ap.get("title") or "").strip() and str(ap.get("title")).strip() not in seen_p:
                next_pitfalls.append(ap)
                seen_p.add(str(ap.get("title")).strip())
                added_pitfalls += 1

        next_examples = [e for e in existing_examples if isinstance(e, dict) and str(e.get("title") or "").strip() not in rm_examples]
        removed_examples = len([e for e in existing_examples if isinstance(e, dict)]) - len(next_examples)
        seen_e = {str(e.get("title") or "").strip() for e in next_examples}
        added_examples: list[dict[str, Any]] = []
        for ae in diff.get("add_examples") or []:
            if isinstance(ae, dict) and str(ae.get("title") or "").strip() and str(ae.get("title")).strip() not in seen_e:
                added_examples.append({
                    **ae,
                    "svg_content": safe_sanitize_svg(str(ae.get("svg_content") or "")),
                })
                seen_e.add(str(ae.get("title")).strip())
        if any(e.get("svg_content") for e in added_examples):
            await backfill_missing_svgs(
                self._ai,
                added_examples,
                subject=str(book.get("subject") or ""),
                grade=str(book.get("grade") or ""),
                text_key="problem_md",
                options_key=None,
                answer_key="solution_md",
                analysis_key="takeaway_md",
                visual_audit=True,
                audit_existing=True,
                fill_missing=False,
                max_visual_rounds=2,
            )
        next_examples.extend(added_examples)

        # 删除已删知识点对应的掌握状态，保留未变知识点的学习记录
        next_mastery = {k: v for k, v in (existing.get("mastery_map") or {}).items() if k not in rm_keys}
        next_summary = str(diff.get("summary_md") or "").strip() or existing.get("summary_md") or ""

        with self._db.connect() as conn:
            conn.execute(
                """
                UPDATE knowledge_guides
                SET summary_md = ?, concepts_json = ?, formulas_json = ?, pitfalls_json = ?,
                    examples_json = ?, mastery_map_json = ?, source_hash = ?, updated_at = datetime('now')
                WHERE id = ?
                """,
                (
                    next_summary,
                    json.dumps(next_concepts, ensure_ascii=False),
                    json.dumps(next_formulas, ensure_ascii=False),
                    json.dumps(next_pitfalls, ensure_ascii=False),
                    json.dumps(next_examples, ensure_ascii=False),
                    json.dumps(next_mastery, ensure_ascii=False),
                    new_hash,
                    existing["id"],
                ),
            )
        refreshed = self.get_guide_by_id(existing["id"])
        added_total = len(added_concepts) + added_formulas + added_pitfalls + len(added_examples)
        removed_total = removed_concepts + removed_formulas + removed_pitfalls + removed_examples
        refreshed["diff_summary"] = {
            "mode": "diff",
            "added_count": added_total,
            "removed_count": removed_total,
            "details": {
                "concepts": {"added": len(added_concepts), "removed": removed_concepts},
                "formulas": {"added": added_formulas, "removed": removed_formulas},
                "pitfalls": {"added": added_pitfalls, "removed": removed_pitfalls},
                "examples": {"added": len(added_examples), "removed": removed_examples},
            },
        }
        return refreshed

    def update_concept_mastery(self, guide_id: str, concept_key: str, status: str) -> dict[str, Any]:
        """更新单个知识点的自评掌握状态（unfamiliar / familiar / mastered）。"""
        guide = self.get_guide_by_id(guide_id)
        clean_status = status if status in ("unfamiliar", "familiar", "mastered") else "familiar"
        mastery_map = dict(guide.get("mastery_map") or {})
        mastery_map[concept_key] = clean_status
        with self._db.connect() as conn:
            conn.execute(
                "UPDATE knowledge_guides SET mastery_map_json = ?, updated_at = datetime('now') WHERE id = ?",
                (json.dumps(mastery_map, ensure_ascii=False), guide_id),
            )
        return self.get_guide_by_id(guide_id)

    async def repair_figures(self, guide_id: str, *, max_visual_rounds: int = 2, trigger_reason: str = "manual_repair") -> dict[str, Any]:
        """对知识点讲义中核心概念与典型例题的全部插图执行 2 轮视觉一致性检测与定向修复，并落库修复报告。"""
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
                entity_type="knowledge_guide",
                entity_id=guide_id,
                entity_title=guide["title"],
                textbook_id=guide["textbook_id"],
                student_id=guide["student_id"],
                trigger_reason=trigger_reason,
                summary="正在检测修复知识点梳理全部插图...",
                payload={"scope": "all"},
            )
            if self._tasks is not None
            else None
        )

        try:
            concepts = [dict(c) for c in guide.get("concepts") or [] if isinstance(c, dict)]
            examples = [dict(e) for e in guide.get("examples") or [] if isinstance(e, dict)]

            r_concepts = await audit_and_repair_svgs_with_report(
                self._ai,
                concepts,
                subject=subject,
                grade=grade,
                text_key="detail_md",
                options_key=None,
                answer_key="title",
                analysis_key=None,
                label_fn=lambda c, idx: f"核心知识 {idx + 1}：{str(c.get('title') or '')[:22]}",
                visual_audit=True,
                audit_existing=True,
                fill_missing=False,
                max_visual_rounds=max_visual_rounds,
            )
            for it in r_concepts["items"]:
                it["section"] = "concepts"
            r_examples = await audit_and_repair_svgs_with_report(
                self._ai,
                examples,
                subject=subject,
                grade=grade,
                text_key="problem_md",
                options_key=None,
                answer_key="solution_md",
                analysis_key="takeaway_md",
                label_fn=lambda e, idx: f"典型例题 {idx + 1}：{str(e.get('title') or '')[:22]}",
                visual_audit=True,
                audit_existing=True,
                fill_missing=False,
                max_visual_rounds=max_visual_rounds,
            )
            for it in r_examples["items"]:
                it["section"] = "examples"
            merged = merge_figure_reports([r_concepts, r_examples])
            with self._db.connect() as conn:
                conn.execute(
                    """
                    UPDATE knowledge_guides
                    SET concepts_json = ?, examples_json = ?, updated_at = datetime('now')
                    WHERE id = ?
                    """,
                    (
                        json.dumps(concepts, ensure_ascii=False),
                        json.dumps(examples, ensure_ascii=False),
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
                self._tasks.finish_run(run_id, status="failed", summary="知识点插图检测修复失败", error_message=str(exc))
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
        """针对知识点梳理中的单个核心概念或例题执行定向重绘（支持可选问题说明）并记录任务。"""
        guide = self.get_guide_by_id(guide_id)
        if section not in ("concepts", "examples"):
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
            f"核心知识 {item_index + 1}：{str(target.get('title') or '')[:22]}"
            if section == "concepts"
            else f"典型例题 {item_index + 1}：{str(target.get('title') or '')[:22]}"
        )

        run_id = (
            self._tasks.start_run(
                category="figure_repair",
                entity_type="knowledge_guide",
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
            if section == "concepts":
                report = await redraw_single_svg(
                    self._ai,
                    target,
                    subject=str(book.get("subject") or ""),
                    grade=str(book.get("grade") or ""),
                    user_hint=user_hint,
                    text_key="detail_md",
                    options_key=None,
                    answer_key="title",
                    analysis_key=None,
                    label=item_label,
                )
                col = "concepts_json"
            else:
                report = await redraw_single_svg(
                    self._ai,
                    target,
                    subject=str(book.get("subject") or ""),
                    grade=str(book.get("grade") or ""),
                    user_hint=user_hint,
                    text_key="problem_md",
                    options_key=None,
                    answer_key="solution_md",
                    analysis_key="takeaway_md",
                    label=item_label,
                )
                col = "examples_json"
            for it in report.get("items") or []:
                it["section"] = section
                it["index"] = item_index

            with self._db.connect() as conn:
                conn.execute(
                    f"UPDATE knowledge_guides SET {col} = ?, updated_at = datetime('now') WHERE id = ?",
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
