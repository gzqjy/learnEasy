"""六大板块知识点讲义生成/编辑/回滚/导出与配图资产管理（含 SVG 消毒）路由。"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Literal

from fastapi import (
    APIRouter,
    Body,
    Depends,
    File,
    Form,
    HTTPException,
    Query,
    Response,
    UploadFile,
)
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict

from app.api.deps import (
    AppContainer,
    build_artifact_response,
    get_container,
    list_dict_response,
)
from app.diagram import FigureOwnerType, SVGSanitizationError

router = APIRouter(prefix="/api", tags=["knowledge"])


class GenerateKnowledgeRequest(BaseModel):
    """知识点讲义生成请求体。"""

    model_config = ConfigDict(extra="ignore")

    granularity: Literal["unit", "lesson"] = "unit"


class AttachSvgRequest(BaseModel):
    """矢量 SVG 配图绑定与 XSS 消毒请求体。"""

    model_config = ConfigDict(extra="ignore")

    owner_type: FigureOwnerType
    owner_id: str
    svg_content: str | None = None
    raw_svg: str | None = None
    caption: str = ""
    width_percent: int = 60


def _sync_question_figure_status(
    container: AppContainer,
    owner_type: str,
    owner_id: str,
    *,
    preferred_status: str | None = None,
) -> None:
    """当配图归属题目存在时，同步更新 exam_questions.figure_status 以保持前后端状态一致。"""
    if owner_type != "question":
        return
    assets = container.diagram_manager.list_figures("question", owner_id)
    with container.db.connect() as conn:
        row = conn.execute(
            "SELECT id, figure_hint FROM exam_questions WHERE id = ?",
            (owner_id,),
        ).fetchone()
        if row is None:
            return
        if preferred_status == "uploaded" or any(
            a.get("source_type") == "upload" for a in assets
        ):
            next_status = "uploaded"
        elif any(a.get("source_type") == "svg" for a in assets):
            next_status = "svg_generated"
        elif str(row["figure_hint"] or "").strip():
            next_status = "needs_manual_image"
        else:
            next_status = "none"
        conn.execute(
            "UPDATE exam_questions SET figure_status = ? WHERE id = ?",
            (next_status, owner_id),
        )


@router.post("/units/{unit_id}/knowledge/generate")
async def generate_unit_knowledge(
    unit_id: str,
    sync: bool = Query(default=False),
    granularity: Literal["unit", "lesson"] | None = Query(default=None),
    body: GenerateKnowledgeRequest | None = Body(default=None),
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    """为指定单元生成六大板块知识点讲义（支持异步任务或 ?sync=true 同步返回）。"""
    unit_ctx = container.knowledge_engine._fetch_unit_context(unit_id)
    effective_granularity: Literal["unit", "lesson"] = (
        granularity
        if granularity is not None
        else (body.granularity if body is not None else "unit")
    )

    if sync:
        return await container.knowledge_engine.generate_guide(
            unit_ctx["unit_id"], granularity=effective_granularity
        )

    task_id = container.task_manager.submit_task(
        "knowledge_generate",
        unit_ctx["unit_id"],
        {"unit_id": unit_ctx["unit_id"], "granularity": effective_granularity},
        stage_name="knowledge_generate",
    )
    return {
        "task_id": task_id,
        "status": "pending",
        "unit_id": unit_ctx["unit_id"],
    }


@router.get("/units/{unit_id}/knowledge")
async def get_unit_knowledge(
    unit_id: str,
    granularity: Literal["unit", "lesson"] | None = Query(default=None),
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    """获取指定单元生效中的六大板块知识点讲义（优先返回用户已修订版）。"""
    unit_ctx = container.knowledge_engine._fetch_unit_context(unit_id)
    guide = container.knowledge_engine.get_guide(
        unit_ctx["unit_id"], granularity=granularity
    )
    if guide is None:
        raise HTTPException(
            status_code=404,
            detail=f"单元 '{unit_ctx['unit_title']}' 尚未生成知识点讲义",
        )
    return guide


@router.get("/knowledge/{guide_id}")
async def get_knowledge_by_id(
    guide_id: str,
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    """按讲义主键 ID 查询知识点讲义详情。"""
    guide = container.knowledge_engine.get_guide_by_id(guide_id)
    if guide is None:
        raise HTTPException(status_code=404, detail=f"知识点讲义不存在: {guide_id}")
    return guide


@router.put("/knowledge/{guide_id}")
async def update_knowledge_guide(
    guide_id: str,
    payload: dict[str, Any],
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    """在线修订知识点讲义六大板块内容（自动保存上一版本快照并递增版本号）。"""
    if not isinstance(payload, dict) or not payload:
        raise ValueError("讲义修订请求体不能为空")
    sections_data = (
        payload["sections"]
        if "sections" in payload and isinstance(payload["sections"], dict)
        else payload
    )
    return container.knowledge_engine.update_guide(guide_id, sections_data)


@router.post("/knowledge/{guide_id}/rollback")
async def rollback_knowledge_guide(
    guide_id: str,
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    """从上一历史快照执行单步回滚，还原讲义内容。"""
    return container.knowledge_engine.rollback_guide(guide_id)


@router.get("/knowledge/{guide_id}/export")
async def export_knowledge_guide(
    guide_id: str,
    fmt: str = Query(default="md", alias="format"),
    container: AppContainer = Depends(get_container),
) -> FileResponse:
    """将六大板块知识点讲义导出为 PDF、Word (docx) 或 Markdown 文件流。"""
    artifact = container.document_exporter.export_knowledge(guide_id, fmt)  # type: ignore[arg-type]
    return build_artifact_response(artifact)


@router.post("/figures/upload")
async def upload_figure_image(
    owner_type: FigureOwnerType = Form(...),
    owner_id: str = Form(...),
    caption: str = Form(default=""),
    width_percent: int = Form(default=60),
    file: UploadFile = File(...),
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    """上传本地 PNG/JPEG/WEBP/GIF 配图文件，经魔数校验后原子落盘并入库。"""
    content = await file.read()
    asset = container.diagram_manager.attach_uploaded_image(
        owner_type=owner_type,
        owner_id=owner_id,
        filename=file.filename or "figure.png",
        content=content,
        caption=caption,
        width_percent=width_percent,
    )
    _sync_question_figure_status(
        container, asset["owner_type"], asset["owner_id"], preferred_status="uploaded"
    )
    return asset


@router.post("/figures/svg")
async def attach_svg_figure(
    body: AttachSvgRequest,
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    """将矢量 SVG 配图经 XML DOM 白名单消毒（防 XSS/XXE）后入库。"""
    svg_text = body.svg_content if body.svg_content is not None else body.raw_svg
    if svg_text is None:
        raise SVGSanitizationError("缺少待消毒的 svg_content 内容")
    asset = container.diagram_manager.attach_svg_figure(
        owner_type=body.owner_type,
        owner_id=body.owner_id,
        raw_svg=svg_text,
        caption=body.caption,
        width_percent=body.width_percent,
    )
    _sync_question_figure_status(container, asset["owner_type"], asset["owner_id"])
    return asset


@router.get("/figures")
async def list_figures(
    owner_type: str = Query(...),
    owner_id: str = Query(...),
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    """按归属对象类型与 ID 查询关联的全部配图资产。"""
    items = container.diagram_manager.list_figures(owner_type, owner_id)
    return list_dict_response(items)


@router.delete("/figures/{asset_id}")
async def delete_figure(
    asset_id: str,
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    """删除配图资产记录及关联的本地图片文件。"""
    asset = container.diagram_manager.get_figure(asset_id)
    if asset is None:
        raise HTTPException(status_code=404, detail=f"配图资产不存在: {asset_id}")
    deleted = container.diagram_manager.delete_figure(asset_id)
    _sync_question_figure_status(container, asset["owner_type"], asset["owner_id"])
    return {"deleted": deleted, "id": asset_id}


@router.get("/figures/{asset_id}/file")
async def get_figure_file(
    asset_id: str,
    container: AppContainer = Depends(get_container),
) -> Response:
    """获取配图文件流（本地上传图片返回对应图像文件，SVG 返回 image/svg+xml）。"""
    asset = container.diagram_manager.get_figure(asset_id)
    if asset is None:
        raise HTTPException(status_code=404, detail=f"配图资产不存在: {asset_id}")

    if asset["source_type"] == "svg" and asset["svg_content"]:
        return Response(content=asset["svg_content"], media_type="image/svg+xml")

    raw_path = str(asset["file_path"] or "").strip()
    if not raw_path:
        raise HTTPException(status_code=404, detail=f"配图资产文件不存在: {asset_id}")

    figures_dir = container.diagram_manager._resolve_figures_dir()
    candidate = Path(raw_path).resolve()
    if not candidate.is_relative_to(figures_dir) or not candidate.is_file():
        raise HTTPException(status_code=404, detail=f"配图本地文件缺失或路径非法: {asset_id}")

    return FileResponse(path=str(candidate))
