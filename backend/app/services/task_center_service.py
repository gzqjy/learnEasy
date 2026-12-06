"""双维度统一后台任务中心服务：
1) 📚 书本任务（按每本书分组）：知识点/难点生成（最新可操作 + 只读历史） + 本书知识点/难点插图修复与章节报告；
2) 📝 试卷任务（按每份试卷分组）：智能组卷（最新可操作 + 只读历史） + 本卷插图检测修复与报告卡片。
"""

from __future__ import annotations

import json
import re
import uuid
from typing import Any

from app.core.database import DatabaseManager
from app.infra.svg_sanitizer import audit_svg_quality, safe_sanitize_svg
from app.services.textbook_pipeline import TextbookPipelineService
from app.services.textbook_service import normalize_grade

_INLINE_SVG_RE = re.compile(r"<svg\b[\s\S]*?</svg>", re.IGNORECASE)


def _extract_inline_svg_from_items(items: list[dict[str, Any]], text_keys: tuple[str, ...]) -> bool:
    """将误嵌入 Markdown 正文中的原始 <svg>...</svg> 迁移至 svg_content 并清理正文，返回是否有改动。"""
    changed = False
    for it in items:
        if not isinstance(it, dict):
            continue
        for tk in text_keys:
            raw_txt = str(it.get(tk) or "")
            if "<svg" not in raw_txt.lower():
                continue
            m = _INLINE_SVG_RE.search(raw_txt)
            if not m:
                continue
            extracted = safe_sanitize_svg(m.group(0))
            cleaned_txt = _INLINE_SVG_RE.sub("", raw_txt).strip()
            cleaned_txt = re.sub(r"\n{3,}", "\n\n", cleaned_txt)
            it[tk] = cleaned_txt
            if not str(it.get("svg_content") or "").strip() and extracted:
                it["svg_content"] = extracted
            changed = True
    return changed


def _scan_section_figures(
    items: list[dict[str, Any]],
    *,
    section: str,
    text_key: str,
    options_key: str | None,
    label_prefix: str,
) -> tuple[int, int, int, list[dict[str, Any]]]:
    """零 Token 扫描单个分区内实际存在的 SVG 插图（严格只统计有图条目，确保图数 100% 一致）。"""
    del options_key
    svg_cnt = 0
    passed_cnt = 0
    issue_cnt = 0
    out_items: list[dict[str, Any]] = []
    for idx, it in enumerate(items):
        if not isinstance(it, dict):
            continue
        svg = str(it.get("svg_content") or "").strip()
        if not svg:
            continue
        stem = str(it.get(text_key) or "")
        title = str(it.get("title") or "").strip()
        label = f"{label_prefix} {idx + 1}" + (f"：{title[:20]}" if title else "")
        fid = str(it.get("id") or it.get("key") or f"{section}_{idx + 1}")
        svg_cnt += 1
        rule_issues = audit_svg_quality(svg, stem)
        if rule_issues:
            issue_cnt += 1
            out_items.append(
                {
                    "id": fid,
                    "section": section,
                    "index": idx,
                    "label": label,
                    "status": "needs_attention",
                    "issues": "；".join(rule_issues),
                    "changed": False,
                }
            )
        else:
            passed_cnt += 1
            out_items.append(
                {
                    "id": fid,
                    "section": section,
                    "index": idx,
                    "label": label,
                    "status": "passed",
                    "issues": "图文正常（基线扫描）",
                    "changed": False,
                }
            )
    return svg_cnt, passed_cnt, issue_cnt, out_items


class TaskCenterService:
    """持久化追踪组卷与插图检测修复任务，并按「书本」「试卷」两维度聚合展示（最新可操作，历史严格只读）。"""

    def __init__(self, db: DatabaseManager, pipeline: TextbookPipelineService) -> None:
        self._db = db
        self._pipeline = pipeline
        self._auto_heal: Any | None = None

    def bind_auto_heal(self, auto_heal: Any) -> None:
        self._auto_heal = auto_heal

    @staticmethod
    def _hydrate_run(row: Any) -> dict[str, Any]:
        d = dict(row)
        for field in ("payload", "report"):
            raw = d.pop(f"{field}_json", "{}") or "{}"
            try:
                parsed = json.loads(raw)
                d[field] = parsed if isinstance(parsed, dict) else {}
            except Exception:
                d[field] = {}
        return d

    def start_run(
        self,
        *,
        category: str,
        entity_type: str,
        entity_id: str,
        entity_title: str = "",
        textbook_id: str = "",
        student_id: str = "",
        trigger_reason: str = "manual",
        summary: str = "",
        payload: dict[str, Any] | None = None,
    ) -> str:
        self._db.run_migrations()
        run_id = f"tr_{uuid.uuid4().hex[:10]}"
        with self._db.connect() as conn:
            conn.execute(
                """
                INSERT INTO task_runs (
                    id, category, entity_type, entity_id, entity_title, textbook_id, student_id,
                    trigger_reason, status, summary, error_message, payload_json, report_json,
                    created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'running', ?, '', ?, '{}', datetime('now'), datetime('now'))
                """,
                (
                    run_id,
                    category,
                    entity_type,
                    entity_id,
                    entity_title,
                    textbook_id,
                    student_id,
                    trigger_reason,
                    summary or "执行中...",
                    json.dumps(payload or {}, ensure_ascii=False),
                ),
            )
        return run_id

    def finish_run(
        self,
        run_id: str,
        *,
        status: str = "completed",
        entity_id: str | None = None,
        entity_title: str | None = None,
        summary: str = "",
        error_message: str = "",
        report: dict[str, Any] | None = None,
    ) -> None:
        self._db.run_migrations()
        with self._db.connect() as conn:
            sets = [
                "status = ?",
                "summary = ?",
                "error_message = ?",
                "updated_at = datetime('now')",
                "finished_at = datetime('now')",
            ]
            params: list[Any] = [status, summary, error_message]
            if entity_id is not None:
                sets.append("entity_id = ?")
                params.append(entity_id)
            if entity_title is not None:
                sets.append("entity_title = ?")
                params.append(entity_title)
            if report is not None:
                sets.append("report_json = ?")
                params.append(json.dumps(report, ensure_ascii=False))
            params.append(run_id)
            conn.execute(f"UPDATE task_runs SET {', '.join(sets)} WHERE id = ?", params)

    def record_completed_run(
        self,
        *,
        category: str,
        entity_type: str,
        entity_id: str,
        entity_title: str = "",
        textbook_id: str = "",
        student_id: str = "",
        trigger_reason: str = "manual",
        summary: str = "",
        payload: dict[str, Any] | None = None,
        report: dict[str, Any] | None = None,
        created_at: str | None = None,
    ) -> str:
        self._db.run_migrations()
        run_id = f"tr_{uuid.uuid4().hex[:10]}"
        ts_sql = "?" if created_at else "datetime('now')"
        with self._db.connect() as conn:
            params: list[Any] = [
                run_id,
                category,
                entity_type,
                entity_id,
                entity_title,
                textbook_id,
                student_id,
                trigger_reason,
                summary,
                json.dumps(payload or {}, ensure_ascii=False),
                json.dumps(report or {}, ensure_ascii=False),
            ]
            if created_at:
                params.extend([created_at, created_at, created_at])
            conn.execute(
                f"""
                INSERT INTO task_runs (
                    id, category, entity_type, entity_id, entity_title, textbook_id, student_id,
                    trigger_reason, status, summary, error_message, payload_json, report_json,
                    created_at, updated_at, finished_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'completed', ?, '', ?, ?, {ts_sql}, {ts_sql}, {ts_sql})
                """,
                params,
            )
        return run_id

    def get_run(self, run_id: str) -> dict[str, Any]:
        self._db.run_migrations()
        with self._db.connect() as conn:
            row = conn.execute("SELECT * FROM task_runs WHERE id = ?", (run_id,)).fetchone()
        if row is None:
            raise KeyError(f"任务记录不存在: {run_id}")
        return self._hydrate_run(row)

    def get_latest_figure_report(self, entity_type: str, entity_id: str) -> dict[str, Any] | None:
        self._db.run_migrations()
        with self._db.connect() as conn:
            row = conn.execute(
                """
                SELECT * FROM task_runs
                WHERE category = 'figure_repair' AND entity_type = ? AND entity_id = ?
                  AND status IN ('completed', 'failed', 'interrupted')
                ORDER BY created_at DESC, rowid DESC
                LIMIT 1
                """,
                (entity_type, entity_id),
            ).fetchone()
        if row is None:
            return None
        run = self._hydrate_run(row)
        rep = run.get("report") if isinstance(run.get("report"), dict) else {}
        if not rep:
            return None
        return {
            **rep,
            "run_id": run["id"],
            "status": run["status"],
            "trigger_reason": run["trigger_reason"],
            "summary": run["summary"],
            "created_at": run["created_at"],
            "finished_at": run["finished_at"],
        }

    def mark_stale_runs_interrupted(self) -> int:
        self._db.run_migrations()
        with self._db.connect() as conn:
            cur = conn.execute(
                """
                UPDATE task_runs
                SET status = 'interrupted',
                    summary = '服务重启中断，可点击重新执行',
                    error_message = '任务执行期间后端重启中断',
                    updated_at = datetime('now'),
                    finished_at = COALESCE(finished_at, datetime('now'))
                WHERE status IN ('queued', 'running')
                """
            )
            return int(cur.rowcount or 0)

    def ensure_baseline_tasks_for_existing_exams(self) -> dict[str, int]:
        """幂等为库中已有的历史试卷回填初始组卷基线与当前插图核验基线报告（零 AI Token）。"""
        self._db.run_migrations()
        exam_added = 0
        fig_added = 0
        with self._db.connect() as conn:
            exams = conn.execute(
                """
                SELECT e.*, t.subject, t.grade
                FROM exams e
                LEFT JOIN textbooks t ON t.id = e.textbook_id
                ORDER BY e.created_at DESC, e.rowid DESC
                """
            ).fetchall()
            if not exams:
                return {"exam_backfilled": 0, "figure_backfilled": 0}

            existing_exam_ids = {
                r["entity_id"]
                for r in conn.execute(
                    "SELECT DISTINCT entity_id FROM task_runs WHERE category = 'exam_generate' AND entity_type = 'exam'"
                ).fetchall()
            }
            existing_fig_ids = {
                r["entity_id"]
                for r in conn.execute(
                    "SELECT DISTINCT entity_id FROM task_runs WHERE category = 'figure_repair' AND entity_type = 'exam'"
                ).fetchall()
            }

            for ex in exams:
                eid = ex["id"]
                qs = conn.execute(
                    "SELECT * FROM exam_questions WHERE exam_id = ? ORDER BY sort_order ASC, question_no ASC",
                    (eid,),
                ).fetchall()
                q_count = len(qs)
                fig_items: list[dict[str, Any]] = []
                passed_cnt = 0
                issue_cnt = 0
                svg_cnt = 0

                for q in qs:
                    svg = str(q["svg_content"] or "").strip()
                    if not svg:
                        continue
                    stem = str(q["stem_md"] or "")
                    svg_cnt += 1
                    rule_issues = audit_svg_quality(svg, stem)
                    if rule_issues:
                        issue_cnt += 1
                        fig_items.append(
                            {
                                "id": q["id"],
                                "index": int(q["question_no"] or 1) - 1,
                                "label": f"第 {q['question_no']} 题",
                                "status": "needs_attention",
                                "issues": "；".join(rule_issues),
                                "changed": False,
                            }
                        )
                    else:
                        passed_cnt += 1
                        fig_items.append(
                            {
                                "id": q["id"],
                                "index": int(q["question_no"] or 1) - 1,
                                "label": f"第 {q['question_no']} 题",
                                "status": "passed",
                                "issues": "图文一致，已通过核验",
                                "changed": False,
                            }
                        )

                if eid not in existing_exam_ids:
                    try:
                        ch_ids = json.loads(ex["chapter_ids_json"] or "[]")
                    except Exception:
                        ch_ids = []
                    payload = {
                        "student_id": ex["student_id"],
                        "textbook_id": ex["textbook_id"],
                        "exam_type": ex["exam_type"],
                        "chapter_ids": ch_ids,
                        "title": ex["title"],
                        "difficulty": ex["difficulty"],
                        "question_count": q_count,
                        "weak_point_weighted": bool(ex["weak_point_weighted"]),
                        "qr_mode": ex["qr_mode"],
                    }
                    summary = f"已生成 {q_count} 道题（满分 {int(round(float(ex['total_score'] or 100)))} 分，含 {svg_cnt} 张配图）"
                    ts = ex["created_at"]
                    conn.execute(
                        """
                        INSERT INTO task_runs (
                            id, category, entity_type, entity_id, entity_title, textbook_id, student_id,
                            trigger_reason, status, summary, error_message, payload_json, report_json,
                            created_at, updated_at, finished_at
                        ) VALUES (?, 'exam_generate', 'exam', ?, ?, ?, ?, 'baseline_backfill', 'completed', ?, '', ?, '{}', ?, ?, ?)
                        """,
                        (
                            f"tr_{uuid.uuid4().hex[:10]}",
                            eid,
                            ex["title"],
                            ex["textbook_id"],
                            ex["student_id"],
                            summary,
                            json.dumps(payload, ensure_ascii=False),
                            ts,
                            ts,
                            ts,
                        ),
                    )
                    exam_added += 1

                if eid not in existing_fig_ids and fig_items:
                    rep = {
                        "checked_count": len(fig_items),
                        "repaired_count": 0,
                        "filled_count": 0,
                        "fixed_count": 0,
                        "passed_count": passed_cnt,
                        "remaining_issue_count": issue_cnt,
                        "items": fig_items,
                    }
                    fig_summary = (
                        f"插图核验完成：共 {len(fig_items)} 图，全部正常（✓ {passed_cnt}）"
                        if issue_cnt == 0
                        else f"检测到 {issue_cnt} 张插图待修复（共 {len(fig_items)} 图，正常 {passed_cnt}）"
                    )
                    ts = ex["created_at"]
                    conn.execute(
                        """
                        INSERT INTO task_runs (
                            id, category, entity_type, entity_id, entity_title, textbook_id, student_id,
                            trigger_reason, status, summary, error_message, payload_json, report_json,
                            created_at, updated_at, finished_at
                        ) VALUES (?, 'figure_repair', 'exam', ?, ?, ?, ?, 'baseline_audit', 'completed', ?, '', ?, ?, ?, ?, ?)
                        """,
                        (
                            f"tr_{uuid.uuid4().hex[:10]}",
                            eid,
                            ex["title"],
                            ex["textbook_id"],
                            ex["student_id"],
                            fig_summary,
                            json.dumps({"scope": "all"}, ensure_ascii=False),
                            json.dumps(rep, ensure_ascii=False),
                            ts,
                            ts,
                            ts,
                        ),
                    )
                    fig_added += 1

        return {"exam_backfilled": exam_added, "figure_backfilled": fig_added}

    def ensure_baseline_tasks_for_existing_guides(self) -> dict[str, int]:
        """幂等零 Token 扫描已有书本的知识点梳理与难点提高讲义，为含图章节自动回填插图基线报告。"""
        self._db.run_migrations()
        kg_added = 0
        bg_added = 0
        with self._db.connect() as conn:
            existing_kg = {
                r["entity_id"]
                for r in conn.execute(
                    "SELECT DISTINCT entity_id FROM task_runs WHERE category = 'figure_repair' AND entity_type = 'knowledge_guide'"
                ).fetchall()
            }
            existing_bg = {
                r["entity_id"]
                for r in conn.execute(
                    "SELECT DISTINCT entity_id FROM task_runs WHERE category = 'figure_repair' AND entity_type = 'breakthrough_guide'"
                ).fetchall()
            }

            for row in conn.execute(
                "SELECT id, student_id, textbook_id, title, concepts_json, examples_json, updated_at FROM knowledge_guides"
            ).fetchall():
                gid = row["id"]
                if gid in existing_kg:
                    continue
                try:
                    concepts = json.loads(row["concepts_json"] or "[]")
                except Exception:
                    concepts = []
                try:
                    examples = json.loads(row["examples_json"] or "[]")
                except Exception:
                    examples = []
                _, p1, i1, it1 = _scan_section_figures(
                    concepts if isinstance(concepts, list) else [],
                    section="concepts",
                    text_key="detail_md",
                    options_key=None,
                    label_prefix="核心知识",
                )
                _, p2, i2, it2 = _scan_section_figures(
                    examples if isinstance(examples, list) else [],
                    section="examples",
                    text_key="problem_md",
                    options_key=None,
                    label_prefix="典型例题",
                )
                all_items = it1 + it2
                if not all_items:
                    continue
                passed_cnt = p1 + p2
                issue_cnt = i1 + i2
                rep = {
                    "checked_count": len(all_items),
                    "repaired_count": 0,
                    "filled_count": 0,
                    "fixed_count": 0,
                    "passed_count": passed_cnt,
                    "remaining_issue_count": issue_cnt,
                    "items": all_items,
                }
                summary = (
                    f"知识点插图基线：共 {len(all_items)} 图，全部正常（✓ {passed_cnt}）"
                    if issue_cnt == 0
                    else f"知识点插图基线：检测到 {issue_cnt} 处待补绘/修复（共 {len(all_items)} 图）"
                )
                ts = row["updated_at"]
                conn.execute(
                    """
                    INSERT INTO task_runs (
                        id, category, entity_type, entity_id, entity_title, textbook_id, student_id,
                        trigger_reason, status, summary, error_message, payload_json, report_json,
                        created_at, updated_at, finished_at
                    ) VALUES (?, 'figure_repair', 'knowledge_guide', ?, ?, ?, ?, 'baseline_audit', 'completed', ?, '', ?, ?, ?, ?, ?)
                    """,
                    (
                        f"tr_{uuid.uuid4().hex[:10]}",
                        gid,
                        row["title"],
                        row["textbook_id"],
                        row["student_id"],
                        summary,
                        json.dumps({"scope": "all"}, ensure_ascii=False),
                        json.dumps(rep, ensure_ascii=False),
                        ts,
                        ts,
                        ts,
                    ),
                )
                kg_added += 1

            for row in conn.execute(
                "SELECT id, student_id, textbook_id, title, models_json, multi_solutions_json, practices_json, updated_at FROM breakthrough_guides"
            ).fetchall():
                gid = row["id"]
                if gid in existing_bg:
                    continue
                try:
                    models = json.loads(row["models_json"] or "[]")
                except Exception:
                    models = []
                try:
                    multi = json.loads(row["multi_solutions_json"] or "[]")
                except Exception:
                    multi = []
                try:
                    practices = json.loads(row["practices_json"] or "[]")
                except Exception:
                    practices = []
                _, p1, i1, it1 = _scan_section_figures(
                    models if isinstance(models, list) else [],
                    section="models",
                    text_key="pattern_md",
                    options_key=None,
                    label_prefix="重难点模型",
                )
                _, p2, i2, it2 = _scan_section_figures(
                    multi if isinstance(multi, list) else [],
                    section="multi_solutions",
                    text_key="problem_md",
                    options_key=None,
                    label_prefix="一题多解",
                )
                _, p3, i3, it3 = _scan_section_figures(
                    practices if isinstance(practices, list) else [],
                    section="practices",
                    text_key="stem_md",
                    options_key="options",
                    label_prefix="变式题",
                )
                all_items = it1 + it2 + it3
                if not all_items:
                    continue
                passed_cnt = p1 + p2 + p3
                issue_cnt = i1 + i2 + i3
                rep = {
                    "checked_count": len(all_items),
                    "repaired_count": 0,
                    "filled_count": 0,
                    "fixed_count": 0,
                    "passed_count": passed_cnt,
                    "remaining_issue_count": issue_cnt,
                    "items": all_items,
                }
                summary = (
                    f"难点插图基线：共 {len(all_items)} 图，全部正常（✓ {passed_cnt}）"
                    if issue_cnt == 0
                    else f"难点插图基线：检测到 {issue_cnt} 处待补绘/修复（共 {len(all_items)} 图）"
                )
                ts = row["updated_at"]
                conn.execute(
                    """
                    INSERT INTO task_runs (
                        id, category, entity_type, entity_id, entity_title, textbook_id, student_id,
                        trigger_reason, status, summary, error_message, payload_json, report_json,
                        created_at, updated_at, finished_at
                    ) VALUES (?, 'figure_repair', 'breakthrough_guide', ?, ?, ?, ?, 'baseline_audit', 'completed', ?, '', ?, ?, ?, ?, ?)
                    """,
                    (
                        f"tr_{uuid.uuid4().hex[:10]}",
                        gid,
                        row["title"],
                        row["textbook_id"],
                        row["student_id"],
                        summary,
                        json.dumps({"scope": "all"}, ensure_ascii=False),
                        json.dumps(rep, ensure_ascii=False),
                        ts,
                        ts,
                        ts,
                    ),
                )
                bg_added += 1

        return {"knowledge_backfilled": kg_added, "breakthrough_backfilled": bg_added}

    def normalize_inline_svgs_and_resync_baselines(self) -> dict[str, int]:
        """幂等清理历史讲义正文中误嵌的原始 <svg> 代码，并将所有旧版含「尚未配图」杂项的基线报告重算为严格按实际 SVG 统计。"""
        self._db.run_migrations()
        cleaned_guides = 0
        updated_baselines = 0
        deleted_baselines = 0

        with self._db.connect() as conn:
            # 1. 清理误嵌在 Markdown 正文中的 <svg>...</svg>
            for row in conn.execute(
                "SELECT id, concepts_json, examples_json FROM knowledge_guides WHERE concepts_json LIKE '%<svg%' OR examples_json LIKE '%<svg%'"
            ).fetchall():
                try:
                    concepts = json.loads(row["concepts_json"] or "[]")
                except Exception:
                    concepts = []
                try:
                    examples = json.loads(row["examples_json"] or "[]")
                except Exception:
                    examples = []
                c1 = _extract_inline_svg_from_items(concepts if isinstance(concepts, list) else [], ("detail_md",))
                c2 = _extract_inline_svg_from_items(examples if isinstance(examples, list) else [], ("problem_md", "solution_md"))
                if c1 or c2:
                    conn.execute(
                        "UPDATE knowledge_guides SET concepts_json = ?, examples_json = ? WHERE id = ?",
                        (json.dumps(concepts, ensure_ascii=False), json.dumps(examples, ensure_ascii=False), row["id"]),
                    )
                    cleaned_guides += 1

            for row in conn.execute(
                "SELECT id, models_json, multi_solutions_json, practices_json FROM breakthrough_guides WHERE models_json LIKE '%<svg%' OR multi_solutions_json LIKE '%<svg%' OR practices_json LIKE '%<svg%'"
            ).fetchall():
                try:
                    models = json.loads(row["models_json"] or "[]")
                except Exception:
                    models = []
                try:
                    multi = json.loads(row["multi_solutions_json"] or "[]")
                except Exception:
                    multi = []
                try:
                    practices = json.loads(row["practices_json"] or "[]")
                except Exception:
                    practices = []
                c1 = _extract_inline_svg_from_items(models if isinstance(models, list) else [], ("pattern_md", "key_idea_md"))
                c2 = _extract_inline_svg_from_items(multi if isinstance(multi, list) else [], ("problem_md",))
                c3 = _extract_inline_svg_from_items(practices if isinstance(practices, list) else [], ("stem_md", "analysis_md"))
                if c1 or c2 or c3:
                    conn.execute(
                        "UPDATE breakthrough_guides SET models_json = ?, multi_solutions_json = ?, practices_json = ? WHERE id = ?",
                        (
                            json.dumps(models, ensure_ascii=False),
                            json.dumps(multi, ensure_ascii=False),
                            json.dumps(practices, ensure_ascii=False),
                            row["id"],
                        ),
                    )
                    cleaned_guides += 1

            # 2. 重算带有「尚未配图」杂项或图数不一致的 baseline_audit 记录
            kg_rows = {
                r["id"]: r
                for r in conn.execute("SELECT id, concepts_json, examples_json FROM knowledge_guides").fetchall()
            }
            bg_rows = {
                r["id"]: r
                for r in conn.execute("SELECT id, models_json, multi_solutions_json, practices_json FROM breakthrough_guides").fetchall()
            }
            baseline_runs = conn.execute(
                """
                SELECT id, entity_type, entity_id, report_json
                FROM task_runs
                WHERE category = 'figure_repair' AND trigger_reason = 'baseline_audit'
                """
            ).fetchall()

            for run in baseline_runs:
                etype = run["entity_type"]
                eid = run["entity_id"]
                raw_rep = str(run["report_json"] or "{}")
                try:
                    old_rep = json.loads(raw_rep)
                except Exception:
                    old_rep = {}
                old_checked = int(old_rep.get("checked_count") or 0)
                has_legacy_missing = "尚未配图" in raw_rep

                if etype == "knowledge_guide":
                    g = kg_rows.get(eid)
                    if g is None:
                        continue
                    concepts = json.loads(g["concepts_json"] or "[]")
                    examples = json.loads(g["examples_json"] or "[]")
                    s1, p1, i1, it1 = _scan_section_figures(concepts, section="concepts", text_key="detail_md", options_key=None, label_prefix="核心知识")
                    s2, p2, i2, it2 = _scan_section_figures(examples, section="examples", text_key="problem_md", options_key=None, label_prefix="典型例题")
                    all_items = it1 + it2
                    passed_cnt = p1 + p2
                    issue_cnt = i1 + i2
                    prefix = "知识点插图基线"
                elif etype == "breakthrough_guide":
                    g = bg_rows.get(eid)
                    if g is None:
                        continue
                    models = json.loads(g["models_json"] or "[]")
                    multi = json.loads(g["multi_solutions_json"] or "[]")
                    practices = json.loads(g["practices_json"] or "[]")
                    _, p1, i1, it1 = _scan_section_figures(models, section="models", text_key="pattern_md", options_key=None, label_prefix="重难点模型")
                    _, p2, i2, it2 = _scan_section_figures(multi, section="multi_solutions", text_key="problem_md", options_key=None, label_prefix="一题多解")
                    _, p3, i3, it3 = _scan_section_figures(practices, section="practices", text_key="stem_md", options_key="options", label_prefix="变式题")
                    all_items = it1 + it2 + it3
                    passed_cnt = p1 + p2 + p3
                    issue_cnt = i1 + i2 + i3
                    prefix = "难点插图基线"
                elif etype == "exam":
                    qs = conn.execute(
                        "SELECT id, question_no, stem_md, svg_content FROM exam_questions WHERE exam_id = ? ORDER BY sort_order ASC, question_no ASC",
                        (eid,),
                    ).fetchall()
                    all_items = []
                    passed_cnt = 0
                    issue_cnt = 0
                    for q in qs:
                        svg = str(q["svg_content"] or "").strip()
                        if not svg:
                            continue
                        rule_issues = audit_svg_quality(svg, str(q["stem_md"] or ""))
                        if rule_issues:
                            issue_cnt += 1
                            all_items.append({"id": q["id"], "index": int(q["question_no"] or 1) - 1, "label": f"第 {q['question_no']} 题", "status": "needs_attention", "issues": "；".join(rule_issues), "changed": False})
                        else:
                            passed_cnt += 1
                            all_items.append({"id": q["id"], "index": int(q["question_no"] or 1) - 1, "label": f"第 {q['question_no']} 题", "status": "passed", "issues": "图文一致，已通过核验", "changed": False})
                    prefix = "插图核验完成"
                else:
                    continue

                if not has_legacy_missing and old_checked == len(all_items):
                    continue

                if not all_items:
                    conn.execute("DELETE FROM task_runs WHERE id = ?", (run["id"],))
                    deleted_baselines += 1
                else:
                    new_rep = {
                        "checked_count": len(all_items),
                        "repaired_count": 0,
                        "filled_count": 0,
                        "fixed_count": 0,
                        "passed_count": passed_cnt,
                        "remaining_issue_count": issue_cnt,
                        "items": all_items,
                    }
                    new_summary = (
                        f"{prefix}：共 {len(all_items)} 图，全部正常（✓ {passed_cnt}）"
                        if issue_cnt == 0
                        else f"{prefix}：检测到 {issue_cnt} 张插图待修复（共 {len(all_items)} 图，正常 {passed_cnt}）"
                    )
                    conn.execute(
                        "UPDATE task_runs SET summary = ?, report_json = ? WHERE id = ?",
                        (new_summary, json.dumps(new_rep, ensure_ascii=False), run["id"]),
                    )
                    updated_baselines += 1

        return {
            "cleaned_guides": cleaned_guides,
            "updated_baselines": updated_baselines,
            "deleted_baselines": deleted_baselines,
        }

    def _resolve_target_grade(self, *, student_id: str | None = None, grade: str | None = None) -> str:
        """按显式 grade 或 student_id 解析标准年级名称；未指定或学生未填年级时返回空字符串。"""
        if grade:
            ng = normalize_grade(grade)
            if ng:
                return ng
        if not student_id:
            return ""
        with self._db.connect() as conn:
            row = conn.execute("SELECT grade FROM students WHERE id = ?", (student_id,)).fetchone()
        if row is None:
            return ""
        return normalize_grade(row["grade"])

    def clear_history_runs(
        self,
        *,
        category: str | None = None,
        student_id: str | None = None,
        grade: str | None = None,
    ) -> dict[str, int]:
        """仅清理各实体较早的只读历史记录，始终保留每个实体最新的一条记录（以及全部活跃中记录）；传入学生/年级时仅清理该年级。"""
        self._db.run_migrations()
        target_grade = self._resolve_target_grade(student_id=student_id, grade=grade)
        deleted_task_runs = 0
        deleted_pipeline_jobs = 0

        with self._db.connect() as conn:
            grade_tb_ids: set[str] | None = None
            if target_grade:
                grade_tb_ids = {
                    r["id"]
                    for r in conn.execute("SELECT id, title, grade FROM textbooks").fetchall()
                    if (normalize_grade(r["grade"]) or normalize_grade(r["title"])) == target_grade
                }

            if category in (None, "all", "books", "bookshelf"):
                keep_rows = conn.execute(
                    """
                    SELECT id, textbook_id FROM (
                        SELECT id, textbook_id,
                               ROW_NUMBER() OVER (PARTITION BY textbook_id ORDER BY created_at DESC, rowid DESC) AS rn,
                               status
                        FROM textbook_pipeline_jobs
                    )
                    WHERE rn = 1 OR status IN ('queued', 'running')
                    """
                ).fetchall()
                keep_ids = [r["id"] for r in keep_rows]
                if grade_tb_ids is not None:
                    if grade_tb_ids:
                        tb_ph = ",".join("?" for _ in grade_tb_ids)
                        if keep_ids:
                            k_ph = ",".join("?" for _ in keep_ids)
                            cur = conn.execute(
                                f"DELETE FROM textbook_pipeline_jobs WHERE textbook_id IN ({tb_ph}) AND id NOT IN ({k_ph})",
                                [*grade_tb_ids, *keep_ids],
                            )
                        else:
                            cur = conn.execute(
                                f"DELETE FROM textbook_pipeline_jobs WHERE textbook_id IN ({tb_ph})",
                                [*grade_tb_ids],
                            )
                        deleted_pipeline_jobs = int(cur.rowcount or 0)
                elif keep_ids:
                    ph = ",".join("?" for _ in keep_ids)
                    cur = conn.execute(
                        f"DELETE FROM textbook_pipeline_jobs WHERE id NOT IN ({ph})",
                        keep_ids,
                    )
                    deleted_pipeline_jobs = int(cur.rowcount or 0)

            where_clause = ""
            if category in ("books", "bookshelf"):
                where_clause = "WHERE entity_type IN ('knowledge_guide', 'breakthrough_guide')"
            elif category == "exams":
                where_clause = "WHERE entity_type = 'exam'"
            elif category in ("exam_generate", "figure_repair"):
                where_clause = f"WHERE category = '{category}'"

            keep_rows = conn.execute(
                f"""
                SELECT id FROM (
                    SELECT id,
                           ROW_NUMBER() OVER (
                               PARTITION BY category, entity_type, entity_id
                               ORDER BY created_at DESC, rowid DESC
                           ) AS rn,
                           status
                    FROM task_runs
                    {where_clause}
                )
                WHERE rn = 1 OR status IN ('queued', 'running')
                """
            ).fetchall()
            keep_ids = [r["id"] for r in keep_rows]
            if keep_ids:
                ph = ",".join("?" for _ in keep_ids)
                if grade_tb_ids is not None:
                    if grade_tb_ids:
                        tb_ph = ",".join("?" for _ in grade_tb_ids)
                        del_sql = (
                            f"DELETE FROM task_runs {where_clause} AND textbook_id IN ({tb_ph}) AND id NOT IN ({ph})"
                            if where_clause
                            else f"DELETE FROM task_runs WHERE textbook_id IN ({tb_ph}) AND id NOT IN ({ph})"
                        )
                        cur = conn.execute(del_sql, [*grade_tb_ids, *keep_ids])
                        deleted_task_runs = int(cur.rowcount or 0)
                else:
                    del_sql = (
                        f"DELETE FROM task_runs {where_clause} AND id NOT IN ({ph})"
                        if where_clause
                        else f"DELETE FROM task_runs WHERE id NOT IN ({ph})"
                    )
                    cur = conn.execute(del_sql, keep_ids)
                    deleted_task_runs = int(cur.rowcount or 0)

        return {
            "deleted_pipeline_jobs": deleted_pipeline_jobs,
            "deleted_task_runs": deleted_task_runs,
            "deleted_count": deleted_pipeline_jobs + deleted_task_runs,
        }

    def list_book_figure_guide_ids(self, textbook_id: str, *, student_id: str | None = None) -> dict[str, list[str]]:
        """返回指定教材下所有包含插图或引用插图的知识点讲义与难点讲义 ID（每章节取最新一份防多学生重复）。"""
        self._db.run_migrations()
        self.ensure_baseline_tasks_for_existing_guides()
        kg_ids: list[str] = []
        bg_ids: list[str] = []
        with self._db.connect() as conn:
            seen_kg_ch: set[str] = set()
            kg_rows = conn.execute(
                """
                SELECT g.id, g.chapter_id, g.student_id
                FROM knowledge_guides g
                JOIN task_runs r ON r.category = 'figure_repair' AND r.entity_type = 'knowledge_guide' AND r.entity_id = g.id
                LEFT JOIN textbook_chapters c ON c.id = g.chapter_id
                WHERE g.textbook_id = ?
                GROUP BY g.id
                ORDER BY COALESCE(c.sort_order, 9999) ASC, g.updated_at DESC
                """,
                (textbook_id,),
            ).fetchall()
            for r in kg_rows:
                if student_id and r["student_id"] != student_id:
                    continue
                if r["chapter_id"] not in seen_kg_ch:
                    seen_kg_ch.add(r["chapter_id"])
                    kg_ids.append(r["id"])
            if not kg_ids and student_id:
                for r in kg_rows:
                    if r["chapter_id"] not in seen_kg_ch:
                        seen_kg_ch.add(r["chapter_id"])
                        kg_ids.append(r["id"])

            seen_bg_ch: set[str] = set()
            bg_rows = conn.execute(
                """
                SELECT g.id, g.chapter_id, g.student_id
                FROM breakthrough_guides g
                JOIN task_runs r ON r.category = 'figure_repair' AND r.entity_type = 'breakthrough_guide' AND r.entity_id = g.id
                LEFT JOIN textbook_chapters c ON c.id = g.chapter_id
                WHERE g.textbook_id = ?
                GROUP BY g.id
                ORDER BY COALESCE(c.sort_order, 9999) ASC, g.updated_at DESC
                """,
                (textbook_id,),
            ).fetchall()
            for r in bg_rows:
                if student_id and r["student_id"] != student_id:
                    continue
                if r["chapter_id"] not in seen_bg_ch:
                    seen_bg_ch.add(r["chapter_id"])
                    bg_ids.append(r["id"])
            if not bg_ids and student_id:
                for r in bg_rows:
                    if r["chapter_id"] not in seen_bg_ch:
                        seen_bg_ch.add(r["chapter_id"])
                        bg_ids.append(r["id"])

        return {"knowledge_guide_ids": kg_ids, "breakthrough_guide_ids": bg_ids}

    def get_two_dimension_overview(
        self,
        *,
        student_id: str | None = None,
        grade: str | None = None,
        limit_per_entity: int = 12,
    ) -> dict[str, Any]:
        """构建双维度一体化任务中心数据（支持按当前学生年级严格过滤）：
        1) bookshelf_groups（书本维度）：每本书集成「知识点/难点生成最新+只读历史」与「全书章节插图修复报告+只读历史」；
        2) exam_groups（试卷维度）：每份试卷集成「组卷最新+只读历史」与「本卷插图检测修复报告+只读历史」。
        """
        self._db.run_migrations()
        # 自动零 Token 补齐新增章节/试卷基线报告，确保新生成的知识点/难点也立即有插图统计
        self.ensure_baseline_tasks_for_existing_exams()
        self.ensure_baseline_tasks_for_existing_guides()

        target_grade = self._resolve_target_grade(student_id=student_id, grade=grade)
        pipe_ov = self._pipeline.list_jobs_overview(student_id=student_id, limit=300)
        cov_map = pipe_ov.get("coverage_by_textbook") or {}

        with self._db.connect() as conn:
            books = {
                r["id"]: dict(r)
                for r in conn.execute("SELECT id, title, subject, grade, term, publisher FROM textbooks").fetchall()
            }
            students_grade_map = {
                r["id"]: normalize_grade(r["grade"])
                for r in conn.execute("SELECT id, grade FROM students").fetchall()
            }
            chapters_map = {
                r["id"]: dict(r)
                for r in conn.execute("SELECT id, textbook_id, title, sort_order FROM textbook_chapters").fetchall()
            }
            exams_map = {
                r["id"]: dict(r)
                for r in conn.execute(
                    """
                    SELECT e.id, e.title, e.textbook_id, e.student_id, e.exam_type, e.total_score, e.created_at,
                           (SELECT COUNT(*) FROM exam_questions q WHERE q.exam_id = e.id) AS question_count,
                           (SELECT COUNT(*) FROM exam_questions q WHERE q.exam_id = e.id AND TRIM(COALESCE(q.svg_content, '')) != '') AS figure_count
                    FROM exams e
                    """
                ).fetchall()
            }
            kg_map = {
                r["id"]: dict(r)
                for r in conn.execute(
                    "SELECT id, title, textbook_id, chapter_id, student_id, concepts_json, examples_json FROM knowledge_guides"
                ).fetchall()
            }
            bg_map = {
                r["id"]: dict(r)
                for r in conn.execute(
                    "SELECT id, title, textbook_id, chapter_id, student_id, models_json, multi_solutions_json, practices_json FROM breakthrough_guides"
                ).fetchall()
            }
            run_rows = conn.execute(
                "SELECT * FROM task_runs ORDER BY created_at DESC, rowid DESC LIMIT 1000"
            ).fetchall()

        def _count_guide_svgs(etype: str, g_obj: dict[str, Any]) -> int:
            cols = ("concepts_json", "examples_json") if etype == "knowledge_guide" else ("models_json", "multi_solutions_json", "practices_json")
            total = 0
            for col in cols:
                try:
                    arr = json.loads(g_obj.get(col) or "[]")
                except Exception:
                    arr = []
                if isinstance(arr, list):
                    total += sum(1 for x in arr if isinstance(x, dict) and str(x.get("svg_content") or "").strip())
            return total

        # 按实体归组 task_runs
        exam_gen_by_eid: dict[str, list[dict[str, Any]]] = {}
        exam_fig_by_eid: dict[str, list[dict[str, Any]]] = {}
        guide_fig_by_key: dict[tuple[str, str], list[dict[str, Any]]] = {}

        for row in run_rows:
            run = self._hydrate_run(row)
            if run["category"] == "exam_generate" and run["entity_type"] == "exam":
                exam_gen_by_eid.setdefault(run["entity_id"], []).append(run)
            elif run["category"] == "figure_repair":
                if run["entity_type"] == "exam":
                    exam_fig_by_eid.setdefault(run["entity_id"], []).append(run)
                elif run["entity_type"] in ("knowledge_guide", "breakthrough_guide"):
                    guide_fig_by_key.setdefault((run["entity_type"], run["entity_id"]), []).append(run)

        def _slim_figure_run(run: dict[str, Any], *, is_history: bool = False) -> dict[str, Any]:
            rep = run.get("report") if isinstance(run.get("report"), dict) else {}
            if is_history and rep:
                items = rep.get("items") if isinstance(rep.get("items"), list) else []
                non_passed = [
                    {
                        "id": it.get("id"),
                        "index": it.get("index"),
                        "label": it.get("label"),
                        "status": it.get("status"),
                        "issues": str(it.get("issues") or "")[:160],
                        "changed": bool(it.get("changed")),
                    }
                    for it in items
                    if isinstance(it, dict) and it.get("status") != "passed"
                ][:5]
                rep = {k: v for k, v in rep.items() if k != "items"}
                if non_passed:
                    rep["items"] = non_passed
            out = {
                "id": run["id"],
                "status": run.get("status", ""),
                "trigger_reason": run.get("trigger_reason", ""),
                "summary": run.get("summary", ""),
                "error_message": run.get("error_message", ""),
                "created_at": run.get("created_at"),
                "finished_at": run.get("finished_at"),
            }
            if rep:
                out["report"] = rep
            return out

        def _slim_pipeline_history_job(job: dict[str, Any]) -> dict[str, Any]:
            copy = {k: v for k, v in job.items() if k != "unit_statuses"}
            units = job.get("unit_statuses") if isinstance(job.get("unit_statuses"), list) else []
            if job.get("status") in ("failed", "partial_failed", "interrupted") and units:
                copy["unit_statuses"] = [u for u in units if isinstance(u, dict) and u.get("status") != "done"][:20]
            else:
                copy["unit_statuses"] = []
            return copy

        fig_hist_limit = min(limit_per_entity, 2)
        pipe_hist_limit = min(limit_per_entity, 5)

        # 将知识点/难点插图修复归入各自所属教材 textbook_id 下（每章去重，优先当前学生，按章节排序）
        book_figure_best: dict[tuple[str, str, str], tuple[int, str, dict[str, Any]]] = {}
        for (etype, gid), rlist in guide_fig_by_key.items():
            g_obj = kg_map.get(gid) if etype == "knowledge_guide" else bg_map.get(gid)
            if g_obj is None:
                continue
            tb_id = str(g_obj["textbook_id"] or "")
            if not tb_id:
                continue
            ch_id = str(g_obj.get("chapter_id") or gid)
            ch = chapters_map.get(ch_id) or {}
            latest = rlist[0]
            history = [_slim_figure_run(h, is_history=True) for h in rlist[1 : 1 + fig_hist_limit]]
            rep = latest.get("report") if isinstance(latest.get("report"), dict) else {}
            actual_svg = _count_guide_svgs(etype, g_obj)
            checked_cnt = int(rep["checked_count"]) if isinstance(rep.get("checked_count"), int) and rep.get("checked_count") is not None else actual_svg
            if actual_svg == 0 and latest.get("status") == "completed" and checked_cnt == 0:
                continue
            rem = int(rep.get("remaining_issue_count") or 0)
            has_issues = latest.get("status") in ("failed", "interrupted") or rem > 0
            entry = {
                "entity_type": etype,
                "entity_id": gid,
                "chapter_id": ch_id,
                "chapter_title": str(ch.get("title") or g_obj["title"]),
                "chapter_sort": int(ch.get("sort_order") or 9999),
                "entity_title": g_obj["title"],
                "textbook_id": tb_id,
                "checked_count": actual_svg if actual_svg > 0 else checked_cnt,
                "remaining_issue_count": rem,
                "has_report_issues": has_issues,
                "latest": _slim_figure_run(latest, is_history=False),
                "history": history,
                "history_count": max(0, len(rlist) - 1),
            }
            prio = 1 if (student_id and str(g_obj.get("student_id") or "") == student_id) else 0
            ts_key = str(latest.get("created_at") or "")
            dedup_key = (tb_id, etype, ch_id)
            prev = book_figure_best.get(dedup_key)
            if prev is None or (prio, ts_key) > (prev[0], prev[1]):
                book_figure_best[dedup_key] = (prio, ts_key, entry)

        book_figure_guides: dict[str, list[dict[str, Any]]] = {}
        for (_, _, _), (_, _, entry) in book_figure_best.items():
            book_figure_guides.setdefault(entry["textbook_id"], []).append(entry)

        for tb_id, flist in book_figure_guides.items():
            flist.sort(key=lambda x: (x["chapter_sort"], 0 if x["entity_type"] == "knowledge_guide" else 1))

        # ---------- 维度 1：📚 书本任务（每本书一个入口，融合生成任务 + 本书知识点/难点插图修复） ----------
        jobs_by_tb: dict[str, list[dict[str, Any]]] = {}
        for j in pipe_ov.get("items") or []:
            tb_id = str(j.get("textbook_id") or "")
            if tb_id:
                jobs_by_tb.setdefault(tb_id, []).append(j)

        all_book_ids = list(dict.fromkeys(list(jobs_by_tb.keys()) + list(book_figure_guides.keys())))
        bookshelf_groups: list[dict[str, Any]] = []
        for tb_id in all_book_ids:
            jlist = jobs_by_tb.get(tb_id) or []
            latest = jlist[0] if jlist else None
            history = [_slim_pipeline_history_job(h) for h in jlist[1 : 1 + pipe_hist_limit]] if len(jlist) > 1 else []
            bk = books.get(tb_id) or {}
            bk_title = bk.get("title") or (latest.get("textbook_title") if latest else "") or tb_id
            bk_grade = normalize_grade(bk.get("grade")) or normalize_grade(bk_title)
            if target_grade and bk_grade != target_grade:
                continue
            fguides = book_figure_guides.get(tb_id) or []

            kg_figs = sum(fg["checked_count"] for fg in fguides if fg["entity_type"] == "knowledge_guide")
            bg_figs = sum(fg["checked_count"] for fg in fguides if fg["entity_type"] == "breakthrough_guide")
            fig_issues = sum(
                max(1, fg["remaining_issue_count"]) if fg["has_report_issues"] else 0 for fg in fguides
            )
            fig_active = sum(1 for fg in fguides if fg["latest"].get("status") in ("running", "queued"))
            gen_problem = bool(latest and latest.get("status") in ("failed", "partial_failed", "interrupted"))
            gen_active = bool(latest and latest.get("status") in ("running", "queued"))

            bookshelf_groups.append(
                {
                    "entity_type": "textbook",
                    "entity_id": tb_id,
                    "entity_title": bk_title,
                    "subject": bk.get("subject") or "",
                    "grade": bk.get("grade") or bk_grade,
                    "book_exists": tb_id in books,
                    "coverage": cov_map.get(tb_id) or {},
                    "latest": latest,
                    "history": history,
                    "history_count": max(0, len(jlist) - 1),
                    "has_problem": gen_problem or fig_issues > 0,
                    "is_active": gen_active or fig_active > 0,
                    "figure_summary": {
                        "knowledge_figures": kg_figs,
                        "breakthrough_figures": bg_figs,
                        "total_figures": kg_figs + bg_figs,
                        "guide_count": len(fguides),
                        "issue_count": fig_issues,
                        "active_count": fig_active,
                    },
                    "figure_guides": fguides,
                }
            )

        bookshelf_groups.sort(
            key=lambda g: str((g["latest"] or {}).get("updated_at") or (g["latest"] or {}).get("created_at") or ""),
            reverse=True,
        )
        bookshelf_groups.sort(key=lambda g: 0 if g["is_active"] else (1 if g["has_problem"] else 2))

        # ---------- 维度 2：📝 试卷任务（每份试卷一个入口，融合组卷 + 本卷插图检测修复报告） ----------
        all_exam_ids = list(dict.fromkeys(list(exam_gen_by_eid.keys()) + list(exam_fig_by_eid.keys())))
        exam_groups: list[dict[str, Any]] = []
        for eid in all_exam_ids:
            gen_list = exam_gen_by_eid.get(eid) or []
            fig_list = exam_fig_by_eid.get(eid) or []
            latest_gen = gen_list[0] if gen_list else None
            gen_hist = gen_list[1 : 1 + pipe_hist_limit] if len(gen_list) > 1 else []
            latest_fig = fig_list[0] if fig_list else None
            fig_hist = [_slim_figure_run(h, is_history=True) for h in fig_list[1 : 1 + fig_hist_limit]] if len(fig_list) > 1 else []

            ex = exams_map.get(eid)
            ref_run = latest_gen or latest_fig or {}
            tb_id = (ex["textbook_id"] if ex else "") or str(ref_run.get("textbook_id") or "")
            ex_stu_id = (ex["student_id"] if ex else "") or str(ref_run.get("student_id") or "")
            bk = books.get(tb_id) or {}
            ex_title = (ex["title"] if ex else "") or str(ref_run.get("entity_title") or eid)
            ex_grade = (
                normalize_grade(bk.get("grade"))
                or normalize_grade(bk.get("title"))
                or students_grade_map.get(ex_stu_id, "")
                or normalize_grade(ex_title)
            )
            if target_grade and ex_grade != target_grade:
                continue

            fig_rep = (latest_fig.get("report") if latest_fig and isinstance(latest_fig.get("report"), dict) else {})
            fig_rem = int(fig_rep.get("remaining_issue_count") or 0)
            has_fig_issues = bool(
                latest_fig and (latest_fig.get("status") in ("failed", "interrupted") or fig_rem > 0)
            )
            gen_problem = bool(latest_gen and latest_gen.get("status") in ("failed", "interrupted"))
            is_active = bool(
                (latest_gen and latest_gen.get("status") in ("running", "queued"))
                or (latest_fig and latest_fig.get("status") in ("running", "queued"))
            )
            latest_ts = max(
                str((latest_gen or {}).get("created_at") or ""),
                str((latest_fig or {}).get("created_at") or ""),
            )

            exam_groups.append(
                {
                    "entity_type": "exam",
                    "entity_id": eid,
                    "entity_title": ex_title,
                    "textbook_id": tb_id,
                    "subject": bk.get("subject") or "",
                    "grade": bk.get("grade") or ex_grade,
                    "exam_exists": ex is not None,
                    "question_count": int(ex["question_count"]) if ex else int((ref_run.get("payload") or {}).get("question_count") or 0),
                    "figure_count": int(ex["figure_count"]) if ex else int(fig_rep.get("checked_count") or 0),
                    "latest": latest_gen,
                    "history": gen_hist,
                    "history_count": max(0, len(gen_list) - 1),
                    "figure_latest": latest_fig,
                    "figure_history": fig_hist,
                    "figure_history_count": max(0, len(fig_list) - 1),
                    "has_figure_issues": has_fig_issues,
                    "has_problem": gen_problem or has_fig_issues,
                    "is_active": is_active,
                    "_sort_ts": latest_ts,
                }
            )

        exam_groups.sort(key=lambda g: g["_sort_ts"], reverse=True)
        exam_groups.sort(key=lambda g: 0 if g["is_active"] else (1 if g["has_problem"] else 2))
        for g in exam_groups:
            g.pop("_sort_ts", None)

        books_active = sum(1 for g in bookshelf_groups if g["is_active"])
        books_problem = sum(1 for g in bookshelf_groups if g["has_problem"])
        exams_active = sum(1 for g in exam_groups if g["is_active"])
        exams_problem = sum(1 for g in exam_groups if g["has_problem"])

        pipe_rt = pipe_ov.get("runtime") or {}
        runtime = {
            **pipe_rt,
            "filter_grade": target_grade,
            "books_count": len(bookshelf_groups),
            "books_active": books_active,
            "books_problem": books_problem,
            "exams_count": len(exam_groups),
            "exams_active": exams_active,
            "exams_problem": exams_problem,
            "total_active": books_active + exams_active,
            "total_problem": books_problem + exams_problem,
            "zxx_auto_update": pipe_ov.get("zxx_auto_update") or {},
            "auto_heal": self._auto_heal.get_status() if self._auto_heal is not None else {},
        }

        return {
            "runtime": runtime,
            "bookshelf_groups": bookshelf_groups,
            "exam_groups": exam_groups,
        }

    # 兼容别名
    get_three_dimension_overview = get_two_dimension_overview
