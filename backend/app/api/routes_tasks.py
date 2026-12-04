"""复合异步任务查询、断点恢复、取消与实时 SSE 事件流推送路由。"""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import StreamingResponse

from app.api.deps import (
    AppContainer,
    get_container,
    list_dict_response,
    serialize_task_record,
)

router = APIRouter(prefix="/api", tags=["tasks"])


@router.get("/tasks")
async def list_tasks(
    limit: int = Query(default=50, ge=1, le=500),
    parent_task_id: str | None = Query(default=None),
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    """按创建时间倒序查询异步任务列表，支持按 parent_task_id 过滤子阶段任务。"""
    records = container.task_manager.list_tasks(
        limit=limit, parent_task_id=parent_task_id
    )
    return list_dict_response([serialize_task_record(rec) for rec in records])


@router.get("/tasks/{task_id}")
async def get_task_detail(
    task_id: str,
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    """查询指定异步任务的最新状态、检查点、Token 累计消耗与子任务列表。"""
    record = container.task_manager.get_task(task_id)
    if record is None:
        raise HTTPException(status_code=404, detail=f"任务不存在: {task_id}")
    payload = serialize_task_record(record)
    children = container.task_manager.list_tasks(limit=100, parent_task_id=task_id)
    payload["children"] = [serialize_task_record(child) for child in children]
    return payload


@router.post("/tasks/{task_id}/resume")
async def resume_task(
    task_id: str,
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    """从断点检查点恢复处于 paused 或 failed 状态的异步任务继续执行。"""
    resumed_id = container.task_manager.resume_task(task_id)
    record = container.task_manager.get_task(resumed_id)
    return {
        "task_id": resumed_id,
        "status": record.status if record is not None else "pending",
        "message": "任务已提交从检查点恢复执行",
    }


@router.post("/tasks/{task_id}/cancel")
async def cancel_task(
    task_id: str,
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    """请求协同取消指定异步任务及其关联子阶段任务。"""
    record = container.task_manager.get_task(task_id)
    if record is None:
        raise HTTPException(status_code=404, detail=f"任务不存在: {task_id}")
    cancelled = container.task_manager.cancel_task(task_id)
    latest = container.task_manager.get_task(task_id)
    return {
        "task_id": task_id,
        "cancelled": cancelled,
        "status": latest.status if latest is not None else record.status,
    }


@router.get("/tasks/{task_id}/events")
async def stream_task_events(
    task_id: str,
    container: AppContainer = Depends(get_container),
) -> StreamingResponse:
    """以标准 Server-Sent Events 格式实时推送指定任务的进度与状态更新。"""
    if container.task_manager.get_task(task_id) is None:
        raise HTTPException(status_code=404, detail=f"任务不存在: {task_id}")

    async def _event_stream() -> AsyncIterator[str]:
        async for event in container.task_manager.subscribe(task_id):
            yield f"event: task_update\ndata: {event.model_dump_json()}\n\n"

    return StreamingResponse(
        _event_stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )
