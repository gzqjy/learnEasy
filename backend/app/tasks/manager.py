"""内置 SQLite 持久化复合异步任务引擎（TaskManager 与 TaskContext）。"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
import copy
import json
import logging
import sqlite3
import threading
from typing import Any
import uuid

from app.db.connection import DatabaseManager
from app.tasks.models import (
    STREAM_END_TASK_STATUSES,
    TERMINAL_TASK_STATUSES,
    TaskCancelledError,
    TaskEvent,
    TaskRecord,
    TaskStatus,
    compute_progress_percent,
)

logger = logging.getLogger(__name__)

# 保存在 checkpoint_json 中的内部保留字段名，不向业务检查点字典暴露
_INTERNAL_PAYLOAD_KEY = "_payload"
_INTERNAL_RESULT_KEY = "_result"
_INTERNAL_CHECKPOINT_KEYS: frozenset[str] = frozenset(
    {_INTERNAL_PAYLOAD_KEY, _INTERNAL_RESULT_KEY}
)
_INTERRUPTED_MESSAGE = "任务因服务重启中断，已暂停等待从检查点恢复"
_SHUTDOWN_PAUSED_MESSAGE = "服务停机暂停，可从断点续跑"
_DEFAULT_FORCE_CANCEL_DELAY_SECONDS = 1.0

TaskHandler = Callable[["TaskContext", dict[str, Any]], Awaitable[dict[str, Any]]]


def _safe_json_loads_dict(raw_text: str | None) -> dict[str, Any]:
    """容错解析 JSON 对象文本，非字典或损坏时安全回退为空字典。"""
    if not raw_text:
        return {}
    try:
        parsed = json.loads(raw_text)
    except (TypeError, ValueError):
        return {}
    if isinstance(parsed, dict):
        return parsed
    return {}


def _split_checkpoint_json(
    raw_json: str | None,
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    """将落库的 checkpoint_json 拆分为业务检查点、原始 payload 与任务结果。"""
    raw_dict = _safe_json_loads_dict(raw_json)
    raw_payload = raw_dict.get(_INTERNAL_PAYLOAD_KEY)
    raw_result = raw_dict.get(_INTERNAL_RESULT_KEY)

    payload = copy.deepcopy(raw_payload) if isinstance(raw_payload, dict) else {}
    result = copy.deepcopy(raw_result) if isinstance(raw_result, dict) else {}
    public_checkpoint = {
        key: value
        for key, value in raw_dict.items()
        if key not in _INTERNAL_CHECKPOINT_KEYS
    }
    return public_checkpoint, payload, result


def _compose_checkpoint_json(
    public_checkpoint: dict[str, Any],
    payload: dict[str, Any] | None = None,
    result: dict[str, Any] | None = None,
) -> str:
    """组装并序列化包含业务检查点与内部恢复元数据的 checkpoint_json。"""
    merged: dict[str, Any] = {
        key: value
        for key, value in public_checkpoint.items()
        if key not in _INTERNAL_CHECKPOINT_KEYS
    }
    if payload is not None:
        merged[_INTERNAL_PAYLOAD_KEY] = payload
    if result is not None:
        merged[_INTERNAL_RESULT_KEY] = result
    return json.dumps(merged, ensure_ascii=False)


def _normalize_token_usage(raw_json: str | None) -> dict[str, int]:
    """将数据库 token_usage_json 解析为规范的整型计数映射。"""
    raw_dict = _safe_json_loads_dict(raw_json)
    normalized: dict[str, int] = {}
    for key, value in raw_dict.items():
        if isinstance(value, bool):
            continue
        try:
            normalized[str(key)] = int(value)
        except (TypeError, ValueError):
            continue
    return normalized


def _merge_token_usage(
    current: dict[str, int],
    delta: dict[str, int] | None,
) -> dict[str, int]:
    """按字段累加 Token 增量，并在缺失 total_tokens 时自动汇总输入与输出计数。"""
    merged = dict(current)
    if not delta:
        return merged

    for key, value in delta.items():
        merged[str(key)] = merged.get(str(key), 0) + int(value)

    if "total_tokens" not in delta and (
        "prompt_tokens" in delta or "completion_tokens" in delta
    ):
        auto_total = int(delta.get("prompt_tokens", 0)) + int(
            delta.get("completion_tokens", 0)
        )
        merged["total_tokens"] = merged.get("total_tokens", 0) + auto_total
    return merged


def _row_to_task_record(row: sqlite3.Row) -> TaskRecord:
    """将 SQLite 查询行转换为 TaskRecord 业务模型。"""
    public_cp, _, result = _split_checkpoint_json(row["checkpoint_json"])
    token_usage = _normalize_token_usage(row["token_usage_json"])
    record = TaskRecord(
        id=str(row["id"]),
        parent_task_id=str(row["parent_task_id"])
        if row["parent_task_id"] is not None
        else None,
        task_type=str(row["task_type"]),
        target_id=str(row["target_id"] or ""),
        status=row["status"],
        stage_name=str(row["stage_name"] or ""),
        total_steps=int(row["total_steps"] or 0),
        completed_steps=int(row["completed_steps"] or 0),
        current_message=str(row["current_message"] or ""),
        checkpoint=public_cp,
        token_usage=token_usage,
        error_message=str(row["error_message"] or ""),
        created_at=str(row["created_at"] or ""),
        updated_at=str(row["updated_at"] or ""),
    )
    record._result = result
    return record


class _TaskRuntime:
    """维护单个活跃执行中任务的内存协同状态。"""

    def __init__(self, initial_progress: float = 0.0) -> None:
        self.cancel_requested: bool = False
        self.shutdown_requested: bool = False
        self.finalized: bool = False
        self.cancel_handle: asyncio.TimerHandle | None = None
        self.max_emitted_progress: float = initial_progress
        self.child_stage_indices: dict[str, int] = {}
        self.next_child_index: int = 0

    def allocate_child_index(self, child_id: str) -> int:
        """为子任务分配稳定递增的阶段序号，用于无明确步数时的单调进度映射。"""
        existing = self.child_stage_indices.get(child_id)
        if existing is not None:
            return existing
        assigned = self.next_child_index
        self.child_stage_indices[child_id] = assigned
        self.next_child_index += 1
        return assigned

    def cancel_timer(self) -> None:
        """清理尚未触发的兜底强取消定时器。"""
        if self.cancel_handle is not None:
            self.cancel_handle.cancel()
            self.cancel_handle = None


class TaskContext:
    """暴露给任务处理器（Handler）的进度上报、检查点读取、取消检测与子阶段编排上下文。"""

    def __init__(self, manager: TaskManager, task_id: str) -> None:
        self._manager = manager
        self.task_id = task_id

    def update_progress(
        self,
        completed: int,
        total: int,
        message: str,
        *,
        stage_name: str | None = None,
        checkpoint: dict[str, Any] | None = None,
        token_delta: dict[str, int] | None = None,
    ) -> None:
        """同步落库当前步骤进度、检查点与 Token 增量，并向订阅者及父任务转发实时事件。"""
        self._manager._update_task_progress(
            self.task_id,
            completed=completed,
            total=total,
            message=message,
            stage_name=stage_name,
            checkpoint=checkpoint,
            token_delta=token_delta,
        )

    def get_checkpoint(self) -> dict[str, Any]:
        """读取当前任务已持久化在 SQLite 中的业务检查点副本。"""
        return self._manager._get_task_checkpoint(self.task_id)

    def is_cancelled(self) -> bool:
        """检查当前任务是否已收到取消指令或停机指令。"""
        return self._manager._is_task_cancelled(self.task_id)

    def raise_if_cancelled(self) -> None:
        """若任务已被取消或正在停机，立即抛出 TaskCancelledError 以触发优雅中止。"""
        if self.is_cancelled():
            raise TaskCancelledError(f"任务 {self.task_id} 已收到取消或停机请求")

    async def run_child_stage(
        self,
        task_type: str,
        target_id: str,
        payload: dict[str, Any],
        stage_name: str,
    ) -> dict[str, Any]:
        """创建并等待带 parent_task_id 关联的子阶段任务完成，自动聚合 Token 与进度。"""
        self.raise_if_cancelled()
        return await self._manager._run_child_stage(
            parent_task_id=self.task_id,
            task_type=task_type,
            target_id=target_id,
            payload=payload,
            stage_name=stage_name,
        )


class TaskManager:
    """基于 SQLite background_tasks 表与进程内 asyncio 的持久化复合异步任务引擎。"""

    def __init__(
        self,
        db: DatabaseManager,
        *,
        force_cancel_delay: float = _DEFAULT_FORCE_CANCEL_DELAY_SECONDS,
    ) -> None:
        self.db = db
        self._force_cancel_delay = max(0.05, float(force_cancel_delay))
        self._lock = threading.RLock()
        self._shutting_down = False
        self._handlers: dict[str, TaskHandler] = {}
        self._active_tasks: dict[str, asyncio.Task[None]] = {}
        self._runtimes: dict[str, _TaskRuntime] = {}
        self._pending_payloads: dict[str, tuple[dict[str, Any], float]] = {}
        self._subscribers: dict[
            str, list[tuple[asyncio.AbstractEventLoop, asyncio.Queue[TaskEvent | None]]]
        ] = {}

    def register_handler(self, task_type: str, handler: TaskHandler) -> None:
        """注册指定任务类型的异步执行处理器。"""
        normalized = task_type.strip()
        if not normalized:
            raise ValueError("task_type 不能为空字符串")
        if not callable(handler):
            raise ValueError(f"任务处理器必须为可调用对象: {normalized}")
        with self._lock:
            self._handlers[normalized] = handler

    def recover_interrupted_tasks(self) -> int:
        """服务启动时将数据库中残留的 running 状态任务转为 paused，以便安全断点续跑。"""
        with self._lock:
            with self.db.connect() as conn:
                cursor = conn.execute(
                    """
                    UPDATE background_tasks
                    SET status = 'paused',
                        current_message = CASE
                            WHEN current_message = '' THEN ?
                            ELSE current_message || '（已暂停）'
                        END,
                        error_message = CASE
                            WHEN error_message = '' THEN ?
                            ELSE error_message
                        END,
                        updated_at = datetime('now')
                    WHERE status = 'running'
                    """,
                    (_INTERRUPTED_MESSAGE, _INTERRUPTED_MESSAGE),
                )
                return int(cursor.rowcount)

    def submit_task(
        self,
        task_type: str,
        target_id: str,
        payload: dict[str, Any],
        *,
        parent_task_id: str | None = None,
        stage_name: str = "",
    ) -> str:
        """持久化新建任务至 SQLite 并立即调度后台协程执行，返回任务 ID。"""
        normalized_type = task_type.strip()
        if not isinstance(payload, dict):
            raise ValueError("任务 payload 必须为字典对象")

        with self._lock:
            if self._shutting_down:
                raise RuntimeError("任务引擎正在停机，拒绝提交新任务")
            if normalized_type not in self._handlers:
                raise ValueError(f"未注册任务处理器: {normalized_type}")

            if parent_task_id is not None:
                parent_rt = self._runtimes.get(parent_task_id)
                if parent_rt is not None and (
                    parent_rt.cancel_requested or parent_rt.shutdown_requested
                ):
                    raise TaskCancelledError(
                        f"父任务 {parent_task_id} 已取消或正在停机，拒绝创建子阶段"
                    )

            payload_copy = copy.deepcopy(payload)
            checkpoint_json = _compose_checkpoint_json({}, payload=payload_copy)
            task_id = uuid.uuid4().hex

            with self.db.connect() as conn:
                if parent_task_id is not None:
                    parent_row = conn.execute(
                        "SELECT id, status FROM background_tasks WHERE id = ?",
                        (parent_task_id,),
                    ).fetchone()
                    if parent_row is None:
                        raise ValueError(f"父任务不存在，无法关联子阶段: {parent_task_id}")
                    parent_status = str(parent_row["status"])
                    if parent_status == "cancelled":
                        raise TaskCancelledError(
                            f"父任务 {parent_task_id} 已取消，拒绝创建子阶段"
                        )
                    if parent_status in TERMINAL_TASK_STATUSES:
                        raise ValueError(
                            f"父任务已处于终态（{parent_status}），无法创建子阶段: {parent_task_id}"
                        )

                conn.execute(
                    """
                    INSERT INTO background_tasks (
                        id, parent_task_id, task_type, target_id, status, stage_name,
                        total_steps, completed_steps, current_message,
                        checkpoint_json, token_usage_json, error_message
                    )
                    VALUES (?, ?, ?, ?, 'pending', ?, 0, 0, '', ?, '{}', '')
                    """,
                    (
                        task_id,
                        parent_task_id,
                        normalized_type,
                        target_id,
                        stage_name,
                        checkpoint_json,
                    ),
                )

            if parent_task_id is not None:
                parent_rt = self._runtimes.get(parent_task_id)
                if parent_rt is not None:
                    parent_rt.allocate_child_index(task_id)

            self._schedule_task(task_id, payload_copy)
            return task_id

    def resume_task(self, task_id: str) -> str:
        """从持久化的检查点与原始 payload 恢复 paused 或 failed 状态的任务继续执行。"""
        with self._lock:
            if self._shutting_down:
                raise RuntimeError("任务引擎正在停机，拒绝恢复任务")

            with self.db.connect() as conn:
                row = conn.execute(
                    "SELECT * FROM background_tasks WHERE id = ?",
                    (task_id,),
                ).fetchone()
                if row is None:
                    raise ValueError(f"任务不存在: {task_id}")

                status = str(row["status"])
                if status not in ("paused", "failed"):
                    raise ValueError(
                        f"仅允许从 paused 或 failed 状态恢复任务，当前状态为: {status}"
                    )

                task_type = str(row["task_type"])
                if task_type not in self._handlers:
                    raise ValueError(f"未注册任务处理器，无法恢复执行: {task_type}")

                existing_task = self._active_tasks.get(task_id)
                if existing_task is not None and not existing_task.done():
                    raise ValueError(f"任务 {task_id} 当前仍在运行中，无法重复恢复")

                _, payload, _ = _split_checkpoint_json(row["checkpoint_json"])

                conn.execute(
                    """
                    UPDATE background_tasks
                    SET status = 'pending',
                        error_message = '',
                        current_message = '正在从检查点恢复执行',
                        updated_at = datetime('now')
                    WHERE id = ?
                    """,
                    (task_id,),
                )
                initial_progress = compute_progress_percent(
                    "running",
                    int(row["completed_steps"] or 0),
                    int(row["total_steps"] or 0),
                )

            self._schedule_task(
                task_id,
                payload,
                initial_progress=initial_progress,
            )
            return task_id

    def cancel_task(self, task_id: str) -> bool:
        """请求取消指定任务（及活跃/孤立子任务）；终态或不存在的任务返回 False。"""
        with self._lock:
            event_to_emit: TaskEvent | None = None
            with self.db.connect() as conn:
                row = conn.execute(
                    "SELECT * FROM background_tasks WHERE id = ?",
                    (task_id,),
                ).fetchone()
                if row is None:
                    return False

                status = str(row["status"])
                if status in TERMINAL_TASK_STATUSES:
                    return False

                child_rows = conn.execute(
                    "SELECT id FROM background_tasks WHERE parent_task_id = ?",
                    (task_id,),
                ).fetchall()
                child_ids = [str(child_row["id"]) for child_row in child_rows]

                runtime = self._runtimes.get(task_id)
                if runtime is not None:
                    runtime.cancel_requested = True

                active_task = self._active_tasks.get(task_id)
                is_actively_running = active_task is not None and not active_task.done()

                if not is_actively_running:
                    self._pending_payloads.pop(task_id, None)
                    cursor = conn.execute(
                        """
                        UPDATE background_tasks
                        SET status = 'cancelled',
                            current_message = '任务已取消',
                            updated_at = datetime('now')
                        WHERE id = ? AND status NOT IN ('completed', 'failed', 'cancelled')
                        """,
                        (task_id,),
                    )
                    if cursor.rowcount == 0:
                        return False
                    if runtime is not None:
                        runtime.finalized = True
                    updated_row = conn.execute(
                        "SELECT * FROM background_tasks WHERE id = ?",
                        (task_id,),
                    ).fetchone()
                    if updated_row is not None:
                        event_to_emit = self._record_to_event(
                            _row_to_task_record(updated_row)
                        )
                        if runtime is not None:
                            event_to_emit.progress_percent = max(
                                event_to_emit.progress_percent,
                                runtime.max_emitted_progress,
                            )
                else:
                    self._schedule_force_cancel(task_id, active_task, runtime)

            if event_to_emit is not None:
                self._publish_event(event_to_emit)

            for child_id in child_ids:
                self.cancel_task(child_id)

            return True

    def get_task(self, task_id: str) -> TaskRecord | None:
        """根据任务 ID 查询最新的持久化 TaskRecord 记录。"""
        with self.db.connect() as conn:
            row = conn.execute(
                "SELECT * FROM background_tasks WHERE id = ?",
                (task_id,),
            ).fetchone()
        if row is None:
            return None
        return _row_to_task_record(row)

    def list_tasks(
        self,
        limit: int = 50,
        parent_task_id: str | None = None,
    ) -> list[TaskRecord]:
        """按创建时间倒序查询任务列表，可选按 parent_task_id 过滤子任务。"""
        if limit <= 0:
            raise ValueError("limit 必须大于 0")
        with self.db.connect() as conn:
            if parent_task_id is None:
                rows = conn.execute(
                    """
                    SELECT * FROM background_tasks
                    ORDER BY created_at DESC, rowid DESC
                    LIMIT ?
                    """,
                    (limit,),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT * FROM background_tasks
                    WHERE parent_task_id = ?
                    ORDER BY created_at DESC, rowid DESC
                    LIMIT ?
                    """,
                    (parent_task_id, limit),
                ).fetchall()
        return [_row_to_task_record(row) for row in rows]

    async def subscribe(self, task_id: str) -> AsyncIterator[TaskEvent]:
        """订阅任务实时进度 SSE 事件流，先推送当前快照，并在终态或暂停态干净结束。"""
        loop = asyncio.get_running_loop()
        queue: asyncio.Queue[TaskEvent | None] = asyncio.Queue()

        with self._lock:
            record = self.get_task(task_id)
            if record is None:
                raise ValueError(f"任务不存在: {task_id}")
            snapshot = self._record_to_event(record)
            runtime = self._runtimes.get(task_id)
            if runtime is not None and snapshot.status == "running":
                snapshot.progress_percent = max(
                    snapshot.progress_percent, runtime.max_emitted_progress
                )
            should_stream = record.status not in STREAM_END_TASK_STATUSES
            entry = (loop, queue)
            if should_stream:
                self._subscribers.setdefault(task_id, []).append(entry)
                if not self._shutting_down:
                    self._flush_pending_task_if_needed(task_id)

        try:
            yield snapshot
            if not should_stream:
                return

            while True:
                event = await queue.get()
                if event is None:
                    break
                yield event
                if event.status in STREAM_END_TASK_STATUSES:
                    break
        finally:
            if should_stream:
                with self._lock:
                    entries = self._subscribers.get(task_id)
                    if entries is not None:
                        try:
                            entries.remove(entry)
                        except ValueError:
                            pass
                        if not entries:
                            self._subscribers.pop(task_id, None)

    async def wait_for_task(self, task_id: str, timeout: float = 30.0) -> TaskRecord:
        """等待指定任务运行至结束（终态或暂停态）并返回最新 TaskRecord。"""
        if timeout <= 0:
            raise ValueError("timeout 必须大于 0")

        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout

        while True:
            with self._lock:
                if not self._shutting_down:
                    self._flush_pending_task_if_needed(task_id)
                active_task = self._active_tasks.get(task_id)

            if active_task is not None and not active_task.done():
                remaining = deadline - loop.time()
                if remaining <= 0:
                    raise TimeoutError(f"等待任务 {task_id} 超时（{timeout}s）")
                done, _ = await asyncio.wait({active_task}, timeout=remaining)
                if active_task not in done:
                    raise TimeoutError(f"等待任务 {task_id} 超时（{timeout}s）")

            record = self.get_task(task_id)
            if record is None:
                raise ValueError(f"任务不存在: {task_id}")
            if record.status in STREAM_END_TASK_STATUSES:
                return record

            remaining = deadline - loop.time()
            if remaining <= 0:
                raise TimeoutError(f"等待任务 {task_id} 超时（{timeout}s）")
            await asyncio.sleep(min(0.01, remaining))

    async def shutdown(self) -> None:
        """优雅停机：停止全部活跃与待调度任务并保留为可恢复 paused 状态，同时干净关闭 SSE 订阅。"""
        with self._lock:
            self._shutting_down = True
            pending_ids = list(self._pending_payloads.keys())
            self._pending_payloads.clear()

            active_pairs = [
                (task_id, task)
                for task_id, task in self._active_tasks.items()
                if not task.done()
            ]
            for runtime in self._runtimes.values():
                runtime.shutdown_requested = True
                runtime.cancel_timer()

        for _, task in active_pairs:
            task.cancel()

        if active_pairs:
            await asyncio.gather(
                *(task for _, task in active_pairs),
                return_exceptions=True,
            )

        with self._lock:
            for task_id in pending_ids:
                self._mark_paused_for_shutdown(task_id, None)
            for task_id, _ in active_pairs:
                runtime = self._runtimes.get(task_id)
                if runtime is None or not runtime.finalized:
                    if runtime is not None and runtime.cancel_requested:
                        self._mark_cancelled(task_id, runtime)
                    else:
                        self._mark_paused_for_shutdown(task_id, runtime)

            subscriber_snapshot = [
                (task_id, list(entries))
                for task_id, entries in self._subscribers.items()
            ]
            self._subscribers.clear()
            self._active_tasks.clear()
            self._runtimes.clear()

        for _, entries in subscriber_snapshot:
            for sub_loop, queue in entries:
                self._enqueue_item(sub_loop, queue, None)

    def _flush_pending_task_if_needed(self, task_id: str) -> None:
        """在锁内将此前无事件循环时暂存的待调度任务立即拉起执行。"""
        pending_entry = self._pending_payloads.pop(task_id, None)
        if pending_entry is not None:
            pending_payload, initial_progress = pending_entry
            self._schedule_task(
                task_id,
                pending_payload,
                initial_progress=initial_progress,
            )

    def _schedule_task(
        self,
        task_id: str,
        payload: dict[str, Any],
        *,
        initial_progress: float = 0.0,
    ) -> None:
        """在运行中的事件循环中创建后台 asyncio.Task；无可用循环时暂存待调度队列。"""
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            self._pending_payloads[task_id] = (payload, initial_progress)
            return

        runtime = _TaskRuntime(initial_progress=initial_progress)
        self._runtimes[task_id] = runtime
        task = loop.create_task(
            self._run_task(task_id, payload, runtime),
            name=f"learneasy-task-{task_id[:8]}",
        )
        self._active_tasks[task_id] = task
        task.add_done_callback(
            lambda done_task, tid=task_id, rt=runtime: self._on_task_done(
                tid, done_task, rt
            )
        )

    def _on_task_done(
        self,
        task_id: str,
        done_task: asyncio.Task[None],
        runtime: _TaskRuntime,
    ) -> None:
        """兜底清理尚未进入协程体即被取消的 Task，避免数据库中遗留 pending/running 僵尸记录。"""
        with self._lock:
            runtime.cancel_timer()
            if not runtime.finalized and done_task.cancelled():
                if runtime.cancel_requested:
                    self._mark_cancelled(task_id, runtime)
                elif runtime.shutdown_requested or self._shutting_down:
                    self._mark_paused_for_shutdown(task_id, runtime)
            if self._active_tasks.get(task_id) is done_task:
                self._active_tasks.pop(task_id, None)
            if self._runtimes.get(task_id) is runtime:
                self._runtimes.pop(task_id, None)

    def _schedule_force_cancel(
        self,
        task_id: str,
        active_task: asyncio.Task[None],
        runtime: _TaskRuntime | None,
    ) -> None:
        """经由任务所属事件循环跨线程安全地安排协同取消宽限期后的兜底强取消定时器。"""
        if runtime is None or runtime.cancel_handle is not None or active_task.done():
            return

        task_loop = active_task.get_loop()
        if task_loop.is_closed():
            return

        def _force_cancel() -> None:
            if not active_task.done():
                active_task.cancel()

        def _register_timer() -> None:
            if (
                runtime.finalized
                or runtime.cancel_handle is not None
                or active_task.done()
            ):
                return
            runtime.cancel_handle = task_loop.call_later(
                self._force_cancel_delay, _force_cancel
            )

        try:
            running_loop = asyncio.get_running_loop()
        except RuntimeError:
            running_loop = None

        if running_loop is task_loop:
            _register_timer()
        else:
            try:
                task_loop.call_soon_threadsafe(_register_timer)
            except RuntimeError:
                # 目标事件循环已关闭时静默忽略
                pass

    async def _run_task(
        self,
        task_id: str,
        payload: dict[str, Any],
        runtime: _TaskRuntime,
    ) -> None:
        """后台任务执行主协程，负责状态转换、异常兜底与资源清理。"""
        current_async_task = asyncio.current_task()
        context = TaskContext(self, task_id)

        try:
            with self._lock:
                if runtime.cancel_requested:
                    self._mark_cancelled(task_id, runtime)
                    return
                if runtime.shutdown_requested or self._shutting_down:
                    self._mark_paused_for_shutdown(task_id, runtime)
                    return
                handler = self._handlers.get(self._get_task_type_or_empty(task_id))
                if handler is None:
                    raise ValueError(f"任务 {task_id} 对应的处理器未注册")
                if not self._mark_running(task_id, runtime):
                    return

            result = await handler(context, copy.deepcopy(payload))
            if result is None:
                result = {}
            if not isinstance(result, dict):
                raise TypeError("任务处理器返回值必须为 dict[str, Any]")

            with self._lock:
                if runtime.cancel_requested:
                    self._mark_cancelled(task_id, runtime)
                    return
                if runtime.shutdown_requested or self._shutting_down:
                    self._mark_paused_for_shutdown(task_id, runtime)
                    return

            self._mark_completed(task_id, result, runtime)
        except (TaskCancelledError, asyncio.CancelledError):
            with self._lock:
                if runtime.cancel_requested:
                    self._mark_cancelled(task_id, runtime)
                elif runtime.shutdown_requested or self._shutting_down:
                    self._mark_paused_for_shutdown(task_id, runtime)
                else:
                    self._mark_cancelled(task_id, runtime)
        except Exception as exc:
            logger.exception("后台异步任务 %s 执行失败: %s", task_id, exc)
            with self._lock:
                if runtime.cancel_requested:
                    self._mark_cancelled(task_id, runtime)
                elif runtime.shutdown_requested or self._shutting_down:
                    self._mark_paused_for_shutdown(task_id, runtime)
                else:
                    self._mark_failed(task_id, exc, runtime)
        finally:
            runtime.cancel_timer()
            with self._lock:
                if self._active_tasks.get(task_id) is current_async_task:
                    self._active_tasks.pop(task_id, None)
                if self._runtimes.get(task_id) is runtime:
                    self._runtimes.pop(task_id, None)

    def _get_task_type_or_empty(self, task_id: str) -> str:
        """从数据库读取任务的 task_type 字段。"""
        with self.db.connect() as conn:
            row = conn.execute(
                "SELECT task_type FROM background_tasks WHERE id = ?",
                (task_id,),
            ).fetchone()
        return str(row["task_type"]) if row is not None else ""

    def _mark_running(self, task_id: str, runtime: _TaskRuntime) -> bool:
        """条件切换 pending 任务状态为 running 并向订阅者发送起始事件。"""
        with self._lock:
            event: TaskEvent | None = None
            with self.db.connect() as conn:
                cursor = conn.execute(
                    """
                    UPDATE background_tasks
                    SET status = 'running',
                        updated_at = datetime('now')
                    WHERE id = ? AND status = 'pending'
                    """,
                    (task_id,),
                )
                if cursor.rowcount == 0:
                    return False
                row = conn.execute(
                    "SELECT * FROM background_tasks WHERE id = ?",
                    (task_id,),
                ).fetchone()
                if row is not None:
                    record = _row_to_task_record(row)
                    event = self._record_to_event(record)
                    event.progress_percent = max(
                        event.progress_percent, runtime.max_emitted_progress
                    )
                    runtime.max_emitted_progress = event.progress_percent
            if event is not None:
                self._publish_event(event)
            return True

    def _mark_completed(
        self,
        task_id: str,
        result: dict[str, Any],
        runtime: _TaskRuntime,
    ) -> None:
        """条件将运行中任务标记为 completed，持久化结果并在锁内向父任务及订阅者推送终态。"""
        with self._lock:
            if runtime.cancel_requested:
                self._mark_cancelled(task_id, runtime)
                return
            if runtime.shutdown_requested or self._shutting_down:
                self._mark_paused_for_shutdown(task_id, runtime)
                return

            events: list[TaskEvent] = []
            with self.db.connect() as conn:
                row = conn.execute(
                    "SELECT * FROM background_tasks WHERE id = ?",
                    (task_id,),
                ).fetchone()
                if row is None:
                    return
                if str(row["status"]) not in ("pending", "running"):
                    return

                raw_cp_dict = _safe_json_loads_dict(row["checkpoint_json"])
                public_cp, payload, _ = _split_checkpoint_json(row["checkpoint_json"])
                checkpoint_json = _compose_checkpoint_json(
                    public_cp,
                    payload=payload if _INTERNAL_PAYLOAD_KEY in raw_cp_dict else None,
                    result=result,
                )
                cursor = conn.execute(
                    """
                    UPDATE background_tasks
                    SET status = 'completed',
                        checkpoint_json = ?,
                        error_message = '',
                        updated_at = datetime('now')
                    WHERE id = ? AND status IN ('pending', 'running')
                    """,
                    (checkpoint_json, task_id),
                )
                if cursor.rowcount == 0:
                    return

                runtime.finalized = True
                updated_row = conn.execute(
                    "SELECT * FROM background_tasks WHERE id = ?",
                    (task_id,),
                ).fetchone()
                if updated_row is not None:
                    record = _row_to_task_record(updated_row)
                    event = self._record_to_event(record)
                    event.progress_percent = 100.0
                    runtime.max_emitted_progress = 100.0
                    events.append(event)

                    if record.parent_task_id is not None:
                        parent_event = self._sync_parent_after_child_update(
                            conn,
                            parent_task_id=record.parent_task_id,
                            child_id=task_id,
                            child_stage_name=record.stage_name,
                            child_message=record.current_message or f"{record.stage_name}完成",
                            child_progress_percent=100.0,
                            token_delta=None,
                        )
                        if parent_event is not None:
                            events.append(parent_event)

            for event in events:
                self._publish_event(event)

    def _mark_failed(
        self,
        task_id: str,
        exc: BaseException,
        runtime: _TaskRuntime,
    ) -> None:
        """条件将运行中任务落库为 failed，严禁覆写已取消或已处于终态的任务。"""
        error_msg = str(exc) or exc.__class__.__name__
        with self._lock:
            if runtime.cancel_requested:
                self._mark_cancelled(task_id, runtime)
                return
            if runtime.shutdown_requested or self._shutting_down:
                self._mark_paused_for_shutdown(task_id, runtime)
                return

            event: TaskEvent | None = None
            with self.db.connect() as conn:
                cursor = conn.execute(
                    """
                    UPDATE background_tasks
                    SET status = 'failed',
                        error_message = ?,
                        updated_at = datetime('now')
                    WHERE id = ? AND status IN ('pending', 'running')
                    """,
                    (error_msg, task_id),
                )
                if cursor.rowcount == 0:
                    return
                runtime.finalized = True
                updated_row = conn.execute(
                    "SELECT * FROM background_tasks WHERE id = ?",
                    (task_id,),
                ).fetchone()
                if updated_row is not None:
                    record = _row_to_task_record(updated_row)
                    event = self._record_to_event(record)
                    event.progress_percent = max(
                        event.progress_percent, runtime.max_emitted_progress
                    )

            if event is not None:
                self._publish_event(event)

    def _mark_cancelled(self, task_id: str, runtime: _TaskRuntime | None) -> None:
        """仅当任务尚未进入终态时将其落库为 cancelled 并在锁内推送终态通知。"""
        with self._lock:
            event: TaskEvent | None = None
            with self.db.connect() as conn:
                cursor = conn.execute(
                    """
                    UPDATE background_tasks
                    SET status = 'cancelled',
                        current_message = '任务已取消',
                        updated_at = datetime('now')
                    WHERE id = ? AND status NOT IN ('completed', 'failed', 'cancelled')
                    """,
                    (task_id,),
                )
                if cursor.rowcount == 0:
                    if runtime is not None:
                        runtime.finalized = True
                    return
                if runtime is not None:
                    runtime.finalized = True
                updated_row = conn.execute(
                    "SELECT * FROM background_tasks WHERE id = ?",
                    (task_id,),
                ).fetchone()
                if updated_row is not None:
                    record = _row_to_task_record(updated_row)
                    event = self._record_to_event(record)
                    if runtime is not None:
                        event.progress_percent = max(
                            event.progress_percent, runtime.max_emitted_progress
                        )

            if event is not None:
                self._publish_event(event)

    def _mark_paused_for_shutdown(
        self,
        task_id: str,
        runtime: _TaskRuntime | None,
    ) -> None:
        """停机期间将尚未进入终态的 pending/running 任务安全落库为可恢复的 paused 并通知订阅者。"""
        with self._lock:
            event: TaskEvent | None = None
            with self.db.connect() as conn:
                cursor = conn.execute(
                    """
                    UPDATE background_tasks
                    SET status = 'paused',
                        current_message = CASE
                            WHEN current_message = '' THEN ?
                            ELSE current_message || '（已暂停）'
                        END,
                        error_message = CASE
                            WHEN error_message = '' THEN ?
                            ELSE error_message
                        END,
                        updated_at = datetime('now')
                    WHERE id = ? AND status IN ('pending', 'running')
                    """,
                    (_SHUTDOWN_PAUSED_MESSAGE, _SHUTDOWN_PAUSED_MESSAGE, task_id),
                )
                if cursor.rowcount == 0:
                    if runtime is not None:
                        runtime.finalized = True
                    return
                if runtime is not None:
                    runtime.finalized = True
                updated_row = conn.execute(
                    "SELECT * FROM background_tasks WHERE id = ?",
                    (task_id,),
                ).fetchone()
                if updated_row is not None:
                    record = _row_to_task_record(updated_row)
                    event = self._record_to_event(record)
                    if runtime is not None:
                        event.progress_percent = max(
                            event.progress_percent, runtime.max_emitted_progress
                        )

            if event is not None:
                self._publish_event(event)

    def _update_task_progress(
        self,
        task_id: str,
        *,
        completed: int,
        total: int,
        message: str,
        stage_name: str | None,
        checkpoint: dict[str, Any] | None,
        token_delta: dict[str, int] | None,
    ) -> None:
        """原子更新当前任务与未终态祖先父任务的进度、检查点及累计 Token，并在锁内广播事件。"""
        with self._lock:
            events_to_emit: list[TaskEvent] = []
            runtime = self._runtimes.get(task_id)
            with self.db.connect() as conn:
                row = conn.execute(
                    "SELECT * FROM background_tasks WHERE id = ?",
                    (task_id,),
                ).fetchone()
                if row is None:
                    raise ValueError(f"任务不存在，无法更新进度: {task_id}")

                current_status = str(row["status"])
                if current_status in TERMINAL_TASK_STATUSES:
                    return

                raw_cp_dict = _safe_json_loads_dict(row["checkpoint_json"])
                public_cp, payload, result = _split_checkpoint_json(row["checkpoint_json"])

                if checkpoint is not None:
                    for key, value in checkpoint.items():
                        if key not in _INTERNAL_CHECKPOINT_KEYS:
                            public_cp[key] = copy.deepcopy(value)

                has_payload = _INTERNAL_PAYLOAD_KEY in raw_cp_dict
                has_result = _INTERNAL_RESULT_KEY in raw_cp_dict
                checkpoint_json = _compose_checkpoint_json(
                    public_cp,
                    payload=payload if has_payload else None,
                    result=result if has_result else None,
                )

                current_usage = _normalize_token_usage(row["token_usage_json"])
                updated_usage = _merge_token_usage(current_usage, token_delta)
                token_usage_json = json.dumps(updated_usage, ensure_ascii=False)

                next_stage = stage_name if stage_name is not None else str(row["stage_name"] or "")
                cursor = conn.execute(
                    """
                    UPDATE background_tasks
                    SET completed_steps = ?,
                        total_steps = ?,
                        current_message = ?,
                        stage_name = ?,
                        checkpoint_json = ?,
                        token_usage_json = ?,
                        updated_at = datetime('now')
                    WHERE id = ? AND status NOT IN ('completed', 'failed', 'cancelled')
                    """,
                    (
                        int(completed),
                        int(total),
                        message,
                        next_stage,
                        checkpoint_json,
                        token_usage_json,
                        task_id,
                    ),
                )
                if cursor.rowcount == 0:
                    return

                updated_row = conn.execute(
                    "SELECT * FROM background_tasks WHERE id = ?",
                    (task_id,),
                ).fetchone()
                if updated_row is not None:
                    record = _row_to_task_record(updated_row)
                    event = self._record_to_event(record)
                    if runtime is not None and current_status == "running":
                        event.progress_percent = max(
                            event.progress_percent, runtime.max_emitted_progress
                        )
                        runtime.max_emitted_progress = event.progress_percent
                    events_to_emit.append(event)

                    if record.parent_task_id is not None:
                        parent_event = self._sync_parent_after_child_update(
                            conn,
                            parent_task_id=record.parent_task_id,
                            child_id=task_id,
                            child_stage_name=next_stage,
                            child_message=message,
                            child_progress_percent=event.progress_percent,
                            token_delta=token_delta,
                        )
                        if parent_event is not None:
                            events_to_emit.append(parent_event)

            for event in events_to_emit:
                self._publish_event(event)

    def _sync_parent_after_child_update(
        self,
        conn: sqlite3.Connection,
        *,
        parent_task_id: str,
        child_id: str,
        child_stage_name: str,
        child_message: str,
        child_progress_percent: float,
        token_delta: dict[str, int] | None,
    ) -> TaskEvent | None:
        """在子任务推进时向未终态父任务累加 Token、刷新阶段描述并生成单调递增的父级事件。"""
        parent_row = conn.execute(
            "SELECT * FROM background_tasks WHERE id = ?",
            (parent_task_id,),
        ).fetchone()
        if parent_row is None:
            return None

        parent_status: TaskStatus = parent_row["status"]
        if parent_status in TERMINAL_TASK_STATUSES:
            return None

        parent_usage = _normalize_token_usage(parent_row["token_usage_json"])
        updated_parent_usage = _merge_token_usage(parent_usage, token_delta)

        formatted_message = (
            f"[{child_stage_name}] {child_message}"
            if child_stage_name and child_message
            else (child_message or child_stage_name or str(parent_row["current_message"] or ""))
        )
        next_stage = child_stage_name or str(parent_row["stage_name"] or "")

        cursor = conn.execute(
            """
            UPDATE background_tasks
            SET stage_name = ?,
                current_message = ?,
                token_usage_json = ?,
                updated_at = datetime('now')
            WHERE id = ? AND status NOT IN ('completed', 'failed', 'cancelled')
            """,
            (
                next_stage,
                formatted_message,
                json.dumps(updated_parent_usage, ensure_ascii=False),
                parent_task_id,
            ),
        )
        if cursor.rowcount == 0:
            return None

        # 若父任务自身也挂在更上层未终态父任务下，继续向上传播 Token 消耗
        grandparent_id = parent_row["parent_task_id"]
        if grandparent_id is not None and token_delta:
            self._propagate_token_only(conn, str(grandparent_id), token_delta)

        parent_completed = int(parent_row["completed_steps"] or 0)
        parent_total = int(parent_row["total_steps"] or 0)
        parent_runtime = self._runtimes.get(parent_task_id)

        child_frac = max(0.0, min(1.0, child_progress_percent / 100.0))
        if parent_total > 0:
            base_pct = (parent_completed / parent_total) * 100.0
            span_pct = (1.0 / parent_total) * 100.0
            mapped_pct = min(99.9, base_pct + span_pct * child_frac)
        else:
            stage_idx = (
                parent_runtime.allocate_child_index(child_id)
                if parent_runtime is not None
                else 0
            )
            start_pct = 100.0 * (1.0 - 1.0 / (2**stage_idx))
            end_pct = 100.0 * (1.0 - 1.0 / (2 ** (stage_idx + 1)))
            mapped_pct = min(99.9, start_pct + (end_pct - start_pct) * child_frac)

        mapped_pct = round(mapped_pct, 2)
        if parent_runtime is not None:
            mapped_pct = max(parent_runtime.max_emitted_progress, mapped_pct)
            parent_runtime.max_emitted_progress = mapped_pct

        return TaskEvent(
            task_id=parent_task_id,
            status=parent_status,
            stage_name=next_stage,
            completed_steps=parent_completed,
            total_steps=parent_total,
            progress_percent=mapped_pct,
            current_message=formatted_message,
            token_usage=updated_parent_usage,
            error_message=str(parent_row["error_message"]) or None,
        )

    def _propagate_token_only(
        self,
        conn: sqlite3.Connection,
        ancestor_task_id: str,
        token_delta: dict[str, int],
    ) -> None:
        """向多层嵌套未终态祖先任务递归累加 Token 增量。"""
        row = conn.execute(
            "SELECT parent_task_id, status, token_usage_json FROM background_tasks WHERE id = ?",
            (ancestor_task_id,),
        ).fetchone()
        if row is None or str(row["status"]) in TERMINAL_TASK_STATUSES:
            return
        merged = _merge_token_usage(
            _normalize_token_usage(row["token_usage_json"]), token_delta
        )
        conn.execute(
            """
            UPDATE background_tasks
            SET token_usage_json = ?,
                updated_at = datetime('now')
            WHERE id = ? AND status NOT IN ('completed', 'failed', 'cancelled')
            """,
            (json.dumps(merged, ensure_ascii=False), ancestor_task_id),
        )
        if row["parent_task_id"] is not None:
            self._propagate_token_only(conn, str(row["parent_task_id"]), token_delta)

    def _get_task_checkpoint(self, task_id: str) -> dict[str, Any]:
        """从数据库读取指定任务的纯净业务检查点字典。"""
        with self.db.connect() as conn:
            row = conn.execute(
                "SELECT checkpoint_json FROM background_tasks WHERE id = ?",
                (task_id,),
            ).fetchone()
        if row is None:
            raise ValueError(f"任务不存在: {task_id}")
        public_cp, _, _ = _split_checkpoint_json(row["checkpoint_json"])
        return public_cp

    def _is_task_cancelled(self, task_id: str) -> bool:
        """检查任务取消或停机标志（先查内存运行时信号，再校验数据库状态）。"""
        with self._lock:
            if self._shutting_down:
                return True
            runtime = self._runtimes.get(task_id)
            if runtime is not None and (
                runtime.cancel_requested or runtime.shutdown_requested
            ):
                return True
        with self.db.connect() as conn:
            row = conn.execute(
                "SELECT status FROM background_tasks WHERE id = ?",
                (task_id,),
            ).fetchone()
        return row is not None and str(row["status"]) == "cancelled"

    async def _run_child_stage(
        self,
        *,
        parent_task_id: str,
        task_type: str,
        target_id: str,
        payload: dict[str, Any],
        stage_name: str,
    ) -> dict[str, Any]:
        """创建并等待带 parent_task_id 的子阶段任务完成，并在父任务强取消时级联取消子任务。"""
        child_id = self.submit_task(
            task_type,
            target_id,
            payload,
            parent_task_id=parent_task_id,
            stage_name=stage_name,
        )
        try:
            child_record = await self.wait_for_task(child_id)
        except (asyncio.CancelledError, TaskCancelledError):
            if not self._shutting_down:
                self.cancel_task(child_id)
            raise

        if self._is_task_cancelled(parent_task_id) or child_record.status == "cancelled":
            raise TaskCancelledError(f"子阶段 {stage_name} ({child_id}) 已取消")

        if child_record.status == "failed":
            raise RuntimeError(
                child_record.error_message or f"子阶段 {stage_name} ({child_id}) 执行失败"
            )

        if child_record.status != "completed":
            raise RuntimeError(
                f"子阶段 {stage_name} ({child_id}) 未正常完成，当前状态: {child_record.status}"
            )

        return child_record.result

    def _record_to_event(self, record: TaskRecord) -> TaskEvent:
        """将持久化 TaskRecord 转换为 SSE TaskEvent。"""
        return TaskEvent(
            task_id=record.id,
            status=record.status,
            stage_name=record.stage_name,
            completed_steps=record.completed_steps,
            total_steps=record.total_steps,
            progress_percent=record.progress_percent,
            current_message=record.current_message,
            token_usage=dict(record.token_usage),
            error_message=record.error_message or None,
        )

    def _publish_event(self, event: TaskEvent) -> None:
        """在锁保护下向目标任务的所有活跃订阅者队列无阻塞推送事件。"""
        with self._lock:
            entries = list(self._subscribers.get(event.task_id, []))
            for sub_loop, queue in entries:
                self._enqueue_item(sub_loop, queue, event)

    @staticmethod
    def _enqueue_item(
        sub_loop: asyncio.AbstractEventLoop,
        queue: asyncio.Queue[TaskEvent | None],
        item: TaskEvent | None,
    ) -> None:
        """统一经由目标事件循环 call_soon_threadsafe 投递事件，保证跨线程与同线程全序 FIFO。"""
        if sub_loop.is_closed():
            return
        try:
            sub_loop.call_soon_threadsafe(queue.put_nowait, item)
        except RuntimeError:
            # 事件循环在投递间隙关闭时静默忽略
            pass
