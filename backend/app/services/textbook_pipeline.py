"""教材全自动并发流水线后台编排服务（SQLite 持久化状态 + 多书/多单元并发池 + 知识点与难点并行生成）。"""

from __future__ import annotations

import asyncio
import json
import logging
import uuid
from typing import Any, Awaitable, Callable

from app.core.database import DatabaseManager
from app.services.breakthrough_service import BreakthroughService
from app.services.knowledge_service import KnowledgeService
from app.services.student_service import StudentService
from app.services.textbook_service import TextbookService

logger = logging.getLogger(__name__)

_AUTO_PIPELINE_SETTING_KEY = "textbook_auto_pipeline"
_ACTIVE_STATUSES = ("queued", "running")
_DEFAULT_CONCURRENCY = 4
_MAX_CONCURRENCY = 8


class _DynamicConcurrencyLimiter:
    """支持运行时动态调整并发上限的异步槽位控制器（在设置页切换并发数立即生效）。"""

    def __init__(self, limit_getter: Callable[[], int]) -> None:
        self._limit_getter = limit_getter
        self._active = 0
        self._cond: asyncio.Condition | None = None
        self._cond_loop: asyncio.AbstractEventLoop | None = None

    def _get_cond(self) -> asyncio.Condition:
        loop = asyncio.get_running_loop()
        if self._cond is None or self._cond_loop is not loop:
            self._cond = asyncio.Condition()
            self._cond_loop = loop
            self._active = 0
        return self._cond

    async def __aenter__(self) -> None:
        cond = self._get_cond()
        async with cond:
            await cond.wait_for(lambda: self._active < max(1, self._limit_getter()))
            self._active += 1

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        cond = self._get_cond()
        async with cond:
            self._active = max(0, self._active - 1)
            cond.notify_all()

    @property
    def active_count(self) -> int:
        return self._active

    def notify_limit_changed(self) -> None:
        if self._cond is None or self._cond_loop is None:
            return
        try:
            if self._cond_loop.is_running():
                async def _wake() -> None:
                    assert self._cond is not None
                    async with self._cond:
                        self._cond.notify_all()
                self._cond_loop.create_task(_wake())
        except Exception:
            pass


class TextbookPipelineService:
    """管理教材更新后的全自动多线程/并发后台流水线：目录识别 -> 多单元并发（页码解析 -> 知识点 & 难点并行生成）。"""

    def __init__(
        self,
        db: DatabaseManager,
        students: StudentService,
        textbooks: TextbookService,
        knowledge: KnowledgeService,
        breakthrough: BreakthroughService,
        *,
        pace_seconds: float = 0.15,
    ) -> None:
        self._db = db
        self._students = students
        self._textbooks = textbooks
        self._knowledge = knowledge
        self._breakthrough = breakthrough
        self._pace_seconds = max(0.0, float(pace_seconds))
        self._worker_task: asyncio.Task[None] | None = None
        self._daily_zxx_task: asyncio.Task[None] | None = None
        self._active_book_tasks: set[asyncio.Task[None]] = set()
        self._cancelled_jobs: set[str] = set()
        self._unit_limiter = _DynamicConcurrencyLimiter(self.get_concurrency)

    # ---------- 全局开关、并发数与重启恢复 ----------

    def get_auto_pipeline_enabled(self) -> bool:
        raw = self._db.get_setting(_AUTO_PIPELINE_SETTING_KEY)
        if isinstance(raw, dict) and "enabled" in raw:
            return bool(raw["enabled"])
        return True

    def get_concurrency(self) -> int:
        raw = self._db.get_setting(_AUTO_PIPELINE_SETTING_KEY)
        if isinstance(raw, dict) and "concurrency" in raw:
            try:
                return max(1, min(int(raw["concurrency"]), _MAX_CONCURRENCY))
            except Exception:
                pass
        return _DEFAULT_CONCURRENCY

    def get_pipeline_config(self) -> dict[str, Any]:
        return {
            "auto_pipeline_enabled": self.get_auto_pipeline_enabled(),
            "concurrency": self.get_concurrency(),
        }

    def set_pipeline_config(
        self,
        *,
        auto_pipeline_enabled: bool | None = None,
        concurrency: int | None = None,
    ) -> dict[str, Any]:
        cur_enabled = self.get_auto_pipeline_enabled() if auto_pipeline_enabled is None else bool(auto_pipeline_enabled)
        cur_conc = (
            self.get_concurrency()
            if concurrency is None
            else max(1, min(int(concurrency), _MAX_CONCURRENCY))
        )
        self._db.set_setting(_AUTO_PIPELINE_SETTING_KEY, {"enabled": cur_enabled, "concurrency": cur_conc})
        self._unit_limiter.notify_limit_changed()
        return {"auto_pipeline_enabled": cur_enabled, "concurrency": cur_conc}

    def set_auto_pipeline_enabled(self, enabled: bool) -> dict[str, Any]:
        return self.set_pipeline_config(auto_pipeline_enabled=bool(enabled))

    def mark_stale_jobs_interrupted(self) -> int:
        """服务启动时将遗留未完成的 queued/running 任务标记为 interrupted（不静默重复扣额度，支持一键续跑）。"""
        self._db.run_migrations()
        with self._db.connect() as conn:
            cur = conn.execute(
                """
                UPDATE textbook_pipeline_jobs
                SET status = 'interrupted',
                    current_step = '服务重启导致任务中断，可点击「继续补跑」从断点恢复',
                    updated_at = datetime('now'),
                    finished_at = datetime('now')
                WHERE status IN ('queued', 'running')
                """
            )
            # 同一本书已有更新的成功任务时，自动将此前遗留的失败/中断旧记录归档为已替代，避免永远残留在“失败/中断”列表
            superseded_cur = conn.execute(
                """
                UPDATE textbook_pipeline_jobs
                SET status = 'cancelled',
                    current_step = '已被后续成功任务替代（自动归档）',
                    error_message = '',
                    updated_at = datetime('now'),
                    finished_at = COALESCE(finished_at, datetime('now'))
                WHERE status IN ('failed', 'partial_failed', 'interrupted')
                  AND EXISTS (
                      SELECT 1 FROM textbook_pipeline_jobs newer
                      WHERE newer.textbook_id = textbook_pipeline_jobs.textbook_id
                        AND newer.status = 'completed'
                        AND newer.rowid > textbook_pipeline_jobs.rowid
                  )
                """
            )
            _ = superseded_cur.rowcount
            return int(cur.rowcount or 0)

    def start_daily_zxx_checker(
        self,
        *,
        interval_seconds: float = 86400.0,
        initial_delay_seconds: float = 20.0,
    ) -> None:
        """启动后台每日静默巡检：比对智慧教育平台已入库教材的远程 MD5/版本指纹，有新版自动拉取更新。"""
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        if self._daily_zxx_task is not None and not self._daily_zxx_task.done():
            return

        async def _loop() -> None:
            import time as _time

            try:
                if initial_delay_seconds > 0:
                    await asyncio.sleep(initial_delay_seconds)
                while True:
                    state = self._db.get_setting("zxx_auto_update_state") or {}
                    last_ts = int(state.get("last_checked_ts") or 0) if isinstance(state, dict) else 0
                    elapsed = max(0.0, _time.time() - last_ts)
                    if elapsed >= interval_seconds:
                        try:
                            res = await self._textbooks.check_and_auto_update_zxx_books()
                            for ub in res.get("updated_books") or []:
                                self.enqueue(
                                    ub["id"],
                                    trigger_reason="book_update",
                                    mode="sync_diff",
                                    respect_auto_setting=True,
                                )
                        except asyncio.CancelledError:
                            raise
                        except Exception as exc:
                            logger.warning("每日智慧教育平台教材更新静默检查异常（不影响主服务）: %s", exc)
                        await asyncio.sleep(max(60.0, interval_seconds))
                    else:
                        await asyncio.sleep(max(60.0, interval_seconds - elapsed))
            except asyncio.CancelledError:
                return

        self._daily_zxx_task = loop.create_task(_loop(), name="learneasy-daily-zxx-update-checker")

    async def shutdown(self) -> None:
        """优雅关闭后台 worker、每日巡检与所有并发子任务（用于测试或服务退出）。"""
        daily_task = self._daily_zxx_task
        self._daily_zxx_task = None
        if daily_task is not None and not daily_task.done():
            daily_task.cancel()
        task = self._worker_task
        self._worker_task = None
        subtasks = list(self._active_book_tasks)
        self._active_book_tasks.clear()
        for t in subtasks:
            if not t.done():
                t.cancel()
        if task is not None and not task.done():
            task.cancel()
        for t in ([daily_task] if daily_task is not None else []) + ([task] if task is not None else []) + subtasks:
            try:
                await t
            except asyncio.CancelledError:
                pass
            except Exception:
                pass

    # ---------- 查询与聚合 ----------

    @staticmethod
    def _hydrate_job(row: Any) -> dict[str, Any]:
        d = dict(row)
        raw_units = d.pop("unit_statuses_json", "[]") or "[]"
        try:
            d["unit_statuses"] = json.loads(raw_units)
        except Exception:
            d["unit_statuses"] = []
        total = int(d.get("total_units") or 0)
        done = int(d.get("completed_units") or 0)
        failed = int(d.get("failed_units") or 0)
        if total > 0:
            d["progress_percent"] = min(100, int(round((done + failed) * 100 / total)))
        elif d.get("status") == "completed":
            d["progress_percent"] = 100
        elif d.get("stage") == "toc":
            d["progress_percent"] = 8
        else:
            d["progress_percent"] = 0
        return d

    def get_job(self, job_id: str) -> dict[str, Any]:
        self._db.run_migrations()
        with self._db.connect() as conn:
            row = conn.execute(
                """
                SELECT j.*, t.title AS textbook_title
                FROM textbook_pipeline_jobs j
                LEFT JOIN textbooks t ON t.id = j.textbook_id
                WHERE j.id = ?
                """,
                (job_id,),
            ).fetchone()
        if row is None:
            raise KeyError(f"流水线任务不存在: {job_id}")
        return self._hydrate_job(row)

    def get_coverage_map(self, student_id: str | None = None) -> dict[str, dict[str, int]]:
        """统计书架每本教材的全部章节（含章/一级单元与全部节/小节）解析、知识点梳理、难点提高覆盖数及自动目录/更新状态。"""
        self._db.run_migrations()
        with self._db.connect() as conn:
            books = conn.execute(
                "SELECT id, toc_status, toc_source, page_count, pending_diff_sync FROM textbooks"
            ).fetchall()
            out: dict[str, dict[str, int]] = {}
            for b in books:
                bid = b["id"]
                all_chs = conn.execute(
                    "SELECT id, level, title, parse_status FROM textbook_chapters WHERE textbook_id = ? ORDER BY sort_order ASC",
                    (bid,),
                ).fetchall()
                chs_dicts = [dict(u) for u in all_chs]
                ch_ids = [u["id"] for u in chs_dicts]
                top_unit_cnt = sum(1 for u in chs_dicts if u["level"] == "unit")
                section_cnt = sum(1 for u in chs_dicts if u["level"] != "unit")
                parsed_cnt = sum(1 for u in chs_dicts if u["parse_status"] == "parsed")
                needs_toc_ai, _ = self._textbooks.needs_auto_toc_upgrade(dict(b), chs_dicts)
                kg_cnt = 0
                bt_cnt = 0
                if ch_ids:
                    ph = ",".join("?" for _ in ch_ids)
                    # 因多学生会自动克隆基线，统计章节级已生成数量即可准确反映是否可开箱即学
                    kg_cnt = conn.execute(
                        f"SELECT COUNT(DISTINCT chapter_id) FROM knowledge_guides WHERE chapter_id IN ({ph})",
                        ch_ids,
                    ).fetchone()[0]
                    bt_cnt = conn.execute(
                        f"SELECT COUNT(DISTINCT chapter_id) FROM breakthrough_guides WHERE chapter_id IN ({ph})",
                        ch_ids,
                    ).fetchone()[0]
                out[bid] = {
                    "unit_count": len(ch_ids),
                    "top_unit_count": int(top_unit_cnt),
                    "section_count": int(section_cnt),
                    "parsed_unit_count": int(parsed_cnt),
                    "knowledge_unit_count": int(kg_cnt),
                    "breakthrough_unit_count": int(bt_cnt),
                    "has_any_generated": 1 if (kg_cnt > 0 or bt_cnt > 0) else 0,
                    "toc_ready": 0 if needs_toc_ai else 1,
                    "pending_diff_sync": 1 if int(b["pending_diff_sync"] or 0) else 0,
                }
            return out

    def list_jobs_overview(
        self,
        *,
        textbook_id: str | None = None,
        student_id: str | None = None,
        limit: int = 50,
    ) -> dict[str, Any]:
        self._db.run_migrations()
        params: list[Any] = []
        where = ""
        if textbook_id and textbook_id.strip():
            where = "WHERE j.textbook_id = ?"
            params.append(textbook_id.strip())
        params.append(min(max(1, int(limit)), 100))

        with self._db.connect() as conn:
            rows = conn.execute(
                f"""
                SELECT j.*, t.title AS textbook_title
                FROM textbook_pipeline_jobs j
                LEFT JOIN textbooks t ON t.id = j.textbook_id
                {where}
                ORDER BY j.created_at DESC, j.rowid DESC
                LIMIT ?
                """,
                params,
            ).fetchall()

            latest_rows = conn.execute(
                """
                SELECT j.*, t.title AS textbook_title
                FROM textbook_pipeline_jobs j
                LEFT JOIN textbooks t ON t.id = j.textbook_id
                WHERE j.rowid IN (
                    SELECT MAX(rowid) FROM textbook_pipeline_jobs GROUP BY textbook_id
                )
                """
            ).fetchall()

            counts_rows = conn.execute(
                "SELECT status, COUNT(*) AS cnt FROM textbook_pipeline_jobs GROUP BY status"
            ).fetchall()

        items = [self._hydrate_job(r) for r in rows]
        latest_by_tb = {r["textbook_id"]: self._hydrate_job(r) for r in latest_rows}
        status_counts = {str(r["status"]): int(r["cnt"]) for r in counts_rows}
        # 顶部计数按“活跃任务总数” + “按教材维度当前最新状态仍为失败/中断的书本数”计算，避免旧历史失败记录误导重复补跑
        running_cnt = status_counts.get("running", 0)
        queued_cnt = status_counts.get("queued", 0)
        latest_failed_cnt = sum(
            1
            for j in latest_by_tb.values()
            if j["status"] in ("failed", "partial_failed", "interrupted")
        )
        has_active = (running_cnt + queued_cnt) > 0 or any(j["status"] in _ACTIVE_STATUSES for j in latest_by_tb.values())
        zxx_auto_state = self._db.get_setting("zxx_auto_update_state") or {}
        return {
            "auto_pipeline_enabled": self.get_auto_pipeline_enabled(),
            "concurrency": self.get_concurrency(),
            "has_active": has_active,
            "items": items,
            "latest_by_textbook": latest_by_tb,
            "coverage_by_textbook": self.get_coverage_map(student_id=student_id),
            "runtime": {
                "active_slots": self._unit_limiter.active_count,
                "max_slots": self.get_concurrency(),
                "running_books": sum(1 for t in self._active_book_tasks if not t.done()),
                "running_count": running_cnt,
                "queued_count": queued_cnt,
                "failed_count": latest_failed_cnt,
                "completed_count": status_counts.get("completed", 0),
                "daily_zxx_checker_active": bool(self._daily_zxx_task is not None and not self._daily_zxx_task.done()),
            },
            "zxx_auto_update": zxx_auto_state if isinstance(zxx_auto_state, dict) else {},
        }

    def cancel_all_active_jobs(self) -> int:
        """一键取消全部排队中或运行中的后台流水线任务。"""
        self._db.run_migrations()
        with self._db.connect() as conn:
            rows = conn.execute(
                "SELECT id, status FROM textbook_pipeline_jobs WHERE status IN ('queued', 'running')"
            ).fetchall()
            for r in rows:
                self._cancelled_jobs.add(r["id"])
                if r["status"] == "queued":
                    conn.execute(
                        """
                        UPDATE textbook_pipeline_jobs
                        SET status = 'cancelled', stage = 'done', current_step = '已批量取消',
                            updated_at = datetime('now'), finished_at = datetime('now')
                        WHERE id = ?
                        """,
                        (r["id"],),
                    )
                else:
                    conn.execute(
                        """
                        UPDATE textbook_pipeline_jobs
                        SET current_step = '正在取消，当前步骤结束后停止...', updated_at = datetime('now')
                        WHERE id = ?
                        """,
                        (r["id"],),
                    )
        return len(rows)

    def clear_finished_jobs(self) -> int:
        """清理已完成/已取消/已失败/已中断的历史任务记录，保留活跃任务。"""
        self._db.run_migrations()
        with self._db.connect() as conn:
            cur = conn.execute(
                "DELETE FROM textbook_pipeline_jobs WHERE status NOT IN ('queued', 'running')"
            )
            return int(cur.rowcount or 0)

    # ---------- 入队、取消与调度 ----------

    def _resolve_student_id(self, student_id: str | None) -> str:
        clean = (student_id or "").strip()
        if clean:
            with self._db.connect() as conn:
                row = conn.execute("SELECT id FROM students WHERE id = ?", (clean,)).fetchone()
            if row is not None:
                return clean
        default_stu = self._students.ensure_default_student()
        return str(default_stu["id"])

    def _ensure_worker_started(self) -> None:
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        if self._worker_task is None or self._worker_task.done():
            self._worker_task = loop.create_task(self._worker_loop(), name="learneasy-textbook-pipeline")

    def enqueue(
        self,
        textbook_id: str,
        *,
        student_id: str | None = None,
        trigger_reason: str = "manual",
        mode: str = "incremental",
        force_toc: bool = False,
        respect_auto_setting: bool = False,
    ) -> dict[str, Any] | None:
        """将教材全自动解析/知识点/难点任务加入串行后台队列并立即返回任务快照。"""
        if respect_auto_setting and not self.get_auto_pipeline_enabled():
            return None

        self._db.run_migrations()
        # 确认教材存在；若该书已检测到新版 PDF 待差异同步，普通增量/补跑自动提升为差异同步模式
        book = self._textbooks.get_textbook(textbook_id)
        is_sync_diff = (
            mode == "sync_diff"
            or trigger_reason == "book_update"
            or (bool(book.get("pending_diff_sync")) and mode != "force")
        )
        eff_trigger = "book_update" if is_sync_diff else trigger_reason
        clean_mode = mode if mode in ("incremental", "force", "retry_failed") else "incremental"
        resolved_student = self._resolve_student_id(student_id)

        with self._db.connect() as conn:
            active = conn.execute(
                """
                SELECT * FROM textbook_pipeline_jobs
                WHERE textbook_id = ? AND status IN ('queued', 'running')
                ORDER BY rowid DESC LIMIT 1
                """,
                (textbook_id,),
            ).fetchone()

            if active is not None:
                # 教材更新差异同步/强制重跑/目录变化时，取消旧任务并创建新任务；否则复用已有活跃任务避免重复入队
                if clean_mode == "force" or force_toc or is_sync_diff or eff_trigger in ("toc_ai", "toc_manual"):
                    self._cancelled_jobs.add(active["id"])
                    if active["status"] == "queued":
                        conn.execute(
                            """
                            UPDATE textbook_pipeline_jobs
                            SET status = 'cancelled', current_step = '已被新任务替代',
                                updated_at = datetime('now'), finished_at = datetime('now')
                            WHERE id = ?
                            """,
                            (active["id"],),
                        )
                else:
                    self._ensure_worker_started()
                    return self.get_job(active["id"])

            # 覆盖全书所有章与小节（unit + section）
            units = list(book.get("chapters") or [])
            initial_units = [
                {
                    "id": u["id"],
                    "level": u.get("level") or "unit",
                    "title": u["title"],
                    "start_page": u["start_page"],
                    "end_page": u["end_page"],
                    "status": "pending",
                    "step": "",
                    "error": "",
                }
                for u in units
            ]
            job_id = f"pj_{uuid.uuid4().hex[:10]}"
            step_label = "排队等待执行（目录 + 全书章/节增量补齐知识点与难点）..."
            if is_sync_diff:
                step_label = "排队等待执行（教材更新智能差异同步：新增增补、删减清理）..."
            elif force_toc:
                step_label = "排队等待执行（重识目录 + 全书章/节补齐）..."
            stage_hint = "force_toc" if force_toc else ("sync_diff" if is_sync_diff else "queued")
            # 新发起补跑/重试任务时，立即将同一本书此前遗留的 failed/partial_failed/interrupted 旧记录归档，避免继续停留在“失败/中断”列表
            conn.execute(
                """
                UPDATE textbook_pipeline_jobs
                SET status = 'cancelled',
                    current_step = '已发起继续补跑，由新任务接管',
                    error_message = '',
                    updated_at = datetime('now'),
                    finished_at = COALESCE(finished_at, datetime('now'))
                WHERE textbook_id = ? AND status IN ('failed', 'partial_failed', 'interrupted')
                """,
                (textbook_id,),
            )

            conn.execute(
                """
                INSERT INTO textbook_pipeline_jobs (
                    id, textbook_id, student_id, trigger_reason, mode, status, stage,
                    total_units, completed_units, failed_units,
                    current_unit_id, current_unit_title, current_step, unit_statuses_json, error_message
                ) VALUES (?, ?, ?, ?, ?, 'queued', ?, ?, 0, 0, '', '', ?, ?, '')
                """,
                (
                    job_id,
                    textbook_id,
                    resolved_student,
                    eff_trigger,
                    clean_mode,
                    stage_hint,
                    len(initial_units),
                    step_label,
                    json.dumps(initial_units, ensure_ascii=False),
                ),
            )

        self._ensure_worker_started()
        return self.get_job(job_id)

    def enqueue_all(
        self,
        *,
        student_id: str | None = None,
        mode: str = "incremental",
        force_toc: bool = False,
        grade: str | None = None,
        textbook_ids: list[str] | None = None,
    ) -> dict[str, Any]:
        """整体生成书架（或指定年级/教材列表）的目录解析、知识点梳理与难点提高（并发排队，绝不自动组卷）。"""
        books = self._textbooks.list_textbooks(grade=grade)
        if textbook_ids is not None:
            allowed_ids = {str(tid).strip() for tid in textbook_ids if str(tid).strip()}
            books = [b for b in books if b["id"] in allowed_ids]
        coverage = self.get_coverage_map(student_id=student_id)
        clean_mode = mode if mode in ("incremental", "force", "retry_failed") else "incremental"
        jobs: list[dict[str, Any]] = []
        skipped_count = 0

        for b in books:
            bid = b["id"]
            cov = coverage.get(bid) or {}
            is_complete = (
                bool(cov.get("toc_ready"))
                and not bool(cov.get("pending_diff_sync"))
                and int(cov.get("unit_count") or 0) > 0
                and int(cov.get("parsed_unit_count") or 0) >= int(cov.get("unit_count") or 0)
                and int(cov.get("knowledge_unit_count") or 0) >= int(cov.get("unit_count") or 0)
                and int(cov.get("breakthrough_unit_count") or 0) >= int(cov.get("unit_count") or 0)
            )
            if clean_mode == "incremental" and not force_toc and is_complete:
                skipped_count += 1
                continue
            job = self.enqueue(
                bid,
                student_id=student_id,
                trigger_reason="batch_shelf",
                mode=clean_mode,
                force_toc=force_toc,
                respect_auto_setting=False,
            )
            if job is not None:
                jobs.append(job)

        return {
            "total_books": len(books),
            "enqueued_count": len(jobs),
            "skipped_count": skipped_count,
            "jobs": jobs,
        }

    def cancel_job(self, job_id: str) -> dict[str, Any]:
        self._db.run_migrations()
        self._cancelled_jobs.add(job_id)
        with self._db.connect() as conn:
            row = conn.execute("SELECT status FROM textbook_pipeline_jobs WHERE id = ?", (job_id,)).fetchone()
            if row is None:
                raise KeyError(f"流水线任务不存在: {job_id}")
            if row["status"] == "queued":
                conn.execute(
                    """
                    UPDATE textbook_pipeline_jobs
                    SET status = 'cancelled', stage = 'done', current_step = '已取消',
                        updated_at = datetime('now'), finished_at = datetime('now')
                    WHERE id = ?
                    """,
                    (job_id,),
                )
            elif row["status"] == "running":
                conn.execute(
                    """
                    UPDATE textbook_pipeline_jobs
                    SET current_step = '正在取消，当前步骤结束后停止...', updated_at = datetime('now')
                    WHERE id = ?
                    """,
                    (job_id,),
                )
        return self.get_job(job_id)

    def cancel_for_textbook(self, textbook_id: str) -> None:
        self._db.run_migrations()
        with self._db.connect() as conn:
            rows = conn.execute(
                "SELECT id, status FROM textbook_pipeline_jobs WHERE textbook_id = ? AND status IN ('queued', 'running')",
                (textbook_id,),
            ).fetchall()
            for r in rows:
                self._cancelled_jobs.add(r["id"])
                if r["status"] == "queued":
                    conn.execute(
                        """
                        UPDATE textbook_pipeline_jobs
                        SET status = 'cancelled', stage = 'done', current_step = '教材已删除，任务取消',
                            updated_at = datetime('now'), finished_at = datetime('now')
                        WHERE id = ?
                        """,
                        (r["id"],),
                    )

    # ---------- 后台串行执行器 ----------

    def _is_cancelled(self, job_id: str) -> bool:
        if job_id in self._cancelled_jobs:
            return True
        with self._db.connect() as conn:
            row = conn.execute("SELECT status FROM textbook_pipeline_jobs WHERE id = ?", (job_id,)).fetchone()
        return row is None or row["status"] == "cancelled"

    def _update_job(self, job_id: str, **fields: Any) -> None:
        if not fields:
            return
        cols: list[str] = []
        vals: list[Any] = []
        for k, v in fields.items():
            if k == "unit_statuses":
                cols.append("unit_statuses_json = ?")
                vals.append(json.dumps(v, ensure_ascii=False))
            else:
                cols.append(f"{k} = ?")
                vals.append(v)
        cols.append("updated_at = datetime('now')")
        vals.append(job_id)
        with self._db.connect() as conn:
            conn.execute(f"UPDATE textbook_pipeline_jobs SET {', '.join(cols)} WHERE id = ?", vals)

    async def _pace(self) -> None:
        if self._pace_seconds > 0:
            await asyncio.sleep(self._pace_seconds)

    async def _run_with_retry(self, fn: Callable[[], Awaitable[Any]], *, job_id: str, attempts: int = 2) -> Any:
        last_exc: Exception | None = None
        for idx in range(attempts):
            if self._is_cancelled(job_id):
                raise asyncio.CancelledError()
            try:
                return await fn()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                last_exc = exc
                if idx + 1 < attempts:
                    logger.warning("流水线步骤第 %s 次尝试失败，将重试: %s", idx + 1, exc)
                    await asyncio.sleep(min(2.0, max(0.2, self._pace_seconds * 2)))
        assert last_exc is not None
        raise last_exc

    def _claim_next_queued_job(self) -> dict[str, Any] | None:
        """原子抢占下一条排队中的任务并置为 running，防止并发 worker 重复拉取同一教材。"""
        with self._db.connect() as conn:
            row = conn.execute(
                """
                SELECT * FROM textbook_pipeline_jobs
                WHERE status = 'queued'
                ORDER BY created_at ASC, rowid ASC
                LIMIT 1
                """
            ).fetchone()
            if row is None:
                return None
            cur = conn.execute(
                """
                UPDATE textbook_pipeline_jobs
                SET status = 'running',
                    current_step = '准备教材目录与章节信息...',
                    updated_at = datetime('now')
                WHERE id = ? AND status = 'queued'
                """,
                (row["id"],),
            )
            if (cur.rowcount or 0) <= 0:
                return None
            return dict(row)

    async def _worker_loop(self) -> None:
        """多书并发调度循环：并发度 >= 2 时最多同时推进 2 本教材（共享全局单元并发槽位，消除单书尾延迟）。"""
        try:
            while True:
                done_tasks = {t for t in self._active_book_tasks if t.done()}
                for dt in done_tasks:
                    self._active_book_tasks.discard(dt)
                    try:
                        dt.result()
                    except asyncio.CancelledError:
                        pass
                    except Exception:
                        logger.exception("单本教材并发任务异常")

                max_books = 1 if self.get_concurrency() <= 1 else min(2, self.get_concurrency())
                spawned = False
                while len(self._active_book_tasks) < max_books:
                    job = self._claim_next_queued_job()
                    if job is None:
                        break
                    t = asyncio.create_task(self._execute_job(job), name=f"le-pipe-{job['textbook_id']}")
                    self._active_book_tasks.add(t)
                    spawned = True

                if not self._active_book_tasks:
                    return
                if spawned and len(self._active_book_tasks) < max_books:
                    continue
                await asyncio.wait(self._active_book_tasks, return_when=asyncio.FIRST_COMPLETED)
        except asyncio.CancelledError:
            for t in list(self._active_book_tasks):
                if not t.done():
                    t.cancel()
            raise
        except Exception:
            logger.exception("教材自动流水线后台 worker 异常退出")

    @staticmethod
    def _format_active_step(concurrency: int, unit_statuses: list[dict[str, Any]], fallback: str) -> str:
        running = [u for u in unit_statuses if u.get("status") == "running"]
        if not running:
            return fallback
        parts = [f"《{u['title']}》({u.get('step') or '处理中'})" for u in running[:3]]
        suffix = f" 等 {len(running)} 单元" if len(running) > 3 else ""
        tag = f"⚡ {concurrency}并发：" if concurrency > 1 else ""
        return f"{tag}{'、'.join(parts)}{suffix}"

    async def _execute_job(self, job: dict[str, Any]) -> None:
        job_id = job["id"]
        textbook_id = job["textbook_id"]
        student_id = self._resolve_student_id(job["student_id"])
        mode = job["mode"]
        force_toc = job.get("stage") == "force_toc"
        trigger_reason = job.get("trigger_reason") or "manual"
        is_sync_diff = trigger_reason == "book_update" or job.get("stage") == "sync_diff"

        if self._is_cancelled(job_id):
            self._finish_cancelled(job_id, 0, 0, [])
            return

        self._update_job(job_id, status="running", stage="toc", current_step="准备教材目录与章节信息...")

        try:
            book = self._textbooks.get_textbook(textbook_id)
        except KeyError:
            self._update_job(
                job_id,
                status="cancelled",
                stage="done",
                current_step="教材已被删除，任务终止",
            )
            with self._db.connect() as conn:
                conn.execute("UPDATE textbook_pipeline_jobs SET finished_at = datetime('now') WHERE id = ?", (job_id,))
            return

        toc_warning = ""
        # Step 1：自动目录质检（无书签 / 印刷粗糙书签 / 仅有大单元缺小节）或显式重识时，自动执行 AI 视觉单元+小节目录识别
        auto_toc_needed, auto_toc_reason = self._textbooks.needs_auto_toc_upgrade(book, book.get("chapters") or [])
        need_ai_toc = force_toc or (auto_toc_needed and trigger_reason not in ("toc_ai", "toc_manual"))
        if need_ai_toc:
            if self._is_cancelled(job_id):
                self._finish_cancelled(job_id, 0, 0, [])
                return
            reason_suffix = f"（{auto_toc_reason}）" if auto_toc_reason else ""
            self._update_job(
                job_id,
                stage="toc",
                current_step=f"第 1 步：AI 正在自动识别全书章+节目录{reason_suffix}...",
            )
            try:
                book = await self._run_with_retry(
                    lambda: self._textbooks.extract_toc_with_ai(textbook_id),
                    job_id=job_id,
                    attempts=2,
                )
                await self._pace()
            except asyncio.CancelledError:
                self._finish_cancelled(job_id, 0, 0, [])
                return
            except Exception as exc:
                toc_warning = f"AI 目录识别未成功（已沿用现有页段目录继续处理）：{exc}"
                logger.warning("教材 %s 自动目录识别失败，沿用现有目录继续: %s", textbook_id, exc)
                book = self._textbooks.get_textbook(textbook_id)

        # 覆盖全书所有章节（含全部章/一级单元与所有节/小节），分两波并发：第 1 波先处理章（缓存整书页码），第 2 波并发处理全部小节（零重复 OCR/解析）
        units = list(book.get("chapters") or [])
        if not units:
            self._update_job(
                job_id,
                status="failed",
                stage="done",
                current_step="未检测到任何教材单元目录，无法继续生成",
                error_message=toc_warning or "教材目录为空",
            )
            with self._db.connect() as conn:
                conn.execute("UPDATE textbook_pipeline_jobs SET finished_at = datetime('now') WHERE id = ?", (job_id,))
            return

        unit_statuses: list[dict[str, Any]] = [
            {
                "id": u["id"],
                "level": u.get("level") or "unit",
                "title": u["title"],
                "start_page": u["start_page"],
                "end_page": u["end_page"],
                "status": "pending",
                "step": "等待处理",
                "error": "",
            }
            for u in units
        ]
        conc_now = self.get_concurrency()
        mode_desc = "教材更新智能增删差异同步" if is_sync_diff else "全书章+节并发增补（页码解析 → 知识点 & 难点并行）"
        self._update_job(
            job_id,
            stage="unit_pipeline",
            total_units=len(units),
            completed_units=0,
            failed_units=0,
            unit_statuses=unit_statuses,
            error_message=toc_warning,
            current_step=f"共 {len(units)} 个章节（含小节），启动 {conc_now} 并发执行{mode_desc}...",
        )

        completed = 0
        failed = 0
        failure_notes: list[str] = [toc_warning] if toc_warning else []
        force_unit = mode == "force"
        state_lock = asyncio.Lock()

        async def _sync_progress(active_uid: str = "", active_title: str = "", fallback_msg: str = "") -> None:
            async with state_lock:
                cur_conc = self.get_concurrency()
                step_txt = self._format_active_step(cur_conc, unit_statuses, fallback_msg or "处理中...")
                self._update_job(
                    job_id,
                    completed_units=completed,
                    failed_units=failed,
                    current_unit_id=active_uid,
                    current_unit_title=active_title,
                    current_step=step_txt,
                    unit_statuses=unit_statuses,
                    error_message="；".join(failure_notes)[:1000],
                )

        async def _process_one_unit(idx: int, u: dict[str, Any]) -> None:
            nonlocal completed, failed
            if self._is_cancelled(job_id):
                return

            uid = u["id"]
            utitle = u["title"]
            prefix = f"第 {idx + 1}/{len(units)} 项《{utitle}》"
            # 防止运行中途删除学生档案导致外键失败与白耗 Token：每章动态校验有效学生 ID
            eff_sid = self._resolve_student_id(student_id)

            has_parsed = u.get("parse_status") == "parsed"
            kg_existing = self._knowledge.get_guide(eff_sid, uid, auto_clone=True)
            bt_existing = self._breakthrough.get_guide(eff_sid, uid, auto_clone=True)
            has_kg = kg_existing is not None
            has_bt = bt_existing is not None

            if not force_unit and not is_sync_diff and has_parsed and has_kg and has_bt:
                async with state_lock:
                    unit_statuses[idx]["status"] = "skipped"
                    unit_statuses[idx]["step"] = "已有缓存，跳过"
                    completed += 1
                await _sync_progress(uid, utitle, f"{prefix}：已有完整缓存，自动跳过")
                return

            if is_sync_diff and not force_unit and has_parsed and has_kg and has_bt:
                # 教材更新差异同步：若章节正文指纹未变且讲义指纹一致，直接零 Token 跳过
                ch_hash = str(u.get("content_hash") or "").strip()
                kg_hash = str((kg_existing or {}).get("source_hash") or "").strip()
                bt_hash = str((bt_existing or {}).get("source_hash") or "").strip()
                if ch_hash and kg_hash == ch_hash and bt_hash == ch_hash:
                    async with state_lock:
                        unit_statuses[idx]["status"] = "skipped"
                        unit_statuses[idx]["step"] = "原文无变化，跳过"
                        completed += 1
                    await _sync_progress(uid, utitle, f"{prefix}：教材原文未变化，零 Token 跳过")
                    return

            async with self._unit_limiter:
                if self._is_cancelled(job_id):
                    return

                async with state_lock:
                    unit_statuses[idx]["status"] = "running"
                    unit_statuses[idx]["step"] = "准备中"

                try:
                    # 1) 工作线程解析 PDF + 并发视觉识图（子节自动命中父章已缓存的 parsed_pages，零重复 OCR）
                    if force_unit or not has_parsed:
                        async with state_lock:
                            unit_statuses[idx]["step"] = f"解析P{u['start_page']}-{u['end_page']}"
                        await _sync_progress(uid, utitle, f"{prefix}：正在解析教材原文...")
                        vlm_conc = max(2, min(self.get_concurrency(), 6))
                        await self._run_with_retry(
                            lambda ch_id=uid, f_flag=force_unit, vc=vlm_conc: self._textbooks.parse_chapter_on_demand(
                                ch_id, force=f_flag, vlm_concurrency=vc
                            ),
                            job_id=job_id,
                            attempts=2,
                        )

                    if self._is_cancelled(job_id):
                        return

                    # 2) 并行生成或差异同步该章/节的「知识点梳理」与「难点提高」
                    eff_sid = self._resolve_student_id(student_id)
                    guide_tasks: list[tuple[str, Awaitable[Any]]] = []
                    if is_sync_diff and not force_unit and has_kg:
                        guide_tasks.append(
                            (
                                "知识点差异同步",
                                self._run_with_retry(
                                    lambda ch_id=uid, sid=eff_sid: self._knowledge.sync_guide_diff(
                                        student_id=sid,
                                        chapter_id=ch_id,
                                    ),
                                    job_id=job_id,
                                    attempts=2,
                                ),
                            )
                        )
                    elif force_unit or not has_kg:
                        guide_tasks.append(
                            (
                                "知识点梳理",
                                self._run_with_retry(
                                    lambda ch_id=uid, f_flag=force_unit, sid=eff_sid: self._knowledge.generate_guide(
                                        student_id=sid,
                                        chapter_id=ch_id,
                                        force=f_flag,
                                    ),
                                    job_id=job_id,
                                    attempts=2,
                                ),
                            )
                        )

                    if is_sync_diff and not force_unit and has_bt:
                        guide_tasks.append(
                            (
                                "难点差异同步",
                                self._run_with_retry(
                                    lambda ch_id=uid, sid=eff_sid: self._breakthrough.sync_guide_diff(
                                        student_id=sid,
                                        chapter_id=ch_id,
                                    ),
                                    job_id=job_id,
                                    attempts=2,
                                ),
                            )
                        )
                    elif force_unit or not has_bt:
                        guide_tasks.append(
                            (
                                "难点提高",
                                self._run_with_retry(
                                    lambda ch_id=uid, f_flag=force_unit, sid=eff_sid: self._breakthrough.generate_guide(
                                        student_id=sid,
                                        chapter_id=ch_id,
                                        target_weak_points=True,
                                        force=f_flag,
                                    ),
                                    job_id=job_id,
                                    attempts=2,
                                ),
                            )
                        )

                    if guide_tasks:
                        step_label = "并行处理知识点+难点" if len(guide_tasks) == 2 else f"执行{guide_tasks[0][0]}"
                        async with state_lock:
                            unit_statuses[idx]["step"] = step_label
                        await _sync_progress(uid, utitle, f"{prefix}：正在{step_label}...")
                        results = await asyncio.gather(*(coro for _, coro in guide_tasks), return_exceptions=True)
                        errs: list[str] = []
                        for (gname, _), res in zip(guide_tasks, results):
                            if isinstance(res, asyncio.CancelledError):
                                raise res
                            if isinstance(res, Exception):
                                errs.append(f"{gname}失败: {res}")
                        if errs:
                            raise RuntimeError("；".join(errs))
                        await self._pace()

                    async with state_lock:
                        unit_statuses[idx]["status"] = "done"
                        unit_statuses[idx]["step"] = "已完成"
                        unit_statuses[idx]["error"] = ""
                        completed += 1
                    await _sync_progress(uid, utitle, f"{prefix}：解析、知识点与难点已全部就绪")
                except asyncio.CancelledError:
                    return
                except Exception as exc:
                    err_txt = str(exc)[:260]
                    logger.warning("流水线章节 %s 处理失败，跳过继续后续章节: %s", uid, exc)
                    async with state_lock:
                        unit_statuses[idx]["status"] = "failed"
                        unit_statuses[idx]["step"] = "失败"
                        unit_statuses[idx]["error"] = err_txt
                        failed += 1
                        failure_notes.append(f"《{utitle}》失败: {err_txt}")
                    await _sync_progress(uid, utitle, f"{prefix} 处理失败，已跳过并继续其余章节...")

        # 第 1 波：先并发处理所有章（一级单元），将全书页码解析结果写入 parsed_pages 缓存
        wave1 = [(idx, u) for idx, u in enumerate(units) if (u.get("level") or "unit") == "unit"]
        wave2 = [(idx, u) for idx, u in enumerate(units) if (u.get("level") or "unit") != "unit"]
        if wave1:
            await asyncio.gather(*(_process_one_unit(idx, u) for idx, u in wave1))
        # 第 2 波：并发处理全部节/小节（复用已缓存页码，直接零重复 OCR 生成每节知识点与难点）
        if wave2 and not self._is_cancelled(job_id):
            await asyncio.gather(*(_process_one_unit(idx, u) for idx, u in wave2))

        # 汇总最终状态
        if self._is_cancelled(job_id):
            self._finish_cancelled(job_id, completed, len(units), unit_statuses)
            return

        if failed == 0:
            final_status = "completed"
            final_step = f"全书自动处理完成（共 {len(units)} 个章节/小节：目录 + 解析 + 知识点 + 难点）"
        elif completed > 0:
            final_status = "partial_failed"
            final_step = f"部分完成（成功 {completed}/{len(units)}，失败 {failed}，可点「重试失败项」）"
        else:
            final_status = "failed"
            final_step = f"全部 {len(units)} 个章节处理失败，请检查 AI 配置后重试"

        self._update_job(
            job_id,
            status=final_status,
            stage="done",
            completed_units=completed,
            failed_units=failed,
            current_unit_id="",
            current_unit_title="",
            current_step=final_step,
            unit_statuses=unit_statuses,
            error_message="；".join(failure_notes)[:1000],
        )
        with self._db.connect() as conn:
            conn.execute("UPDATE textbook_pipeline_jobs SET finished_at = datetime('now') WHERE id = ?", (job_id,))
            if failed == 0:
                conn.execute("UPDATE textbooks SET pending_diff_sync = 0 WHERE id = ?", (textbook_id,))
                conn.execute(
                    """
                    UPDATE textbook_pipeline_jobs
                    SET status = 'cancelled',
                        current_step = '已被最新成功任务替代（自动归档）',
                        error_message = '',
                        updated_at = datetime('now'),
                        finished_at = COALESCE(finished_at, datetime('now'))
                    WHERE textbook_id = ? AND id != ? AND status IN ('failed', 'partial_failed', 'interrupted')
                    """,
                    (textbook_id, job_id),
                )

    def _finish_cancelled(
        self,
        job_id: str,
        completed: int,
        total: int,
        unit_statuses: list[dict[str, Any]],
    ) -> None:
        self._cancelled_jobs.discard(job_id)
        for item in unit_statuses:
            if item.get("status") == "running":
                item["status"] = "cancelled"
                item["step"] = "已取消"
        self._update_job(
            job_id,
            status="cancelled",
            stage="done",
            completed_units=completed,
            current_unit_id="",
            current_unit_title="",
            current_step=f"任务已取消（已完成 {completed}/{total} 单元，可随时继续补跑）",
            unit_statuses=unit_statuses,
        )
        with self._db.connect() as conn:
            conn.execute("UPDATE textbook_pipeline_jobs SET finished_at = datetime('now') WHERE id = ?", (job_id,))
