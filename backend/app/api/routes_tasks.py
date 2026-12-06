"""双维度统一后台任务中心路由（书本任务 / 试卷任务，插图修复融入书本与试卷，最新可操作，历史严格只读）。"""

from __future__ import annotations

import asyncio
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from app.ai.service import AIServiceError
from app.api.container import AppContainer, get_container

router = APIRouter(prefix="/api/tasks", tags=["tasks"])


class RepairEntityFiguresBody(BaseModel):
    entity_type: str = "exam"
    entity_id: str
    student_id: str | None = None


class RepairBookFiguresBody(BaseModel):
    student_id: str | None = None


class RedrawReportItemBody(BaseModel):
    entity_type: str = "exam"
    entity_id: str
    item_id: str = ""
    item_index: int = 0
    section: str = ""
    user_hint: str = ""
    student_id: str | None = None


class ClearTaskHistoryBody(BaseModel):
    category: str = "all"
    student_id: str | None = None


class AutoHealConfigBody(BaseModel):
    enabled: bool | None = None
    interval_seconds: int | None = None
    max_retries: int | None = None
    max_figures_per_sweep: int | None = None
    student_id: str | None = None


class AutoHealRunBody(BaseModel):
    force: bool = True
    reset_exhausted: bool = False
    student_id: str | None = None


@router.get("/overview")
async def get_tasks_overview(
    student_id: str | None = None,
    grade: str | None = None,
    c: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    return c.tasks.get_two_dimension_overview(student_id=student_id, grade=grade)


@router.post("/books/{textbook_id}/repair-figures")
async def repair_book_all_figures(
    textbook_id: str,
    body: RepairBookFiguresBody | None = None,
    c: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    """一键检测并修复指定教材下全部含图章节的知识点与难点插图（并发限流 2 路）。"""
    try:
        c.textbooks.get_textbook(textbook_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

    stu_id = body.student_id if body else None
    targets = c.tasks.list_book_figure_guide_ids(textbook_id, student_id=stu_id)
    kg_ids = targets["knowledge_guide_ids"]
    bg_ids = targets["breakthrough_guide_ids"]

    sem = asyncio.Semaphore(2)
    total_repaired = 0
    errors: list[str] = []

    async def _run_kg(gid: str) -> int:
        async with sem:
            try:
                res = await c.knowledge.repair_figures(gid, trigger_reason="book_figure_repair")
                return int(res.get("repaired_count") or 0)
            except Exception as exc:
                errors.append(f"知识点({gid}): {exc}")
                return 0

    async def _run_bg(gid: str) -> int:
        async with sem:
            try:
                res = await c.breakthrough.repair_figures(gid, trigger_reason="book_figure_repair")
                return int(res.get("repaired_count") or 0)
            except Exception as exc:
                errors.append(f"难点({gid}): {exc}")
                return 0

    counts = await asyncio.gather(*([_run_kg(i) for i in kg_ids] + [_run_bg(i) for i in bg_ids]))
    total_repaired = sum(counts)
    return {
        "ok": True,
        "total_guides": len(kg_ids) + len(bg_ids),
        "repaired_count": total_repaired,
        "errors": errors,
        "overview": c.tasks.get_two_dimension_overview(student_id=stu_id),
    }


@router.post("/runs/{run_id}/retry")
async def retry_latest_task_run(
    run_id: str,
    student_id: str | None = None,
    c: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    """对失败/中断或需重建的最新任务记录重新执行（按分类路由至组卷或插图修复服务）。"""
    try:
        run = c.tasks.get_run(run_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

    cat = run["category"]
    etype = run["entity_type"]
    eid = run["entity_id"]
    payload = run.get("payload") if isinstance(run.get("payload"), dict) else {}

    try:
        if cat == "exam_generate":
            exam_exists = True
            try:
                c.exams.get_exam(eid)
            except KeyError:
                exam_exists = False
            stu_id = str(payload.get("student_id") or run.get("student_id") or "")
            if not stu_id:
                stu_id = c.students.ensure_default_student()["id"]
            tb_id = str(payload.get("textbook_id") or run.get("textbook_id") or "")
            if not tb_id:
                raise ValueError("该任务缺少教材 ID，无法重新生成")
            exam = await c.exams.generate_exam(
                student_id=stu_id,
                textbook_id=tb_id,
                exam_type=str(payload.get("exam_type") or "unit"),
                chapter_ids=payload.get("chapter_ids") if isinstance(payload.get("chapter_ids"), list) else None,
                title=str(payload.get("title") or ("" if exam_exists else run.get("entity_title") or "")),
                difficulty=str(payload.get("difficulty") or "balanced"),
                question_count=payload.get("question_count"),
                weak_point_weighted=bool(payload.get("weak_point_weighted", True)),
                qr_mode=payload.get("qr_mode"),
                trigger_reason="task_retry" if not exam_exists else "task_rebuild",
                reuse_entity_id=None if exam_exists else eid,
            )
            return {"ok": True, "exam": exam, "overview": c.tasks.get_two_dimension_overview(student_id=student_id)}

        if cat == "figure_repair":
            if etype == "exam":
                res = await c.exams.repair_missing_figures(eid, trigger_reason="task_retry")
                return {"ok": True, **res, "overview": c.tasks.get_two_dimension_overview(student_id=student_id)}
            if etype == "knowledge_guide":
                res = await c.knowledge.repair_figures(eid, trigger_reason="task_retry")
                return {"ok": True, **res, "overview": c.tasks.get_two_dimension_overview(student_id=student_id)}
            if etype == "breakthrough_guide":
                res = await c.breakthrough.repair_figures(eid, trigger_reason="task_retry")
                return {"ok": True, **res, "overview": c.tasks.get_two_dimension_overview(student_id=student_id)}
        raise ValueError(f"不支持重试的任务类型: {cat}/{etype}")
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except (AIServiceError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/figures/repair")
async def trigger_entity_figure_repair(
    body: RepairEntityFiguresBody,
    c: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    """对指定试卷或单个章节的知识点/难点讲义主动触发插图视觉检测修复。"""
    try:
        if body.entity_type == "exam":
            res = await c.exams.repair_missing_figures(body.entity_id, trigger_reason="task_center_repair")
        elif body.entity_type == "knowledge_guide":
            res = await c.knowledge.repair_figures(body.entity_id, trigger_reason="task_center_repair")
        elif body.entity_type == "breakthrough_guide":
            res = await c.breakthrough.repair_figures(body.entity_id, trigger_reason="task_center_repair")
        else:
            raise ValueError(f"不支持的实体类型: {body.entity_type}")
        return {"ok": True, **res, "overview": c.tasks.get_two_dimension_overview(student_id=body.student_id)}
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except (AIServiceError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/figures/redraw-item")
async def redraw_entity_figure_item(
    body: RedrawReportItemBody,
    c: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    """直接从书本/试卷最新修复报告卡片的某一行，定向重绘对应单题/单条插图。"""
    try:
        if body.entity_type == "exam":
            res = await c.exams.redraw_question_figure(
                body.entity_id,
                body.item_id,
                user_hint=body.user_hint,
                trigger_reason="task_report_redraw",
            )
        elif body.entity_type == "knowledge_guide":
            res = await c.knowledge.redraw_figure(
                body.entity_id,
                section=body.section or "concepts",
                item_index=body.item_index,
                user_hint=body.user_hint,
                trigger_reason="task_report_redraw",
            )
        elif body.entity_type == "breakthrough_guide":
            res = await c.breakthrough.redraw_figure(
                body.entity_id,
                section=body.section or "practices",
                item_index=body.item_index,
                user_hint=body.user_hint,
                trigger_reason="task_report_redraw",
            )
        else:
            raise ValueError(f"不支持的实体类型: {body.entity_type}")
        return {"ok": True, **res, "overview": c.tasks.get_two_dimension_overview(student_id=body.student_id)}
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except (AIServiceError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/runs/clear")
async def clear_task_history(
    body: ClearTaskHistoryBody,
    c: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    """清理历史只读记录（保留每个实体的最新一条记录及所有运行中记录）。"""
    out = c.tasks.clear_history_runs(category=body.category, student_id=body.student_id)
    return {**out, "overview": c.tasks.get_two_dimension_overview(student_id=body.student_id)}


@router.get("/auto-heal")
async def get_auto_heal_status(c: AppContainer = Depends(get_container)) -> dict[str, Any]:
    return {"auto_heal": c.auto_heal.get_status()}


@router.put("/auto-heal")
async def update_auto_heal_config(
    body: AutoHealConfigBody,
    c: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    c.auto_heal.update_config(
        enabled=body.enabled,
        interval_seconds=body.interval_seconds,
        max_retries=body.max_retries,
        max_figures_per_sweep=body.max_figures_per_sweep,
    )
    return {
        "auto_heal": c.auto_heal.get_status(),
        "overview": c.tasks.get_two_dimension_overview(student_id=body.student_id),
    }


@router.post("/auto-heal/run-now")
async def run_auto_heal_now(
    body: AutoHealRunBody | None = None,
    c: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    """立即执行一次后台任务异常自愈巡检（含书本失败重试/中断续跑、失败组卷重出、异常插图修复）。"""
    req = body or AutoHealRunBody()
    res = await c.auto_heal.run_once(force=req.force, reset_exhausted=req.reset_exhausted)
    return {
        **res,
        "overview": c.tasks.get_two_dimension_overview(student_id=req.student_id),
    }
