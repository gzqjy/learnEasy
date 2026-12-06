"""模块 2：难点提高路由（重难点模型、通法陷阱、梯度变式练习与错题联动）。"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel

from app.ai.service import AIServiceError
from app.api.container import AppContainer, get_container
from app.infra.chrome_pdf import PdfRenderError

router = APIRouter(prefix="/api/breakthrough", tags=["breakthrough"])


class GenerateBreakthroughBody(BaseModel):
    student_id: str | None = None
    chapter_id: str
    target_weak_points: bool = True
    force: bool = False


class SendPracticeMistakeBody(BaseModel):
    student_answer_md: str = ""
    error_reason: str = "思路卡壳"


class RedrawBreakthroughFigureBody(BaseModel):
    section: str
    item_index: int
    user_hint: str = ""


@router.get("")
async def get_breakthrough_guide(
    chapter_id: str,
    student_id: str | None = None,
    c: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    stu = c.students.get_student(student_id)
    guide = c.breakthrough.get_guide(stu["id"], chapter_id)
    return {"guide": guide}


@router.post("/generate")
async def generate_breakthrough_guide(
    body: GenerateBreakthroughBody,
    c: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    stu = c.students.get_student(body.student_id)
    try:
        guide = await c.breakthrough.generate_guide(
            student_id=stu["id"],
            chapter_id=body.chapter_id,
            target_weak_points=body.target_weak_points,
            force=body.force,
        )
        return {"guide": guide}
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except (AIServiceError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/{guide_id}/practices/{practice_id}/to-mistake")
async def practice_to_mistake(
    guide_id: str,
    practice_id: str,
    body: SendPracticeMistakeBody,
    c: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    try:
        mistake = c.breakthrough.send_practice_to_mistakes(
            guide_id,
            practice_id,
            student_answer_md=body.student_answer_md,
            error_reason=body.error_reason,
        )
        return {"mistake": mistake}
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post("/{guide_id}/repair-figures")
async def repair_breakthrough_figures(
    guide_id: str,
    c: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    try:
        return await c.breakthrough.repair_figures(guide_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except (AIServiceError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/{guide_id}/redraw-figure")
async def redraw_breakthrough_figure(
    guide_id: str,
    body: RedrawBreakthroughFigureBody,
    c: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    try:
        return await c.breakthrough.redraw_figure(
            guide_id,
            section=body.section,
            item_index=body.item_index,
            user_hint=body.user_hint,
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except (AIServiceError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/{guide_id}/pdf")
async def export_breakthrough_pdf(guide_id: str, c: AppContainer = Depends(get_container)) -> FileResponse:
    try:
        guide = c.breakthrough.get_guide_by_id(guide_id)
        book_title = ""
        try:
            book_title = c.textbooks.get_textbook(guide["textbook_id"])["title"]
        except KeyError:
            pass
        exported = c.exporter.export_breakthrough_pdf(guide, book_title=book_title)
        return FileResponse(
            path=str(exported.file_path),
            media_type="application/pdf",
            filename=exported.download_name,
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except PdfRenderError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc
