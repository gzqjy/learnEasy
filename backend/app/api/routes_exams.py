"""模块 3：试卷组卷与双模式答案二维码路由（含局域网手机解析与标错同步端点）。"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel

from app.ai.service import AIServiceError
from app.api.container import AppContainer, get_container
from app.infra.chrome_pdf import PdfRenderError

router = APIRouter(tags=["exams"])


class GenerateExamBody(BaseModel):
    student_id: str | None = None
    textbook_id: str
    exam_type: str = "unit"
    chapter_ids: list[str] | None = None
    title: str = ""
    difficulty: str = "balanced"
    question_count: int | None = None
    weak_point_weighted: bool = True
    qr_mode: str | None = None


class BackfillExamsBody(BaseModel):
    student_id: str | None = None
    textbook_id: str
    difficulty: str = "balanced"
    question_count: int = 10
    weak_point_weighted: bool = True
    qr_mode: str | None = None
    concurrency: int = 3


class UpdateQrModeBody(BaseModel):
    qr_mode: str


class MarkWrongBody(BaseModel):
    is_wrong: bool = True
    student_answer_md: str = ""
    error_reason: str = "概念不清"


class BatchWrongBody(BaseModel):
    items: list[dict[str, Any]]


class RedrawFigureBody(BaseModel):
    user_hint: str = ""


@router.get("/api/exams")
async def list_exams(
    student_id: str | None = None,
    textbook_id: str | None = None,
    c: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    stu = c.students.get_student(student_id)
    return {"items": c.exams.list_exams(stu["id"], textbook_id)}


@router.post("/api/exams/generate")
async def generate_exam(body: GenerateExamBody, c: AppContainer = Depends(get_container)) -> dict[str, Any]:
    stu = c.students.get_student(body.student_id)
    try:
        exam = await c.exams.generate_exam(
            student_id=stu["id"],
            textbook_id=body.textbook_id,
            exam_type=body.exam_type,
            chapter_ids=body.chapter_ids,
            title=body.title,
            difficulty=body.difficulty,
            question_count=body.question_count,
            weak_point_weighted=body.weak_point_weighted,
            qr_mode=body.qr_mode,
        )
        return {"exam": exam}
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except (AIServiceError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/api/exams/backfill")
async def backfill_unit_exams(body: BackfillExamsBody, c: AppContainer = Depends(get_container)) -> dict[str, Any]:
    stu = c.students.get_student(body.student_id)
    try:
        return await c.exams.backfill_unit_exams(
            student_id=stu["id"],
            textbook_id=body.textbook_id,
            difficulty=body.difficulty,
            question_count=body.question_count,
            weak_point_weighted=body.weak_point_weighted,
            qr_mode=body.qr_mode,
            concurrency=body.concurrency,
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except (AIServiceError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/api/exams/{exam_id}")
async def get_exam(exam_id: str, c: AppContainer = Depends(get_container)) -> dict[str, Any]:
    try:
        return {"exam": c.exams.get_exam(exam_id)}
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.delete("/api/exams/{exam_id}")
async def delete_exam(exam_id: str, c: AppContainer = Depends(get_container)) -> dict[str, Any]:
    c.exams.delete_exam(exam_id)
    return {"deleted": True}


@router.post("/api/exams/{exam_id}/repair-figures")
async def repair_exam_figures(exam_id: str, c: AppContainer = Depends(get_container)) -> dict[str, Any]:
    try:
        return await c.exams.repair_missing_figures(exam_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except (AIServiceError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/api/exams/{exam_id}/questions/{question_id}/redraw-figure")
async def redraw_exam_question_figure(
    exam_id: str,
    question_id: str,
    body: RedrawFigureBody,
    c: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    try:
        return await c.exams.redraw_question_figure(exam_id, question_id, user_hint=body.user_hint)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except (AIServiceError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.put("/api/exams/{exam_id}/qr-mode")
async def update_exam_qr_mode(
    exam_id: str,
    body: UpdateQrModeBody,
    c: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    try:
        return {"exam": c.exams.update_qr_mode(exam_id, body.qr_mode)}
    except (KeyError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/api/exams/{exam_id}/questions/{question_id}/figure")
async def upload_question_figure(
    exam_id: str,
    question_id: str,
    file: UploadFile = File(...),
    c: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    data = await file.read()
    try:
        exam = c.exams.attach_question_image(exam_id, question_id, data, file.filename or "fig.png")
        return {"exam": exam}
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post("/api/exams/{exam_id}/questions/{question_id}/wrong")
async def mark_exam_question_wrong(
    exam_id: str,
    question_id: str,
    body: MarkWrongBody,
    c: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    try:
        return c.exams.mark_question_wrong(
            exam_id,
            question_id,
            is_wrong=body.is_wrong,
            source_type="exam",
            student_answer_md=body.student_answer_md,
            error_reason=body.error_reason,
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post("/api/exams/{exam_id}/batch-wrong")
async def batch_mark_exam_wrong(
    exam_id: str,
    body: BatchWrongBody,
    c: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    try:
        return c.exams.batch_mark_wrong(exam_id, body.items, source_type="exam")
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post("/api/exams/{exam_id}/photo-check")
async def photo_check_exam(
    exam_id: str,
    file: UploadFile = File(...),
    auto_mark_wrong: bool = Form(False),
    c: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    data = await file.read()
    try:
        return await c.exams.photo_check_exam(
            exam_id,
            data,
            file.filename or "exam_check.jpg",
            auto_mark_wrong=auto_mark_wrong,
            source_type="exam",
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except (AIServiceError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/api/exams/{exam_id}/pdf")
async def export_exam_pdf(
    exam_id: str,
    variant: str = "student",
    qr_mode: str | None = None,
    c: AppContainer = Depends(get_container),
) -> FileResponse:
    try:
        exam = c.exams.get_exam(exam_id)
        qr_bundle = c.exams.build_qr_bundle(exam, qr_mode=qr_mode) if qr_mode else exam.get("qr")
        exported = c.exporter.export_exam_pdf(exam, variant=variant, qr_bundle=qr_bundle)
        return FileResponse(
            path=str(exported.file_path),
            media_type="application/pdf",
            filename=exported.download_name,
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except PdfRenderError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


# ---------- 移动端 H5 局域网扫码答案解析与标错同步端点 ----------


@router.get("/api/mobile/exams/{share_token}")
async def mobile_get_exam(share_token: str, c: AppContainer = Depends(get_container)) -> dict[str, Any]:
    try:
        exam = c.exams.get_exam_by_share_token(share_token)
        return {"exam": exam}
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post("/api/mobile/exams/{share_token}/questions/{question_id}/wrong")
async def mobile_mark_question_wrong(
    share_token: str,
    question_id: str,
    body: MarkWrongBody,
    c: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    try:
        exam = c.exams.get_exam_by_share_token(share_token)
        return c.exams.mark_question_wrong(
            exam["id"],
            question_id,
            is_wrong=body.is_wrong,
            source_type="exam_mobile",
            student_answer_md=body.student_answer_md,
            error_reason=body.error_reason,
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post("/api/mobile/exams/{share_token}/batch-wrong")
async def mobile_batch_mark_wrong(
    share_token: str,
    body: BatchWrongBody,
    c: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    try:
        exam = c.exams.get_exam_by_share_token(share_token)
        return c.exams.batch_mark_wrong(exam["id"], body.items, source_type="exam_mobile")
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post("/api/mobile/exams/{share_token}/photo-check")
async def mobile_photo_check_exam(
    share_token: str,
    file: UploadFile = File(...),
    auto_mark_wrong: bool = Form(False),
    c: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    data = await file.read()
    try:
        exam = c.exams.get_exam_by_share_token(share_token)
        return await c.exams.photo_check_exam(
            exam["id"],
            data,
            file.filename or "mobile_exam_check.jpg",
            auto_mark_wrong=auto_mark_wrong,
            source_type="exam_mobile",
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except (AIServiceError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
