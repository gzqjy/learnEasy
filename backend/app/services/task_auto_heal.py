"""后台任务异常自动修复服务（书本流水线失败/中断续跑 + 组卷失败重跑 + 异常插图视觉修复）。

内置防死循环与省流护栏：
1. 启动后延迟自动巡检，之后按周期（默认 5 分钟）静默扫描；
2. 单实体最多自动重试 3 次，采用指数退避（2 分钟 -> 10 分钟 -> 30 分钟），超限自动转人工待处理；
3. 每次巡检对插图视觉修复限流（默认最多 3 份），避免触发 AI 限流；
4. 实体一旦恢复正常（自动或手动修复），自动清零其重试计数；
5. 支持在任务中心一键开启/关闭，或点击「立即巡检修复」。
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from typing import Any

from app.core.database import DatabaseManager

logger = logging.getLogger(__name__)

_CONFIG_KEY = "task_auto_heal_config"
_LEDGER_KEY = "task_auto_heal_ledger"
_BACKOFF_SECONDS = (120.0, 600.0, 1800.0)


class TaskAutoHealService:
    def __init__(
        self,
        db: DatabaseManager,
        *,
        tasks: Any,
        pipeline: Any,
        students: Any,
        exams: Any,
        knowledge: Any,
        breakthrough: Any,
    ) -> None:
        self._db = db
        self._tasks = tasks
        self._pipeline = pipeline
        self._students = students
        self._exams = exams
        self._knowledge = knowledge
        self._breakthrough = breakthrough

        self._bg_task: asyncio.Task[None] | None = None
        self._sweep_lock = asyncio.Lock()
        self._sweep_in_progress = False
        self._last_run_ts: float = 0.0
        self._last_summary: str = ""
        self._healed_total: int = 0
        self._recent_actions: list[dict[str, Any]] = []

    # ---------- 持久化配置与重试账本 ----------

    def get_config(self) -> dict[str, Any]:
        self._db.run_migrations()
        default = {
            "enabled": True,
            "interval_seconds": 300,
            "max_retries": 3,
            "max_figures_per_sweep": 3,
        }
        with self._db.connect() as conn:
            row = conn.execute("SELECT value_json FROM app_settings WHERE key = ?", (_CONFIG_KEY,)).fetchone()
        if row is None:
            return default
        try:
            raw = json.loads(row["value_json"] or "{}")
            if isinstance(raw, dict):
                return {
                    "enabled": bool(raw.get("enabled", True)),
                    "interval_seconds": max(30, min(3600, int(raw.get("interval_seconds") or 300))),
                    "max_retries": max(1, min(10, int(raw.get("max_retries") or 3))),
                    "max_figures_per_sweep": max(1, min(10, int(raw.get("max_figures_per_sweep") or 3))),
                }
        except Exception:
            pass
        return default

    def update_config(
        self,
        *,
        enabled: bool | None = None,
        interval_seconds: int | None = None,
        max_retries: int | None = None,
        max_figures_per_sweep: int | None = None,
    ) -> dict[str, Any]:
        cfg = self.get_config()
        if enabled is not None:
            cfg["enabled"] = bool(enabled)
        if interval_seconds is not None:
            cfg["interval_seconds"] = max(30, min(3600, int(interval_seconds)))
        if max_retries is not None:
            cfg["max_retries"] = max(1, min(10, int(max_retries)))
        if max_figures_per_sweep is not None:
            cfg["max_figures_per_sweep"] = max(1, min(10, int(max_figures_per_sweep)))
        with self._db.connect() as conn:
            conn.execute(
                """
                INSERT INTO app_settings (key, value_json, updated_at)
                VALUES (?, ?, datetime('now'))
                ON CONFLICT(key) DO UPDATE SET value_json = excluded.value_json, updated_at = datetime('now')
                """,
                (_CONFIG_KEY, json.dumps(cfg, ensure_ascii=False)),
            )
        return cfg

    def _load_ledger(self) -> dict[str, dict[str, Any]]:
        self._db.run_migrations()
        with self._db.connect() as conn:
            row = conn.execute("SELECT value_json FROM app_settings WHERE key = ?", (_LEDGER_KEY,)).fetchone()
        if row is None:
            return {}
        try:
            parsed = json.loads(row["value_json"] or "{}")
            if isinstance(parsed, dict):
                return {str(k): dict(v) for k, v in parsed.items() if isinstance(v, dict)}
        except Exception:
            pass
        return {}

    def _save_ledger(self, ledger: dict[str, dict[str, Any]]) -> None:
        with self._db.connect() as conn:
            conn.execute(
                """
                INSERT INTO app_settings (key, value_json, updated_at)
                VALUES (?, ?, datetime('now'))
                ON CONFLICT(key) DO UPDATE SET value_json = excluded.value_json, updated_at = datetime('now')
                """,
                (_LEDGER_KEY, json.dumps(ledger, ensure_ascii=False)),
            )

    def _push_action(self, *, kind: str, title: str, outcome: str, detail: str = "") -> None:
        self._recent_actions.insert(
            0,
            {
                "ts": time.time(),
                "kind": kind,
                "title": title,
                "outcome": outcome,
                "detail": detail,
            },
        )
        if len(self._recent_actions) > 10:
            self._recent_actions = self._recent_actions[:10]

    def get_status(self) -> dict[str, Any]:
        cfg = self.get_config()
        ledger = self._load_ledger()
        max_r = int(cfg["max_retries"])
        exhausted = [
            {
                "key": k,
                "title": str(v.get("entity_title") or k),
                "attempts": int(v.get("attempts") or 0),
                "last_error": str(v.get("last_error") or ""),
            }
            for k, v in ledger.items()
            if bool(v.get("exhausted")) or int(v.get("attempts") or 0) >= max_r
        ]
        return {
            **cfg,
            "loop_active": self._bg_task is not None and not self._bg_task.done(),
            "sweep_in_progress": self._sweep_in_progress,
            "last_run_ts": self._last_run_ts,
            "last_summary": self._last_summary,
            "healed_total": self._healed_total,
            "exhausted_count": len(exhausted),
            "exhausted_items": exhausted[:10],
            "recent_actions": list(self._recent_actions[:8]),
        }

    # ---------- 后台生命周期 ----------

    def start(self, *, initial_delay_seconds: float = 35.0) -> None:
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        if self._bg_task is not None and not self._bg_task.done():
            return

        async def _loop() -> None:
            try:
                if initial_delay_seconds > 0:
                    await asyncio.sleep(initial_delay_seconds)
                while True:
                    cfg = self.get_config()
                    if cfg["enabled"]:
                        try:
                            await self.run_once(force=False)
                        except asyncio.CancelledError:
                            raise
                        except Exception as exc:
                            logger.warning("任务异常自动修复巡检异常: %s", exc)
                    await asyncio.sleep(float(self.get_config()["interval_seconds"]))
            except asyncio.CancelledError:
                return

        self._bg_task = loop.create_task(_loop(), name="learneasy-task-auto-heal")

    async def shutdown(self) -> None:
        if self._bg_task is not None and not self._bg_task.done():
            self._bg_task.cancel()
            try:
                await self._bg_task
            except asyncio.CancelledError:
                pass
        self._bg_task = None

    # ---------- 单次巡检与自愈逻辑 ----------

    def _is_eligible(
        self,
        ledger: dict[str, dict[str, Any]],
        key: str,
        *,
        now: float,
        max_retries: int,
        force: bool,
        reset_exhausted: bool,
    ) -> bool:
        rec = ledger.get(key)
        if not rec:
            return True
        if reset_exhausted and (bool(rec.get("exhausted")) or int(rec.get("attempts") or 0) >= max_retries):
            ledger.pop(key, None)
            return True
        if bool(rec.get("exhausted")) or int(rec.get("attempts") or 0) >= max_retries:
            return False
        if not force and now < float(rec.get("next_retry_ts") or 0.0):
            return False
        return True

    def _record_attempt(
        self,
        ledger: dict[str, dict[str, Any]],
        key: str,
        *,
        title: str,
        now: float,
        max_retries: int,
        error: str = "",
        status: str = "retried",
    ) -> dict[str, Any]:
        prev = ledger.get(key) or {}
        attempts = int(prev.get("attempts") or 0) + 1
        backoff = _BACKOFF_SECONDS[min(attempts - 1, len(_BACKOFF_SECONDS) - 1)]
        exhausted = attempts >= max_retries
        rec = {
            "attempts": attempts,
            "last_attempt_ts": now,
            "next_retry_ts": now + backoff,
            "last_error": error[:300],
            "last_status": status,
            "entity_title": title,
            "exhausted": exhausted,
        }
        ledger[key] = rec
        return rec

    async def run_once(self, *, force: bool = False, reset_exhausted: bool = False) -> dict[str, Any]:
        """执行一次全量任务异常巡检与自动修复。"""
        if self._sweep_lock.locked():
            return {"skipped": True, "reason": "巡检正在执行中", "status": self.get_status()}

        async with self._sweep_lock:
            self._sweep_in_progress = True
            now = time.time()
            cfg = self.get_config()
            max_retries = int(cfg["max_retries"])
            max_figs = int(cfg["max_figures_per_sweep"])
            ledger = self._load_ledger()

            books_triggered = 0
            exams_retried = 0
            figures_repaired = 0
            figures_attempted = 0
            skipped_exhausted = 0
            skipped_backoff = 0
            errors: list[str] = []

            try:
                ov = self._tasks.get_two_dimension_overview()
                bookshelf_groups = ov.get("bookshelf_groups") or []
                exam_groups = ov.get("exam_groups") or []

                # 1) 书本流水线异常自动重试 / 中断续跑
                for bg in bookshelf_groups:
                    tb_id = str(bg.get("entity_id") or "")
                    title = str(bg.get("entity_title") or tb_id)
                    latest = bg.get("latest")
                    key = f"book:{tb_id}"
                    if not tb_id or not bg.get("book_exists") or not latest:
                        continue
                    st = str(latest.get("status") or "")
                    if st == "completed":
                        if key in ledger:
                            ledger.pop(key, None)
                            self._healed_total += 1
                        continue
                    if st not in ("failed", "partial_failed", "interrupted"):
                        continue
                    if not self._is_eligible(
                        ledger, key, now=now, max_retries=max_retries, force=force, reset_exhausted=reset_exhausted
                    ):
                        rec = ledger.get(key) or {}
                        if rec.get("exhausted") or int(rec.get("attempts") or 0) >= max_retries:
                            skipped_exhausted += 1
                        else:
                            skipped_backoff += 1
                        continue

                    mode = "retry_failed" if st in ("failed", "partial_failed") else "incremental"
                    stu_id = str(latest.get("student_id") or "") or None
                    try:
                        self._pipeline.enqueue(
                            tb_id,
                            student_id=stu_id,
                            trigger_reason="auto_heal",
                            mode=mode,
                        )
                        self._record_attempt(
                            ledger, key, title=title, now=now, max_retries=max_retries, status="enqueued"
                        )
                        books_triggered += 1
                        self._push_action(
                            kind="book",
                            title=title,
                            outcome="enqueued",
                            detail="已自动重新加入后台补跑队列",
                        )
                    except Exception as exc:
                        self._record_attempt(
                            ledger, key, title=title, now=now, max_retries=max_retries, error=str(exc), status="failed"
                        )
                        errors.append(f"书本《{title}》: {exc}")
                        self._push_action(kind="book", title=title, outcome="failed", detail=str(exc)[:120])

                # 2) 组卷生成异常自动重试
                for eg in exam_groups:
                    eid = str(eg.get("entity_id") or "")
                    title = str(eg.get("entity_title") or eid)
                    latest = eg.get("latest")
                    key = f"exam_gen:{eid}"
                    if not eid or not latest:
                        continue
                    st = str(latest.get("status") or "")
                    if st == "completed" or eg.get("exam_exists"):
                        if key in ledger:
                            ledger.pop(key, None)
                            self._healed_total += 1
                        continue
                    if st not in ("failed", "interrupted"):
                        continue
                    if not self._is_eligible(
                        ledger, key, now=now, max_retries=max_retries, force=force, reset_exhausted=reset_exhausted
                    ):
                        rec = ledger.get(key) or {}
                        if rec.get("exhausted") or int(rec.get("attempts") or 0) >= max_retries:
                            skipped_exhausted += 1
                        else:
                            skipped_backoff += 1
                        continue

                    payload = latest.get("payload") if isinstance(latest.get("payload"), dict) else {}
                    tb_id = str(payload.get("textbook_id") or latest.get("textbook_id") or "")
                    if not tb_id:
                        self._record_attempt(
                            ledger,
                            key,
                            title=title,
                            now=now,
                            max_retries=max_retries,
                            error="缺少教材 ID，无法自动重出试卷",
                            status="failed",
                        )
                        continue
                    stu_id = str(payload.get("student_id") or latest.get("student_id") or "")
                    if not stu_id:
                        stu_id = self._students.ensure_default_student()["id"]
                    try:
                        await self._exams.generate_exam(
                            student_id=stu_id,
                            textbook_id=tb_id,
                            exam_type=str(payload.get("exam_type") or "unit"),
                            chapter_ids=payload.get("chapter_ids") if isinstance(payload.get("chapter_ids"), list) else None,
                            title=str(payload.get("title") or title),
                            difficulty=str(payload.get("difficulty") or "balanced"),
                            question_count=payload.get("question_count"),
                            weak_point_weighted=bool(payload.get("weak_point_weighted", True)),
                            qr_mode=payload.get("qr_mode"),
                            trigger_reason="auto_heal",
                            reuse_entity_id=eid,
                        )
                        ledger.pop(key, None)
                        exams_retried += 1
                        self._healed_total += 1
                        self._push_action(kind="exam", title=title, outcome="healed", detail="失败/中断试卷已自动重新生成")
                    except Exception as exc:
                        self._record_attempt(
                            ledger, key, title=title, now=now, max_retries=max_retries, error=str(exc), status="failed"
                        )
                        errors.append(f"试卷《{title}》: {exc}")
                        self._push_action(kind="exam", title=title, outcome="failed", detail=str(exc)[:120])

                # 3) 插图异常自动视觉修复（含试卷插图 + 书本知识点/难点插图，每次巡检限流防过载）
                fig_candidates: list[tuple[str, str, str]] = []
                for eg in exam_groups:
                    eid = str(eg.get("entity_id") or "")
                    key = f"fig:exam:{eid}"
                    if not eg.get("exam_exists"):
                        continue
                    if not eg.get("has_figure_issues"):
                        if key in ledger:
                            ledger.pop(key, None)
                            self._healed_total += 1
                        continue
                    fig_candidates.append(("exam", eid, str(eg.get("entity_title") or eid)))

                for bg in bookshelf_groups:
                    if not bg.get("book_exists"):
                        continue
                    for fg in bg.get("figure_guides") or []:
                        etype = str(fg.get("entity_type") or "")
                        gid = str(fg.get("entity_id") or "")
                        key = f"fig:{etype}:{gid}"
                        if not fg.get("has_report_issues"):
                            if key in ledger:
                                ledger.pop(key, None)
                                self._healed_total += 1
                            continue
                        fig_candidates.append((etype, gid, str(fg.get("entity_title") or gid)))

                for etype, eid, title in fig_candidates:
                    if figures_attempted >= max_figs:
                        break
                    key = f"fig:{etype}:{eid}"
                    if not self._is_eligible(
                        ledger, key, now=now, max_retries=max_retries, force=force, reset_exhausted=reset_exhausted
                    ):
                        rec = ledger.get(key) or {}
                        if rec.get("exhausted") or int(rec.get("attempts") or 0) >= max_retries:
                            skipped_exhausted += 1
                        else:
                            skipped_backoff += 1
                        continue
                    figures_attempted += 1
                    try:
                        if etype == "exam":
                            res = await self._exams.repair_missing_figures(eid, trigger_reason="auto_heal")
                        elif etype == "knowledge_guide":
                            res = await self._knowledge.repair_figures(eid, trigger_reason="auto_heal")
                        elif etype == "breakthrough_guide":
                            res = await self._breakthrough.repair_figures(eid, trigger_reason="auto_heal")
                        else:
                            continue
                        rep = res.get("report") if isinstance(res.get("report"), dict) else {}
                        rem = int(rep.get("remaining_issue_count") or 0)
                        repaired_cnt = int(res.get("repaired_count") or 0)
                        if rem == 0:
                            ledger.pop(key, None)
                            figures_repaired += 1
                            self._healed_total += 1
                            self._push_action(
                                kind="figure",
                                title=title,
                                outcome="healed",
                                detail=f"插图异常已自动修复（修正 {repaired_cnt} 图）",
                            )
                        else:
                            self._record_attempt(
                                ledger,
                                key,
                                title=title,
                                now=now,
                                max_retries=max_retries,
                                error=f"自动修复后仍有 {rem} 处待复核",
                                status="partial",
                            )
                            self._push_action(
                                kind="figure",
                                title=title,
                                outcome="partial",
                                detail=f"已尝试自动修复，仍余 {rem} 处待复核",
                            )
                    except Exception as exc:
                        self._record_attempt(
                            ledger, key, title=title, now=now, max_retries=max_retries, error=str(exc), status="failed"
                        )
                        errors.append(f"插图《{title}》: {exc}")
                        self._push_action(kind="figure", title=title, outcome="failed", detail=str(exc)[:120])

                self._save_ledger(ledger)
                self._last_run_ts = time.time()
                parts: list[str] = []
                if books_triggered:
                    parts.append(f"书本续跑 {books_triggered} 本")
                if exams_retried:
                    parts.append(f"试卷重出 {exams_retried} 份")
                if figures_repaired:
                    parts.append(f"插图自愈 {figures_repaired} 项")
                elif figures_attempted:
                    parts.append(f"尝试修复插图 {figures_attempted} 项")
                if not parts:
                    self._last_summary = (
                        f"巡检完成：无可自动重试项（{skipped_exhausted} 项已达上限转人工）"
                        if skipped_exhausted > 0
                        else "巡检完成：全部任务健康，无需修复"
                    )
                else:
                    self._last_summary = "自动修复已处理：" + "、".join(parts)

                return {
                    "skipped": False,
                    "books_triggered": books_triggered,
                    "exams_retried": exams_retried,
                    "figures_attempted": figures_attempted,
                    "figures_repaired": figures_repaired,
                    "skipped_exhausted": skipped_exhausted,
                    "skipped_backoff": skipped_backoff,
                    "errors": errors,
                    "summary": self._last_summary,
                    "status": self.get_status(),
                }
            finally:
                self._sweep_in_progress = False
