"""模块 1：知识点梳理路由。"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel

from app.ai.service import AIServiceError
from app.api.container import AppContainer, get_container
from app.infra.chrome_pdf import PdfRenderError

router = APIRouter(prefix="/api/knowledge", tags=["knowledge"])


class GenerateKnowledgeBody(BaseModel):
    student_id: str | None = None
    chapter_id: str
    force: bool = False


class UpdateMasteryBody(BaseModel):
    concept_key: str
    status: str


class RedrawGuideFigureBody(BaseModel):
    section: str
    item_index: int
    user_hint: str = ""


@router.get("")
async def get_knowledge_guide(
    chapter_id: str,
    student_id: str | None = None,
    c: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    stu = c.students.get_student(student_id)
    guide = c.knowledge.get_guide(stu["id"], chapter_id)
    return {"guide": guide}


@router.post("/generate")
async def generate_knowledge_guide(
    body: GenerateKnowledgeBody,
    c: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    stu = c.students.get_student(body.student_id)
    try:
        guide = await c.knowledge.generate_guide(
            student_id=stu["id"],
            chapter_id=body.chapter_id,
            force=body.force,
        )
        return {"guide": guide}
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except (AIServiceError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.put("/{guide_id}/mastery")
async def update_concept_mastery(
    guide_id: str,
    body: UpdateMasteryBody,
    c: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    try:
        guide = c.knowledge.update_concept_mastery(guide_id, body.concept_key, body.status)
        return {"guide": guide}
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post("/{guide_id}/repair-figures")
async def repair_knowledge_figures(
    guide_id: str,
    c: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    try:
        return await c.knowledge.repair_figures(guide_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except (AIServiceError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/{guide_id}/redraw-figure")
async def redraw_knowledge_figure(
    guide_id: str,
    body: RedrawGuideFigureBody,
    c: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    try:
        return await c.knowledge.redraw_figure(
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
async def export_knowledge_pdf(guide_id: str, c: AppContainer = Depends(get_container)) -> FileResponse:
    try:
        guide = c.knowledge.get_guide_by_id(guide_id)
        book_title = ""
        try:
            book_title = c.textbooks.get_textbook(guide["textbook_id"])["title"]
        except KeyError:
            pass
        exported = c.exporter.export_knowledge_pdf(guide, book_title=book_title)
        return FileResponse(
            path=str(exported.file_path),
            media_type="application/pdf",
            filename=exported.download_name,
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except PdfRenderError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc
