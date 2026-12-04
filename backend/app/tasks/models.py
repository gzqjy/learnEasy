"""复合异步任务引擎的数据模型、状态枚举与异常定义。"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, PrivateAttr

# 与 SQLite background_tasks.status CHECK 约束严格对齐
TaskStatus = Literal["pending", "running", "paused", "completed", "failed", "cancelled"]
VALID_TASK_STATUSES: tuple[TaskStatus, ...] = (
    "pending",
    "running",
    "paused",
    "completed",
    "failed",
    "cancelled",
)
TERMINAL_TASK_STATUSES: frozenset[str] = frozenset({"completed", "failed", "cancelled"})
STREAM_END_TASK_STATUSES: frozenset[str] = frozenset(
    {"completed", "failed", "cancelled", "paused"}
)


class TaskCancelledError(Exception):
    """当后台异步任务收到取消请求并优雅中止时抛出的协作异常。"""


def compute_progress_percent(
    status: str,
    completed_steps: int,
    total_steps: int,
) -> float:
    """按任务状态与步数统一计算 0.0~100.0 范围内的进度百分比。"""
    if status == "completed":
        return 100.0
    if total_steps <= 0:
        return 0.0
    ratio = max(0.0, min(1.0, completed_steps / total_steps))
    return round(ratio * 100.0, 2)


class TaskRecord(BaseModel):
    """SQLite background_tasks 表记录的完整映射模型。"""

    model_config = ConfigDict(extra="ignore")

    id: str
    parent_task_id: str | None = None
    task_type: str
    target_id: str = ""
    status: TaskStatus = "pending"
    stage_name: str = ""
    total_steps: int = 0
    completed_steps: int = 0
    current_message: str = ""
    checkpoint: dict[str, Any] = Field(default_factory=dict)
    token_usage: dict[str, int] = Field(default_factory=dict)
    error_message: str = ""
    created_at: str = ""
    updated_at: str = ""

    _result: dict[str, Any] = PrivateAttr(default_factory=dict)

    @property
    def progress_percent(self) -> float:
        """返回当前任务记录对应的进度百分比。"""
        return compute_progress_percent(
            self.status,
            self.completed_steps,
            self.total_steps,
        )

    @property
    def result(self) -> dict[str, Any]:
        """返回任务执行结果字典（若尚未完成则为空字典）。"""
        return dict(self._result)


class TaskEvent(BaseModel):
    """通过 SSE 实时推送的任务状态与进度快照事件。"""

    model_config = ConfigDict(extra="ignore")

    task_id: str
    status: TaskStatus
    stage_name: str = ""
    completed_steps: int = 0
    total_steps: int = 0
    progress_percent: float = 0.0
    current_message: str = ""
    token_usage: dict[str, int] = Field(default_factory=dict)
    error_message: str | None = None
