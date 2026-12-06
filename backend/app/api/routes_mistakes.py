"""模块 4：错题收集、FSRS 动态间隔复习、AI 变式题验证与错题巩固卷导出路由。"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel

from app.ai.service import AIServiceError
from app.api.container import AppContainer, get_container
from app.infra.chrome_pdf import PdfRenderError

router = APIRouter(prefix="/api/mistakes", tags=["mistakes"])


class CreateMistakeBody(BaseModel):
    student_id: str | None = None
    textbook_id: str | None = None
    chapter_id: str | None = None
    knowledge_point: str = "综合知识点"
    stem_md: str
    options: list[str] | None = None
    correct_answer_md: str = ""
    analysis_md: str = ""
    student_answer_md: str = ""
    error_reason: str = "概念不清"


class SubmitReviewBody(BaseModel):
    rating: int
    review_mode: str = "original"
    student_response_md: str = ""


class GenerateVariantBody(BaseModel):
    force: bool = False


class ExportMistakesPdfBody(BaseModel):
    student_id: str | None = None
    mistake_ids: list[str] | None = None
    due_only: bool = False
    title: str = "错题巩固重做卷"
    include_answers: bool = False


@router.get("")
async def list_mistakes(
    student_id: str | None = None,
    textbook_id: str | None = None,
    state: str | None = None,
    due_only: bool = False,
    knowledge_point: str | None = None,
    c: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    stu = c.students.get_student(student_id)
    items = c.mistakes.list_mistakes(
        student_id=stu["id"],
        textbook_id=textbook_id,
        state=state,
        due_only=due_only,
        knowledge_point=knowledge_point,
    )
    return {"items": items}


@router.get("/overview")
async def get_mistakes_overview(
    student_id: str | None = None,
    textbook_id: str | None = None,
    c: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    stu = c.students.get_student(student_id)
    return c.mistakes.get_mastery_overview(stu["id"], textbook_id)


@router.post("")
async def create_mistake(body: CreateMistakeBody, c: AppContainer = Depends(get_container)) -> dict[str, Any]:
    stu = c.students.get_student(body.student_id)
    try:
        m = c.mistakes.add_mistake(
            student_id=stu["id"],
            textbook_id=body.textbook_id,
            chapter_id=body.chapter_id,
            knowledge_point=body.knowledge_point,
            stem_md=body.stem_md,
            options=body.options,
            correct_answer_md=body.correct_answer_md,
            analysis_md=body.analysis_md,
            student_answer_md=body.student_answer_md,
            error_reason=body.error_reason,
            source_type="manual",
        )
        return {"mistake": m}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/{mistake_id}")
async def get_mistake(mistake_id: str, c: AppContainer = Depends(get_container)) -> dict[str, Any]:
    try:
        return {"mistake": c.mistakes.get_mistake(mistake_id)}
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.delete("/{mistake_id}")
async def delete_mistake(mistake_id: str, c: AppContainer = Depends(get_container)) -> dict[str, Any]:
    c.mistakes.delete_mistake(mistake_id)
    return {"deleted": True}


@router.post("/{mistake_id}/review")
async def submit_mistake_review(
    mistake_id: str,
    body: SubmitReviewBody,
    c: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    try:
        return c.mistakes.submit_review(
            mistake_id,
            rating=body.rating,
            review_mode=body.review_mode,
            student_response_md=body.student_response_md,
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post("/{mistake_id}/variant")
async def generate_mistake_variant(
    mistake_id: str,
    body: GenerateVariantBody,
    c: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    try:
        variant = await c.mistakes.generate_variant_for_mistake(mistake_id, force=body.force)
        return {"variant": variant}
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except (AIServiceError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/export-pdf")
async def export_mistakes_sheet_pdf(
    body: ExportMistakesPdfBody,
    c: AppContainer = Depends(get_container),
) -> FileResponse:
    stu = c.students.get_student(body.student_id)
    if body.mistake_ids:
        selected = []
        for mid in body.mistake_ids:
            try:
                selected.append(c.mistakes.get_mistake(mid))
            except KeyError:
                pass
    else:
        selected = c.mistakes.list_mistakes(student_id=stu["id"], due_only=body.due_only)

    if not selected:
        raise HTTPException(status_code=400, detail="没有可供导出的错题")
    try:
        exported = c.exporter.export_mistakes_sheet_pdf(
            title=body.title or "错题巩固重做卷",
            mistakes=selected,
            include_answers=body.include_answers,
        )
        return FileResponse(
            path=str(exported.file_path),
            media_type="application/pdf",
            filename=exported.download_name,
        )
    except PdfRenderError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc
