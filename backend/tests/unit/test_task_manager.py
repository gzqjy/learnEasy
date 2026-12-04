"""Task 4 单元测试：SQLite 持久化复合异步任务引擎（TaskManager）与断点续跑验证。"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
import threading
from typing import Any

import pytest

from app.db.connection import DatabaseManager
from app.tasks import (
    TaskCancelledError,
    TaskContext,
    TaskEvent,
    TaskManager,
    TaskRecord,
)
from app.tasks.manager import _TaskRuntime


def _create_db(tmp_path: Path, name: str = "tasks.db") -> DatabaseManager:
    """初始化并迁移测试用 SQLite 数据库。"""
    db = DatabaseManager(tmp_path / name)
    db.run_migrations()
    return db


async def test_task_manager_recovers_running_tasks_and_resumes_from_checkpoint(
    tmp_path: Path,
) -> None:
    """验证 Review Focus #5：服务重启将残留 running 转为 paused，且 failed/paused 均可从检查点与原始 payload 无损续跑。"""
    db = _create_db(tmp_path)

    executed_by_task: dict[str, list[int]] = {}
    received_payloads: dict[str, list[dict[str, Any]]] = {}
    fail_task_on_step3: set[str] = set()
    pause_after_step2_event = asyncio.Event()
    crashed_task_holder: dict[str, str] = {}

    async def five_step_handler(ctx: TaskContext, payload: dict[str, Any]) -> dict[str, Any]:
        executed = executed_by_task.setdefault(ctx.task_id, [])
        received_payloads.setdefault(ctx.task_id, []).append(dict(payload))
        checkpoint = ctx.get_checkpoint()
        start_step = int(checkpoint.get("last_step", 0)) + 1

        for step in range(start_step, 6):
            ctx.raise_if_cancelled()
            executed.append(step)

            # 模拟场景 A：在第 3 步抛出异常失败
            if ctx.task_id in fail_task_on_step3 and step == 3:
                raise RuntimeError("模拟第3步模型请求超时")

            # 模拟场景 B：在第 2 步完成落库后通知外部模拟进程崩溃
            await asyncio.sleep(0.01)
            ctx.update_progress(
                step,
                5,
                f"完成第 {step} 步",
                stage_name=f"step_{step}",
                checkpoint={"last_step": step, "completed_items": list(range(1, step + 1))},
                token_delta={"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
            )
            if ctx.task_id == crashed_task_holder.get("id") and step == 2:
                pause_after_step2_event.set()
                await asyncio.sleep(0.5)

        return {"status": "all_done", "doc_id": payload["doc_id"]}

    # 实例 1：运行失败任务与模拟崩溃遗留任务
    manager_v1 = TaskManager(db)
    manager_v1.register_handler("five_step_job", five_step_handler)

    try:
        original_payload_a = {"doc_id": "tb-tianjin-01", "mode": "strict", "nested": {"unit": 2}}
        failed_task_id = manager_v1.submit_task(
            "five_step_job",
            "tb-tianjin-01",
            original_payload_a,
            stage_name="init",
        )
        fail_task_on_step3.add(failed_task_id)
        failed_record = await manager_v1.wait_for_task(failed_task_id)

        assert failed_record.status == "failed"
        assert "模拟第3步模型请求超时" in failed_record.error_message
        assert executed_by_task[failed_task_id] == [1, 2, 3]
        assert failed_record.completed_steps == 2
        assert failed_record.total_steps == 5
        assert failed_record.checkpoint == {"last_step": 2, "completed_items": [1, 2]}
        assert failed_record.token_usage == {
            "prompt_tokens": 20,
            "completion_tokens": 10,
            "total_tokens": 30,
        }

        # 提交另一条任务，跑完第 2 步后关闭旧管理器并直接将 DB 置为残留 running，模拟服务进程崩溃
        original_payload_b = {"doc_id": "tb-tianjin-02", "mode": "fast"}
        crashed_task_id = manager_v1.submit_task(
            "five_step_job",
            "tb-tianjin-02",
            original_payload_b,
            stage_name="init",
        )
        crashed_task_holder["id"] = crashed_task_id
        await asyncio.wait_for(pause_after_step2_event.wait(), timeout=5.0)
    finally:
        await manager_v1.shutdown()

    # 强制在 SQLite 中将该任务恢复为进程崩溃前遗留的 running 状态
    with db.connect() as conn:
        conn.execute(
            "UPDATE background_tasks SET status = 'running', error_message = '' WHERE id = ?",
            (crashed_task_id,),
        )

    # 实例 2（模拟服务重启后全新的 TaskManager，无任何实例内存残留）
    fail_task_on_step3.clear()
    crashed_task_holder.clear()
    manager_v2 = TaskManager(db)
    manager_v2.register_handler("five_step_job", five_step_handler)

    try:
        recovered_count = manager_v2.recover_interrupted_tasks()
        assert recovered_count == 1

        paused_record = manager_v2.get_task(crashed_task_id)
        assert paused_record is not None
        assert paused_record.status == "paused"
        assert paused_record.error_message != ""
        assert paused_record.checkpoint == {"last_step": 2, "completed_items": [1, 2]}

        # 分别恢复 paused 任务与 failed 任务，均应仅执行第 3-5 步
        resumed_paused_id = manager_v2.resume_task(crashed_task_id)
        resumed_failed_id = manager_v2.resume_task(failed_task_id)
        assert resumed_paused_id == crashed_task_id
        assert resumed_failed_id == failed_task_id

        final_paused = await manager_v2.wait_for_task(crashed_task_id)
        final_failed = await manager_v2.wait_for_task(failed_task_id)

        assert final_paused.status == "completed"
        assert final_paused.completed_steps == 5
        assert final_paused.total_steps == 5
        assert final_paused.progress_percent == 100.0
        assert final_paused.error_message == ""
        assert final_paused.checkpoint == {"last_step": 5, "completed_items": [1, 2, 3, 4, 5]}
        assert executed_by_task[crashed_task_id] == [1, 2, 3, 4, 5]
        assert received_payloads[crashed_task_id][-1] == original_payload_b
        assert final_paused.token_usage == {
            "prompt_tokens": 50,
            "completion_tokens": 25,
            "total_tokens": 75,
        }

        assert final_failed.status == "completed"
        assert final_failed.completed_steps == 5
        assert final_failed.total_steps == 5
        assert final_failed.error_message == ""
        # 失败任务在第 3 步失败一次，续跑从检查点 last_step=2 继续执行 3, 4, 5，不重跑 1, 2
        assert executed_by_task[failed_task_id] == [1, 2, 3, 3, 4, 5]
        assert received_payloads[failed_task_id][-1] == original_payload_a
        assert final_failed.token_usage == {
            "prompt_tokens": 50,
            "completion_tokens": 25,
            "total_tokens": 75,
        }
    finally:
        await manager_v2.shutdown()


async def test_parent_child_pipeline_propagates_progress_and_token_usage(
    tmp_path: Path,
) -> None:
    """验证父子两阶段流水线绑定 parent_task_id、精准累加 token_usage 并完整转发递增 SSE 事件流。"""
    db = _create_db(tmp_path)
    manager = TaskManager(db)

    async def stage_parse_handler(ctx: TaskContext, payload: dict[str, Any]) -> dict[str, Any]:
        await asyncio.sleep(0.01)
        ctx.update_progress(
            1,
            2,
            "解析第 1 页",
            stage_name="解析阶段",
            token_delta={"prompt_tokens": 100, "completion_tokens": 20, "total_tokens": 120},
        )
        await asyncio.sleep(0.01)
        ctx.update_progress(
            2,
            2,
            "解析第 2 页",
            stage_name="解析阶段",
            token_delta={"prompt_tokens": 150, "completion_tokens": 30, "total_tokens": 180},
        )
        return {"parsed_pages": payload.get("pages", 2)}

    async def stage_generate_handler(ctx: TaskContext, payload: dict[str, Any]) -> dict[str, Any]:
        await asyncio.sleep(0.01)
        ctx.update_progress(
            1,
            2,
            "生成第 1 题",
            stage_name="出卷阶段",
            token_delta={"prompt_tokens": 200, "completion_tokens": 50, "total_tokens": 250},
        )
        await asyncio.sleep(0.01)
        ctx.update_progress(
            2,
            2,
            "生成第 2 题",
            stage_name="出卷阶段",
            token_delta={"prompt_tokens": 250, "completion_tokens": 60, "total_tokens": 310},
        )
        return {"questions_count": 2, "source_pages": payload["parsed_pages"]}

    async def composite_pipeline_handler(ctx: TaskContext, payload: dict[str, Any]) -> dict[str, Any]:
        ctx.update_progress(0, 2, "开始复合流水线", stage_name="初始化")
        parse_res = await ctx.run_child_stage(
            "stage_parse",
            payload["target"],
            {"pages": 2},
            stage_name="解析阶段",
        )
        ctx.update_progress(1, 2, "解析阶段完成，进入出卷", stage_name="解析阶段", checkpoint={"stage1": parse_res})
        gen_res = await ctx.run_child_stage(
            "stage_generate",
            payload["target"],
            parse_res,
            stage_name="出卷阶段",
        )
        ctx.update_progress(2, 2, "复合流水线执行完毕", stage_name="出卷阶段", checkpoint={"stage2": gen_res})
        return {"parse": parse_res, "generate": gen_res}

    manager.register_handler("stage_parse", stage_parse_handler)
    manager.register_handler("stage_generate", stage_generate_handler)
    manager.register_handler("composite_pipeline", composite_pipeline_handler)

    try:
        parent_id = manager.submit_task(
            "composite_pipeline",
            "exam-001",
            {"target": "exam-001"},
            stage_name="初始化",
        )

        events: list[TaskEvent] = []
        async for event in manager.subscribe(parent_id):
            events.append(event)

        parent_record = manager.get_task(parent_id)
        assert parent_record is not None
        assert parent_record.status == "completed"
        assert parent_record.token_usage == {
            "prompt_tokens": 700,
            "completion_tokens": 160,
            "total_tokens": 860,
        }

        # 断言数据库内子任务正确绑定 parent_task_id
        child_tasks = manager.list_tasks(limit=20, parent_task_id=parent_id)
        assert len(child_tasks) == 2
        assert {child.parent_task_id for child in child_tasks} == {parent_id}
        assert {child.task_type for child in child_tasks} == {"stage_parse", "stage_generate"}
        assert all(child.status == "completed" for child in child_tasks)

        # 验证 SQLite 持久化列值与外键结构一致
        with db.connect() as conn:
            rows = conn.execute(
                "SELECT id, parent_task_id, token_usage_json FROM background_tasks WHERE parent_task_id = ?",
                (parent_id,),
            ).fetchall()
        assert len(rows) == 2

        # 断言 SSE 事件序列完整、进度单调非递减、包含两阶段消息且以终态结束
        assert len(events) >= 6
        assert events[-1].status == "completed"
        assert events[-1].progress_percent == 100.0
        assert events[-1].token_usage == {
            "prompt_tokens": 700,
            "completion_tokens": 160,
            "total_tokens": 860,
        }
        progress_values = [e.progress_percent for e in events]
        assert all(a <= b for a, b in zip(progress_values, progress_values[1:]))
        # 进度中间应包含细粒度递增节点（不只 0 和 100）
        assert any(0.0 < p < 100.0 for p in progress_values)
        combined_messages = "\n".join(e.current_message for e in events)
        assert "解析第 1 页" in combined_messages
        assert "生成第 2 题" in combined_messages

        # 终态任务再次 subscribe 应立即推送最新快照并干净结束
        replay_events: list[TaskEvent] = []
        async for replay_event in manager.subscribe(parent_id):
            replay_events.append(replay_event)
        assert len(replay_events) == 1
        assert replay_events[0].status == "completed"
        assert replay_events[0].progress_percent == 100.0
    finally:
        await manager.shutdown()


async def test_cancel_task_stops_gracefully(tmp_path: Path) -> None:
    """验证步骤执行过程中调用 cancel_task() 可优雅中止并将状态持久化为 cancelled。"""
    db = _create_db(tmp_path)
    manager = TaskManager(db)

    step1_done = asyncio.Event()
    executed_steps: list[int] = []

    async def cancellable_handler(ctx: TaskContext, payload: dict[str, Any]) -> dict[str, Any]:
        for step in range(1, 11):
            ctx.raise_if_cancelled()
            executed_steps.append(step)
            ctx.update_progress(
                step,
                10,
                f"正在执行第 {step} 步",
                checkpoint={"last_step": step},
            )
            if step == 1:
                step1_done.set()
            await asyncio.sleep(0.03)
        return {"finished": True}

    manager.register_handler("cancellable_job", cancellable_handler)

    try:
        task_id = manager.submit_task("cancellable_job", "target-cancel", {"k": "v"})
        await asyncio.wait_for(step1_done.wait(), timeout=5.0)

        cancelled = manager.cancel_task(task_id)
        assert cancelled is True

        record = await manager.wait_for_task(task_id, timeout=5.0)
        assert record.status == "cancelled"
        assert record.checkpoint == {"last_step": executed_steps[-1]}
        assert len(executed_steps) < 10

        # 对已处于终态的任务再次取消返回 False
        assert manager.cancel_task(task_id) is False
    finally:
        await manager.shutdown()


async def test_task_manager_validation_and_edge_cases(tmp_path: Path) -> None:
    """验证非法任务类型、非法状态续跑、未知任务订阅及列表查询的契约约束。"""
    db = _create_db(tmp_path)
    manager = TaskManager(db)

    async def quick_handler(ctx: TaskContext, payload: dict[str, Any]) -> dict[str, Any]:
        ctx.update_progress(1, 1, "单步完成", checkpoint={"ok": True})
        return {"echo": payload}

    manager.register_handler("quick_job", quick_handler)

    try:
        with pytest.raises(ValueError, match="未注册"):
            manager.submit_task("unknown_type", "t1", {})

        with pytest.raises(ValueError, match="任务不存在"):
            manager.resume_task("nonexistent-id")

        with pytest.raises(ValueError, match="任务不存在"):
            async for _ in manager.subscribe("nonexistent-id"):
                pass

        task_id = manager.submit_task("quick_job", "t2", {"hello": "world"})
        record = await manager.wait_for_task(task_id)
        assert isinstance(record, TaskRecord)
        assert record.status == "completed"

        # 已完成任务不允许 resume_task
        with pytest.raises(ValueError, match="paused|failed"):
            manager.resume_task(task_id)

        tasks = manager.list_tasks(limit=10)
        assert len(tasks) == 1
        assert tasks[0].id == task_id
        assert manager.recover_interrupted_tasks() == 0
    finally:
        await manager.shutdown()


async def test_parent_without_explicit_steps_and_cascade_cancel(tmp_path: Path) -> None:
    """验证父任务未声明 total_steps 时的单调进度映射，以及父任务取消对活跃子阶段的级联中止。"""
    db = _create_db(tmp_path)
    manager = TaskManager(db)
    child_started = asyncio.Event()

    async def sub_stage(ctx: TaskContext, payload: dict[str, Any]) -> dict[str, Any]:
        for idx in range(1, 3):
            ctx.raise_if_cancelled()
            await asyncio.sleep(0.01)
            ctx.update_progress(
                idx,
                2,
                f"{payload['name']}-步{idx}",
                token_delta={"prompt_tokens": 5, "completion_tokens": 5},
            )
        return {"ok": payload["name"]}

    async def pipeline_no_progress(ctx: TaskContext, payload: dict[str, Any]) -> dict[str, Any]:
        r1 = await ctx.run_child_stage("sub_stage", "t", {"name": "s1"}, "阶段1")
        r2 = await ctx.run_child_stage("sub_stage", "t", {"name": "s2"}, "阶段2")
        return {"r1": r1, "r2": r2}

    async def slow_child(ctx: TaskContext, payload: dict[str, Any]) -> dict[str, Any]:
        ctx.update_progress(1, 5, "子任务开始", checkpoint={"child_step": 1})
        child_started.set()
        for idx in range(2, 6):
            ctx.raise_if_cancelled()
            await asyncio.sleep(0.02)
            ctx.update_progress(idx, 5, f"子任务第{idx}步")
        return {"done": True}

    async def parent_waiting_child(ctx: TaskContext, payload: dict[str, Any]) -> dict[str, Any]:
        await ctx.run_child_stage("slow_child", "t-slow", {}, "长耗时子阶段")
        return {"done": True}

    manager.register_handler("sub_stage", sub_stage)
    manager.register_handler("pipeline_no_progress", pipeline_no_progress)
    manager.register_handler("slow_child", slow_child)
    manager.register_handler("parent_waiting_child", parent_waiting_child)

    try:
        # 1. 验证无显式总步数时两阶段进度依然单调递增至 100.0%，且自动汇总 total_tokens
        pid = manager.submit_task("pipeline_no_progress", "target-1", {})
        events: list[TaskEvent] = []
        async for ev in manager.subscribe(pid):
            events.append(ev)

        rec = manager.get_task(pid)
        assert rec is not None
        assert rec.status == "completed"
        assert rec.token_usage == {"prompt_tokens": 20, "completion_tokens": 20, "total_tokens": 40}
        pcts = [e.progress_percent for e in events]
        assert pcts[-1] == 100.0
        assert all(a <= b for a, b in zip(pcts, pcts[1:]))
        assert any(0.0 < p < 100.0 for p in pcts)

        # 2. 验证父任务取消可级联中止正在运行中的子任务
        cancel_pid = manager.submit_task("parent_waiting_child", "target-2", {})
        await asyncio.wait_for(child_started.wait(), timeout=5.0)
        assert manager.cancel_task(cancel_pid) is True

        final_parent = await manager.wait_for_task(cancel_pid, timeout=5.0)
        assert final_parent.status == "cancelled"
        children = manager.list_tasks(parent_task_id=cancel_pid)
        assert len(children) == 1
        assert children[0].status == "cancelled"
    finally:
        await manager.shutdown()


async def test_child_stage_failure_propagates_to_parent(tmp_path: Path) -> None:
    """验证子阶段异常失败时，子任务与父任务均落库 failed 并保留错误诊断信息。"""
    db = _create_db(tmp_path)
    manager = TaskManager(db)

    async def failing_child(ctx: TaskContext, payload: dict[str, Any]) -> dict[str, Any]:
        ctx.update_progress(1, 2, "准备中", token_delta={"prompt_tokens": 30, "completion_tokens": 10})
        raise RuntimeError("子阶段解析格式异常")

    async def parent_job(ctx: TaskContext, payload: dict[str, Any]) -> dict[str, Any]:
        await ctx.run_child_stage("failing_child", "doc-err", {}, "故障子阶段")
        return {"unreachable": True}

    manager.register_handler("failing_child", failing_child)
    manager.register_handler("parent_job", parent_job)

    try:
        pid = manager.submit_task("parent_job", "doc-err", {})
        parent_rec = await manager.wait_for_task(pid)
        assert parent_rec.status == "failed"
        assert "子阶段解析格式异常" in parent_rec.error_message
        # 失败前已消耗的 Token 仍精确计入父任务
        assert parent_rec.token_usage == {
            "prompt_tokens": 30,
            "completion_tokens": 10,
            "total_tokens": 40,
        }
        children = manager.list_tasks(parent_task_id=pid)
        assert len(children) == 1
        assert children[0].status == "failed"
        assert "子阶段解析格式异常" in children[0].error_message
    finally:
        await manager.shutdown()


async def test_orphan_running_cancel_and_terminal_status_guards(tmp_path: Path) -> None:
    """验证孤立 running 记录可被直接取消、终态不被迟到取消/失败覆写，且已终态父任务不被子进度覆写。"""
    db = _create_db(tmp_path)
    manager = TaskManager(db)

    async def ok_handler(ctx: TaskContext, payload: dict[str, Any]) -> dict[str, Any]:
        ctx.update_progress(1, 1, "顺利完成", stage_name="完成", checkpoint={"step": 1})
        return {"ok": True}

    async def child_late_handler(ctx: TaskContext, payload: dict[str, Any]) -> dict[str, Any]:
        ctx.update_progress(
            1,
            1,
            "迟到的子更新",
            stage_name="迟到阶段",
            token_delta={"prompt_tokens": 99, "completion_tokens": 1},
        )
        return {"late": True}

    manager.register_handler("ok_job", ok_handler)
    manager.register_handler("child_late", child_late_handler)

    try:
        # 1. 数据库内模拟重启残留的孤立 running 记录（无活跃 asyncio.Task）
        orphan_id = "orphan-running-001"
        with db.connect() as conn:
            conn.execute(
                """
                INSERT INTO background_tasks (
                    id, task_type, target_id, status, stage_name,
                    total_steps, completed_steps, current_message
                )
                VALUES (?, 'ok_job', 't-orphan', 'running', 'step_1', 3, 1, '运行中崩溃残留')
                """,
                (orphan_id,),
            )

        assert manager.cancel_task(orphan_id) is True
        orphan_rec = manager.get_task(orphan_id)
        assert orphan_rec is not None
        assert orphan_rec.status == "cancelled"
        assert orphan_rec.current_message == "任务已取消"

        # 2. 已 completed 任务不可被 cancel_task 或迟到的内部状态回调覆写
        completed_id = manager.submit_task("ok_job", "t-ok", {})
        done_rec = await manager.wait_for_task(completed_id)
        assert done_rec.status == "completed"
        assert manager.cancel_task(completed_id) is False

        manager._mark_cancelled(completed_id, None)
        manager._mark_failed(completed_id, RuntimeError("迟到失败"), _TaskRuntime())
        after_guard = manager.get_task(completed_id)
        assert after_guard is not None
        assert after_guard.status == "completed"
        assert after_guard.current_message == "顺利完成"

        # 2b. 已 failed 任务同样不可被 cancel_task 或迟到 _mark_cancelled 覆写
        failed_id = "terminal-failed-001"
        with db.connect() as conn:
            conn.execute(
                """
                INSERT INTO background_tasks (
                    id, task_type, target_id, status, error_message
                )
                VALUES (?, 'ok_job', 't-fail', 'failed', '原始错误原因')
                """,
                (failed_id,),
            )
        assert manager.cancel_task(failed_id) is False
        manager._mark_cancelled(failed_id, None)
        failed_after = manager.get_task(failed_id)
        assert failed_after is not None
        assert failed_after.status == "failed"
        assert failed_after.error_message == "原始错误原因"

        # 3. 父任务进入终态后，子任务迟到更新不得覆写父任务 stage_name / current_message / token_usage
        with db.connect() as conn:
            conn.execute(
                """
                INSERT INTO background_tasks (
                    id, task_type, target_id, status, stage_name,
                    current_message, token_usage_json
                )
                VALUES ('parent-done', 'ok_job', 'p1', 'completed', '终态阶段', '最终完成消息', '{"total_tokens": 10}')
                """
            )
            conn.execute(
                """
                INSERT INTO background_tasks (
                    id, parent_task_id, task_type, target_id, status
                )
                VALUES ('child-of-done', 'parent-done', 'child_late', 'c1', 'running')
                """
            )
            parent_ev = manager._sync_parent_after_child_update(
                conn,
                parent_task_id="parent-done",
                child_id="child-of-done",
                child_stage_name="迟到阶段",
                child_message="不应覆盖",
                child_progress_percent=50.0,
                token_delta={"prompt_tokens": 100},
            )
            assert parent_ev is None

        parent_after = manager.get_task("parent-done")
        assert parent_after is not None
        assert parent_after.status == "completed"
        assert parent_after.stage_name == "终态阶段"
        assert parent_after.current_message == "最终完成消息"
        assert parent_after.token_usage == {"total_tokens": 10}
    finally:
        await manager.shutdown()


async def test_cross_thread_cancel_and_child_rejection_guards(tmp_path: Path) -> None:
    """验证跨线程调用 cancel_task 安全触发强取消，以及拦截已取消/终态父任务创建孤儿子任务。"""
    db = _create_db(tmp_path)
    manager = TaskManager(db, force_cancel_delay=0.05)

    blocking_started = asyncio.Event()
    child_blocking_started = asyncio.Event()

    async def blocking_no_poll(ctx: TaskContext, payload: dict[str, Any]) -> dict[str, Any]:
        ctx.update_progress(1, 5, "进入长耗时不可中断模拟步骤")
        blocking_started.set()
        await asyncio.sleep(10.0)
        return {"unreachable": True}

    async def blocking_child(ctx: TaskContext, payload: dict[str, Any]) -> dict[str, Any]:
        ctx.update_progress(1, 3, "子任务进入长阻塞")
        child_blocking_started.set()
        await asyncio.sleep(10.0)
        return {"unreachable": True}

    async def parent_calling_blocking_child(
        ctx: TaskContext, payload: dict[str, Any]
    ) -> dict[str, Any]:
        await ctx.run_child_stage("blocking_child", "c-block", {}, "阻塞子阶段")
        return {"unreachable": True}

    async def fast_ok(ctx: TaskContext, payload: dict[str, Any]) -> dict[str, Any]:
        return {"ok": True}

    manager.register_handler("blocking_no_poll", blocking_no_poll)
    manager.register_handler("blocking_child", blocking_child)
    manager.register_handler("parent_calling_blocking_child", parent_calling_blocking_child)
    manager.register_handler("fast_ok", fast_ok)

    try:
        # 1. 无运行中事件循环的工作线程跨线程调用 cancel_task，应安全触发目标循环上的定时强取消
        tid = manager.submit_task("blocking_no_poll", "t-thread-cancel", {})
        await asyncio.wait_for(blocking_started.wait(), timeout=5.0)

        cancelled = await asyncio.to_thread(manager.cancel_task, tid)
        assert cancelled is True

        rec = await manager.wait_for_task(tid, timeout=3.0)
        assert rec.status == "cancelled"

        # 2. 对已完成或已取消父任务调用 submit_task 应被拦截，不产生孤儿子任务
        done_pid = manager.submit_task("fast_ok", "p-ok", {})
        await manager.wait_for_task(done_pid)
        with pytest.raises(ValueError, match="终态"):
            manager.submit_task("fast_ok", "c-orphan", {}, parent_task_id=done_pid)
        assert manager.list_tasks(parent_task_id=done_pid) == []

        with pytest.raises(TaskCancelledError, match="已取消"):
            manager.submit_task("fast_ok", "c-orphan-2", {}, parent_task_id=tid)
        assert manager.list_tasks(parent_task_id=tid) == []

        # 3. 父任务强制取消时，_run_child_stage 捕获 CancelledError 并级联取消阻塞中的子任务
        parent_id = manager.submit_task("parent_calling_blocking_child", "p-block", {})
        await asyncio.wait_for(child_blocking_started.wait(), timeout=5.0)

        # 直接对父任务协程发起强制取消模拟宽限期超时后的取消传播
        parent_async_task = manager._active_tasks[parent_id]
        parent_async_task.cancel()

        final_parent = await manager.wait_for_task(parent_id, timeout=3.0)
        assert final_parent.status == "cancelled"
        children = manager.list_tasks(parent_task_id=parent_id)
        assert len(children) == 1
        final_child = await manager.wait_for_task(children[0].id, timeout=3.0)
        assert final_child.status == "cancelled"
    finally:
        await manager.shutdown()


async def test_shutdown_pauses_tasks_for_resume_and_sync_subscribe_triggers_execution(
    tmp_path: Path,
) -> None:
    """验证 shutdown() 将活跃与挂起任务落库为 paused、推流闭流且可续跑，以及同步提交/恢复后直接 subscribe 启动。"""
    db = _create_db(tmp_path)

    step2_saved = asyncio.Event()
    executed_steps: list[int] = []

    async def resumable_handler(ctx: TaskContext, payload: dict[str, Any]) -> dict[str, Any]:
        cp = ctx.get_checkpoint()
        start = int(cp.get("last_step", 0)) + 1
        for step in range(start, 5):
            ctx.raise_if_cancelled()
            executed_steps.append(step)
            ctx.update_progress(
                step,
                4,
                f"步骤{step}",
                checkpoint={"last_step": step, "tag": payload["tag"]},
            )
            if step == 2:
                step2_saved.set()
                await asyncio.sleep(5.0)
            await asyncio.sleep(0.01)
        return {"tag": payload["tag"], "steps": 4}

    async def sync_job_handler(ctx: TaskContext, payload: dict[str, Any]) -> dict[str, Any]:
        cp = ctx.get_checkpoint()
        start = int(cp.get("last_step", 0)) + 1
        for step in range(start, 5):
            await asyncio.sleep(0.01)
            ctx.update_progress(
                step,
                4,
                f"同步任务第{step}步",
                checkpoint={"last_step": step},
            )
        return {"done": payload["tag"]}

    # 阶段 1：停机将活跃任务和无循环待调度任务全部落库为 paused，并通知活跃订阅者
    manager_v1 = TaskManager(db)
    manager_v1.register_handler("resumable_job", resumable_handler)
    manager_v1.register_handler("sync_job", sync_job_handler)

    active_tid = manager_v1.submit_task("resumable_job", "t-active", {"tag": "graceful"})
    sub_events: list[TaskEvent] = []

    async def _collect_sub() -> None:
        async for ev in manager_v1.subscribe(active_tid):
            sub_events.append(ev)

    sub_task = asyncio.create_task(_collect_sub())
    await asyncio.wait_for(step2_saved.wait(), timeout=5.0)

    # 在无事件循环的子线程同步提交另一个任务，停机前尚未开始调度
    pending_tid = await asyncio.to_thread(
        manager_v1.submit_task, "sync_job", "t-pending", {"tag": "from-pending"}
    )

    await manager_v1.shutdown()
    await asyncio.wait_for(sub_task, timeout=3.0)

    # 验证停机后订阅者收到了 paused 事件并干净闭流
    assert sub_events[-1].status == "paused"
    paused_active = manager_v1.get_task(active_tid)
    paused_pending = manager_v1.get_task(pending_tid)
    assert paused_active is not None and paused_active.status == "paused"
    assert paused_pending is not None and paused_pending.status == "paused"

    # 停机后拒绝新的 submit_task / resume_task
    with pytest.raises(RuntimeError, match="停机"):
        manager_v1.submit_task("sync_job", "t-reject", {})
    with pytest.raises(RuntimeError, match="停机"):
        manager_v1.resume_task(active_tid)

    # 阶段 2：新实例无需调用 recover_interrupted_tasks()，在同步线程恢复后直接 subscribe() 触发续跑
    manager_v2 = TaskManager(db)
    manager_v2.register_handler("resumable_job", resumable_handler)
    manager_v2.register_handler("sync_job", sync_job_handler)

    try:
        # 在无事件循环的同步线程分别提交一个全新任务，以及恢复 paused 任务
        sync_new_tid = await asyncio.to_thread(
            manager_v2.submit_task, "sync_job", "t-sync-new", {"tag": "sync-new"}
        )
        resumed_active_tid = await asyncio.to_thread(manager_v2.resume_task, active_tid)
        assert resumed_active_tid == active_tid

        # 直接 subscribe()（不提前调 wait_for_task），验证自动拉起并完成
        new_events: list[TaskEvent] = []
        async for ev in manager_v2.subscribe(sync_new_tid):
            new_events.append(ev)
        assert new_events[-1].status == "completed"
        assert new_events[-1].progress_percent == 100.0

        resumed_events: list[TaskEvent] = []
        async for ev in manager_v2.subscribe(active_tid):
            resumed_events.append(ev)

        assert resumed_events[0].progress_percent >= 50.0
        assert resumed_events[-1].status == "completed"
        assert resumed_events[-1].progress_percent == 100.0
        pcts = [e.progress_percent for e in resumed_events]
        assert all(a <= b for a, b in zip(pcts, pcts[1:]))
        # 从第 2 步检查点续跑，绝不重跑 1、2 步
        assert executed_steps == [1, 2, 3, 4]
        final_active = manager_v2.get_task(active_tid)
        assert final_active is not None
        assert final_active.result == {"tag": "graceful", "steps": 4}
    finally:
        await manager_v2.shutdown()


async def test_cross_thread_and_loop_thread_sse_total_ordering(tmp_path: Path) -> None:
    """验证 asyncio.to_thread 工作线程发进度 E1 后主循环立即完成任务时，SSE 严格保持全序且不丢 E1。"""
    db = _create_db(tmp_path)
    manager = TaskManager(db)

    async def to_thread_handler(ctx: TaskContext, payload: dict[str, Any]) -> dict[str, Any]:
        def _emit_e1() -> None:
            ctx.update_progress(1, 2, "工作线程进度E1", stage_name="worker")

        await asyncio.to_thread(_emit_e1)
        return {"ok": True}

    worker_started = threading.Event()
    allow_emit_e1 = threading.Event()
    e1_emitted = threading.Event()
    pending_bg_tasks: list[asyncio.Task[None]] = []

    async def racing_thread_handler(ctx: TaskContext, payload: dict[str, Any]) -> dict[str, Any]:
        def _emit_e1_then_signal() -> None:
            worker_started.set()
            assert allow_emit_e1.wait(timeout=2.0)
            ctx.update_progress(1, 2, "工作线程进度E1", stage_name="worker")
            e1_emitted.set()

        # 线程先就绪，随后主协程放行线程发 E1 并同 tick 立即返回触发 completed，确定性检验不会超车
        bg = asyncio.create_task(asyncio.to_thread(_emit_e1_then_signal))
        pending_bg_tasks.append(bg)
        while not worker_started.is_set():
            await asyncio.sleep(0)
        allow_emit_e1.set()
        assert e1_emitted.wait(timeout=2.0)
        return {"ok": True}

    manager.register_handler("to_thread_job", to_thread_handler)
    manager.register_handler("racing_thread_job", racing_thread_handler)

    try:
        for task_type in ("to_thread_job", "racing_thread_job"):
            worker_started.clear()
            allow_emit_e1.clear()
            e1_emitted.clear()
            tid = manager.submit_task(task_type, f"t-{task_type}", {})
            events: list[TaskEvent] = []
            async for ev in manager.subscribe(tid):
                events.append(ev)
            if pending_bg_tasks:
                await asyncio.gather(*pending_bg_tasks)
                pending_bg_tasks.clear()

            statuses = [ev.status for ev in events]
            messages = [ev.current_message for ev in events]
            assert statuses[0] in ("pending", "running")
            assert "running" in statuses
            assert "工作线程进度E1" in messages
            assert statuses[-1] == "completed"
            e1_idx = messages.index("工作线程进度E1")
            running_idx = statuses.index("running")
            assert running_idx <= e1_idx < len(events) - 1
            assert events[-1].progress_percent == 100.0
            pcts = [ev.progress_percent for ev in events]
            assert all(a <= b for a, b in zip(pcts, pcts[1:]))
    finally:
        if pending_bg_tasks:
            await asyncio.gather(*pending_bg_tasks, return_exceptions=True)
        await manager.shutdown()



