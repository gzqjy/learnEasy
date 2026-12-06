"""教材书架路由（归属系统设置：本地 PDF 导入、国家智慧教育平台同步、目录树管理与按需 AI 解析）。"""

from __future__ import annotations

from typing import Any

from urllib.parse import quote

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel

from app.ai.service import AIServiceError
from app.api.container import AppContainer, get_container
from app.infra.zxx_client import ZxxClientError

router = APIRouter(prefix="/api/textbooks", tags=["textbooks"])


class ManualChaptersBody(BaseModel):
    chapters: list[dict[str, Any]]
    student_id: str | None = None


class ZxxDownloadBody(BaseModel):
    content_id: str
    student_id: str | None = None


class PipelineConfigBody(BaseModel):
    auto_pipeline_enabled: bool | None = None
    concurrency: int | None = None


class PipelineRunBody(BaseModel):
    student_id: str | None = None
    mode: str = "incremental"
    force_toc: bool = False
    grade: str | None = None
    textbook_ids: list[str] | None = None


@router.get("")
async def list_textbooks(
    grade: str | None = None,
    c: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    return {"items": c.textbooks.list_textbooks(grade=grade)}


# ---------- 教材全自动流水线（目录识别 -> 逐单元解析 -> 知识点梳理 -> 难点提高） ----------


@router.get("/pipeline/config")
async def get_pipeline_config(c: AppContainer = Depends(get_container)) -> dict[str, Any]:
    return c.pipeline.get_pipeline_config()


@router.put("/pipeline/config")
async def update_pipeline_config(
    body: PipelineConfigBody,
    c: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    return c.pipeline.set_pipeline_config(
        auto_pipeline_enabled=body.auto_pipeline_enabled,
        concurrency=body.concurrency,
    )


@router.get("/pipeline/jobs")
async def list_pipeline_jobs(
    textbook_id: str | None = None,
    student_id: str | None = None,
    limit: int = 30,
    c: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    return c.pipeline.list_jobs_overview(textbook_id=textbook_id, student_id=student_id, limit=limit)


@router.post("/pipeline/run-all")
async def run_all_textbooks_pipeline(
    body: PipelineRunBody | None = None,
    c: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    req = body or PipelineRunBody()
    return c.pipeline.enqueue_all(
        student_id=req.student_id,
        mode=req.mode,
        force_toc=req.force_toc,
        grade=req.grade,
        textbook_ids=req.textbook_ids,
    )


@router.post("/{textbook_id}/pipeline/run")
async def run_textbook_pipeline(
    textbook_id: str,
    body: PipelineRunBody | None = None,
    c: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    req = body or PipelineRunBody()
    try:
        job = c.pipeline.enqueue(
            textbook_id,
            student_id=req.student_id,
            trigger_reason="manual",
            mode=req.mode,
            force_toc=req.force_toc,
            respect_auto_setting=False,
        )
        return {"job": job}
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post("/pipeline/jobs/cancel-all")
async def cancel_all_pipeline_jobs(c: AppContainer = Depends(get_container)) -> dict[str, Any]:
    return {"cancelled_count": c.pipeline.cancel_all_active_jobs()}


@router.post("/pipeline/jobs/clear")
async def clear_finished_pipeline_jobs(c: AppContainer = Depends(get_container)) -> dict[str, Any]:
    return {"deleted_count": c.pipeline.clear_finished_jobs()}


@router.post("/pipeline/jobs/{job_id}/cancel")
async def cancel_pipeline_job(
    job_id: str,
    c: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    try:
        return {"job": c.pipeline.cancel_job(job_id)}
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.get("/{textbook_id}")
async def get_textbook(textbook_id: str, c: AppContainer = Depends(get_container)) -> dict[str, Any]:
    try:
        return c.textbooks.get_textbook(textbook_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.get("/{textbook_id}/file")
async def get_textbook_pdf_file(textbook_id: str, c: AppContainer = Depends(get_container)) -> FileResponse:
    try:
        pdf_path, filename = c.textbooks.get_textbook_file_path(textbook_id)
    except (KeyError, FileNotFoundError) as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return FileResponse(
        path=str(pdf_path),
        media_type="application/pdf",
        headers={"Content-Disposition": f"inline; filename*=UTF-8''{quote(filename)}"},
    )


@router.get("/{textbook_id}/pages/{page_no}/image")
async def get_textbook_page_image(
    textbook_id: str,
    page_no: int,
    dpi: int = 140,
    c: AppContainer = Depends(get_container),
) -> Response:
    try:
        img_bytes = c.textbooks.render_page_image(textbook_id, page_no, dpi=dpi)
    except (KeyError, FileNotFoundError) as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return Response(
        content=img_bytes,
        media_type="image/jpeg",
        headers={"Cache-Control": "public, max-age=3600"},
    )


@router.get("/{textbook_id}/pages/{page_no}")
async def get_textbook_page_info(
    textbook_id: str,
    page_no: int,
    c: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    try:
        return c.textbooks.get_page_preview_info(textbook_id, page_no)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.delete("/{textbook_id}")
async def delete_textbook(textbook_id: str, c: AppContainer = Depends(get_container)) -> dict[str, Any]:
    c.pipeline.cancel_for_textbook(textbook_id)
    c.textbooks.delete_textbook(textbook_id)
    return {"deleted": True}


@router.post("/upload")
async def upload_local_pdf(
    file: UploadFile = File(...),
    title: str = Form(""),
    stage: str = Form("junior"),
    grade: str = Form(""),
    term: str = Form(""),
    subject: str = Form("数学"),
    publisher: str = Form(""),
    student_id: str = Form(""),
    c: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    pdf_bytes = await file.read()
    final_title = title.strip() or (file.filename or "未命名教材").rsplit(".", 1)[0]
    try:
        book = await c.textbooks.ingest_pdf_bytes(
            pdf_bytes,
            title=final_title,
            stage=stage,
            grade=grade,
            term=term,
            subject=subject,
            publisher=publisher,
            source_type="local",
        )
        is_updated_book = bool(book.get("book_updated"))
        book["pipeline_job"] = c.pipeline.enqueue(
            book["id"],
            student_id=student_id or None,
            trigger_reason="book_update" if is_updated_book else "upload",
            mode="sync_diff" if is_updated_book else "incremental",
            respect_auto_setting=True,
        )
        return book
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/{textbook_id}/update-pdf")
async def update_textbook_pdf(
    textbook_id: str,
    file: UploadFile = File(...),
    title: str = Form(""),
    student_id: str = Form(""),
    c: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    """上传新版教材 PDF：仅重新解析变动页，并自动以差异同步模式增补新增知识点、删除已减少知识点。"""
    pdf_bytes = await file.read()
    try:
        book = await c.textbooks.update_textbook_pdf(textbook_id, pdf_bytes, title=title or None)
        if book.get("book_updated"):
            book["pipeline_job"] = c.pipeline.enqueue(
                textbook_id,
                student_id=student_id or None,
                trigger_reason="book_update",
                mode="sync_diff",
                respect_auto_setting=True,
            )
        return book
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/{textbook_id}/toc/ai")
async def extract_toc_with_ai(
    textbook_id: str,
    student_id: str | None = None,
    c: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    try:
        book = await c.textbooks.extract_toc_with_ai(textbook_id)
        book["pipeline_job"] = c.pipeline.enqueue(
            textbook_id,
            student_id=student_id,
            trigger_reason="toc_ai",
            mode="incremental",
            respect_auto_setting=True,
        )
        return book
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except (AIServiceError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.put("/{textbook_id}/chapters")
async def save_manual_chapters(
    textbook_id: str,
    body: ManualChaptersBody,
    c: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    try:
        book = c.textbooks.save_manual_chapters(textbook_id, body.chapters)
        book["pipeline_job"] = c.pipeline.enqueue(
            textbook_id,
            student_id=body.student_id,
            trigger_reason="toc_manual",
            mode="incremental",
            respect_auto_setting=True,
        )
        return book
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post("/chapters/{chapter_id}/parse")
async def parse_chapter(
    chapter_id: str,
    force: bool = False,
    c: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    try:
        return await c.textbooks.parse_chapter_on_demand(chapter_id, force=force)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except (AIServiceError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/{textbook_id}/parse-all")
async def parse_all_units(textbook_id: str, c: AppContainer = Depends(get_container)) -> dict[str, Any]:
    try:
        return await c.textbooks.parse_all_units(textbook_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except (AIServiceError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


# ---------- 智慧教育平台公开目录同步与下载 ----------


@router.post("/zxx/sync")
async def sync_zxx_catalog(c: AppContainer = Depends(get_container)) -> dict[str, Any]:
    try:
        sync_res = await c.zxx_client.sync_catalog()
    except ZxxClientError as exc:
        raise HTTPException(status_code=400, detail={"code": exc.code, "message": exc.message}) from exc

    # 同步公开目录后自动巡检已入库的智慧教育平台教材：有新版 PDF 时自动静默更新并按开关触发差异同步
    auto_update: dict[str, Any] = {"checked": 0, "updated_count": 0, "updated_books": [], "skipped_auth": 0}
    try:
        auto_update = await c.textbooks.check_and_auto_update_zxx_books()
        for ub in auto_update.get("updated_books") or []:
            c.pipeline.enqueue(
                ub["id"],
                trigger_reason="book_update",
                mode="sync_diff",
                respect_auto_setting=True,
            )
    except Exception:
        pass
    return {**sync_res, "auto_update": auto_update}


@router.get("/zxx/filters")
async def get_zxx_catalog_filters(
    stage: str | None = None,
    grade: str | None = None,
    subject: str | None = None,
    publisher: str | None = None,
    c: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    return c.zxx_client.get_catalog_filters(
        stage=stage,
        grade=grade,
        subject=subject,
        publisher=publisher,
    )


@router.get("/zxx/search")
async def search_zxx_catalog(
    stage: str | None = None,
    grade: str | None = None,
    subject: str | None = None,
    publisher: str | None = None,
    term: str | None = None,
    keyword: str | None = None,
    limit: int = 120,
    offset: int = 0,
    c: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    return c.zxx_client.search_catalog_with_total(
        stage=stage,
        grade=grade,
        subject=subject,
        publisher=publisher,
        term=term,
        keyword=keyword,
        limit=limit,
        offset=offset,
    )


@router.post("/zxx/download")
async def download_zxx_textbook(body: ZxxDownloadBody, c: AppContainer = Depends(get_container)) -> dict[str, Any]:
    try:
        book = await c.textbooks.ingest_from_zxx(body.content_id)
        is_updated_book = bool(book.get("book_updated"))
        book["pipeline_job"] = c.pipeline.enqueue(
            book["id"],
            student_id=body.student_id,
            trigger_reason="book_update" if is_updated_book else "zxx_download",
            mode="sync_diff" if is_updated_book else "incremental",
            respect_auto_setting=True,
        )
        return book
    except ZxxClientError as exc:
        raise HTTPException(
            status_code=400,
            detail={"code": exc.code, "message": exc.message, "preview_url": exc.preview_url},
        ) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
