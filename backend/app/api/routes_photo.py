"""全局「拍照讲解」与手机扫码拍照直传路由。"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from pydantic import BaseModel

from app.ai.service import AIServiceError
from app.api.container import AppContainer, get_container

router = APIRouter(tags=["photo"])


class CreatePhotoSessionBody(BaseModel):
    student_id: str | None = None
    textbook_id: str | None = None
    chapter_id: str | None = None
    mode: str = "single"
    explain_style: str = "socratic"


class AnalyzePhotoBody(BaseModel):
    mode: str | None = None
    explain_style: str | None = None


class ChatPhotoBody(BaseModel):
    message: str


class SavePhotoMistakesBody(BaseModel):
    selected_indices: list[int] | None = None
    error_reason: str = "思路卡壳"
    knowledge_point_override: str = ""


@router.get("/api/photo/sessions")
async def list_photo_sessions(
    student_id: str | None = None,
    c: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    stu = c.students.get_student(student_id)
    return {"items": c.photo.list_sessions(stu["id"])}


@router.post("/api/photo/sessions")
async def create_photo_session(
    body: CreatePhotoSessionBody,
    c: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    stu = c.students.get_student(body.student_id)
    session = c.photo.create_session(
        student_id=stu["id"],
        textbook_id=body.textbook_id,
        chapter_id=body.chapter_id,
        mode=body.mode,
        explain_style=body.explain_style,
    )
    return {"session": session}


@router.get("/api/photo/sessions/{session_id}")
async def get_photo_session(session_id: str, c: AppContainer = Depends(get_container)) -> dict[str, Any]:
    try:
        return {"session": c.photo.get_session(session_id)}
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post("/api/photo/sessions/{session_id}/upload")
async def upload_photo_image(
    session_id: str,
    file: UploadFile = File(...),
    mode: str | None = Form(None),
    explain_style: str | None = Form(None),
    c: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    data = await file.read()
    try:
        session = c.photo.attach_image(
            session_id,
            data,
            file.filename or "snap.jpg",
            mode=mode,
            explain_style=explain_style,
        )
        return {"session": session}
    except (KeyError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/api/photo/sessions/{session_id}/analyze")
async def analyze_photo_session(
    session_id: str,
    body: AnalyzePhotoBody,
    c: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    try:
        session = await c.photo.analyze_session(
            session_id,
            mode=body.mode,
            explain_style=body.explain_style,
        )
        return {"session": session}
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except (AIServiceError, ValueError, FileNotFoundError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/api/photo/sessions/{session_id}/chat")
async def chat_photo_session(
    session_id: str,
    body: ChatPhotoBody,
    c: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    try:
        session = await c.photo.follow_up_chat(session_id, body.message)
        return {"session": session}
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except (AIServiceError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/api/photo/sessions/{session_id}/to-mistakes")
async def save_photo_to_mistakes(
    session_id: str,
    body: SavePhotoMistakesBody,
    c: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    try:
        created = c.photo.save_to_mistakes(
            session_id,
            selected_indices=body.selected_indices,
            error_reason=body.error_reason,
            knowledge_point_override=body.knowledge_point_override,
        )
        return {"mistakes": created, "count": len(created)}
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


# ---------- 移动端 H5 手机扫码拍照直传端点 ----------


@router.get("/api/mobile/snap/{session_token}")
async def mobile_get_snap_session(session_token: str, c: AppContainer = Depends(get_container)) -> dict[str, Any]:
    try:
        return {"session": c.photo.get_session_by_token(session_token)}
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post("/api/mobile/snap/{session_token}/upload")
async def mobile_upload_snap_photo(
    session_token: str,
    file: UploadFile = File(...),
    mode: str | None = Form(None),
    auto_analyze: bool = Form(True),
    c: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    try:
        session = c.photo.get_session_by_token(session_token)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

    data = await file.read()
    session = c.photo.attach_image(session["id"], data, file.filename or "mobile_snap.jpg", mode=mode)
    if auto_analyze:
        try:
            session = await c.photo.analyze_session(session["id"], mode=mode)
        except Exception:
            # 即使视觉 AI 未配置或失败，照片已安全同步回电脑，返回最新会话状态给手机端
            session = c.photo.get_session(session["id"])
    return {"session": session}
