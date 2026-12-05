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
from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.api.deps import (
    AppContainer,
    build_artifact_response,
    get_container,
    list_dict_response,
)
from app.diagram import (
    CropBox,
    FigureOwnerType,
    PlotSpec,
    SVGSanitizationError,
    sanitize_svg,
)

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


class PdfCropRequest(BaseModel):
    """教材 PDF 原页归一化矩形裁图请求体（严格限定 DPI 范围防止内存暴涨）。"""

    model_config = ConfigDict(extra="ignore")

    textbook_id: str
    page_no: int = Field(..., ge=1)
    x0: float | None = None
    y0: float | None = None
    x1: float | None = None
    y1: float | None = None
    crop_box: dict[str, Any] | None = None
    bbox: dict[str, Any] | None = None
    owner_type: FigureOwnerType
    owner_id: str
    caption: str = ""
    width_percent: int = Field(default=60, ge=10, le=100)
    dpi: int | None = Field(default=None, ge=72, le=600)

    @field_validator("page_no", "width_percent", "dpi", mode="before")
    @classmethod
    def _reject_bool_ints(cls, value: Any) -> Any:
        if isinstance(value, bool):
            raise ValueError("整数字段不能为布尔值")
        return value

    def resolve_crop_box(self) -> CropBox:
        """提取并校验归一化裁剪矩形框（兼容扁平坐标与嵌套 crop_box/bbox）。"""
        flat_coords = (self.x0, self.y0, self.x1, self.y1)
        if all(val is not None for val in flat_coords):
            return CropBox(
                x0=self.x0,  # type: ignore[arg-type]
                y0=self.y0,  # type: ignore[arg-type]
                x1=self.x1,  # type: ignore[arg-type]
                y1=self.y1,  # type: ignore[arg-type]
            )
        if any(val is not None for val in flat_coords):
            raise ValueError("裁剪归一化坐标 x0、y0、x1、y1 必须完整提供")
        nested = self.crop_box if self.crop_box is not None else self.bbox
        if nested is not None:
            return CropBox.model_validate(nested)
        raise ValueError("请提供归一化裁剪矩形坐标 (x0, y0, x1, y1) 或 crop_box 对象")


class PlotSpecRequest(BaseModel):
    """声明式学科精准绘图（函数图像 / 统计图表 / 平面几何）请求体。"""

    model_config = ConfigDict(extra="ignore")

    spec: PlotSpec
    owner_type: FigureOwnerType
    owner_id: str
    output_format: Literal["svg", "png"] = "svg"
    caption: str = ""
    width_percent: int = Field(default=65, ge=10, le=100)


class PlotScriptRequest(BaseModel):
    """受控安全 Matplotlib 脚本绘图请求体。"""

    model_config = ConfigDict(extra="ignore")

    script: str
    owner_type: FigureOwnerType
    owner_id: str
    output_format: Literal["svg", "png"] = "svg"
    caption: str = ""
    width_percent: int = Field(default=65, ge=10, le=100)


class GenerateTopicReviewRequest(BaseModel):
    """跨单元/跨册期中期末总复习专题讲义生成请求体。"""

    model_config = ConfigDict(extra="ignore")

    title: str
    stage: str
    grade: str = ""
    subject: str
    unit_ids: list[str] = Field(default_factory=list)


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
        has_raster = any(
            a.get("source_type") in ("upload", "pdf_crop")
            or (
                a.get("source_type") == "script"
                and bool(str(a.get("file_path") or "").strip())
            )
            for a in assets
        )
        has_svg = any(
            a.get("source_type") == "svg"
            or (
                a.get("source_type") == "script"
                and bool(str(a.get("svg_content") or "").strip())
            )
            for a in assets
        )
        if preferred_status == "uploaded" or has_raster:
            next_status = "uploaded"
        elif has_svg:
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


@router.post("/figures/pdf-crop")
async def crop_figure_from_pdf(
    body: PdfCropRequest,
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    """按归一化矩形选区从教材 PDF 原页高清裁剪配图并绑定到指定题目/题组/讲义。"""
    crop_box = body.resolve_crop_box()
    asset = container.pdf_crop_manager.crop_page_region(
        body.textbook_id,
        body.page_no,
        crop_box,
        owner_type=body.owner_type,
        owner_id=body.owner_id,
        caption=body.caption,
        width_percent=body.width_percent,
        dpi=body.dpi,
    )
    _sync_question_figure_status(
        container, asset["owner_type"], asset["owner_id"], preferred_status="uploaded"
    )
    return asset


@router.post("/figures/plot-spec")
async def plot_figure_from_spec(
    body: PlotSpecRequest,
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    """根据声明式数学函数、统计图或平面几何规格在隔离沙箱精准绘图并入库。"""
    asset = container.plot_engine.render_spec_to_asset(
        body.spec,
        owner_type=body.owner_type,
        owner_id=body.owner_id,
        output_format=body.output_format,
        caption=body.caption,
        width_percent=body.width_percent,
    )
    _sync_question_figure_status(container, asset["owner_type"], asset["owner_id"])
    return asset


@router.post("/figures/plot-script")
async def plot_figure_from_script(
    body: PlotScriptRequest,
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    """经 AST 静态审查后在受限隔离沙箱执行 Matplotlib 脚本绘图并入库（拦截恶意脚本）。"""
    asset = container.plot_engine.render_controlled_script_to_asset(
        body.script,
        owner_type=body.owner_type,
        owner_id=body.owner_id,
        output_format=body.output_format,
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
    """获取配图文件流（位图返回对应图像文件，SVG/脚本矢量图经二次消毒返回 image/svg+xml）。"""
    asset = container.diagram_manager.get_figure(asset_id)
    if asset is None:
        raise HTTPException(status_code=404, detail=f"配图资产不存在: {asset_id}")

    svg_text = str(asset.get("svg_content") or "").strip()
    if asset["source_type"] in ("svg", "script") and svg_text:
        safe_svg = sanitize_svg(svg_text)
        return Response(
            content=safe_svg,
            media_type="image/svg+xml",
            headers={"X-Content-Type-Options": "nosniff"},
        )

    raw_path = str(asset["file_path"] or "").strip()
    if not raw_path:
        raise HTTPException(status_code=404, detail=f"配图资产文件不存在: {asset_id}")

    figures_dir = container.diagram_manager._resolve_figures_dir()
    candidate = Path(raw_path).resolve()
    if not candidate.is_relative_to(figures_dir) or not candidate.is_file():
        raise HTTPException(status_code=404, detail=f"配图本地文件缺失或路径非法: {asset_id}")

    return FileResponse(
        path=str(candidate),
        headers={"X-Content-Type-Options": "nosniff"},
    )


@router.get("/topic-reviews")
async def list_topic_reviews(
    stage: str | None = Query(default=None),
    subject: str | None = Query(default=None),
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    """按可选学段与学科筛选跨单元/跨册总复习专题讲义列表。"""
    items = container.knowledge_engine.list_topic_reviews(stage=stage, subject=subject)
    return list_dict_response(items)


@router.post("/topic-reviews")
async def generate_topic_review(
    body: GenerateTopicReviewRequest,
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    """跨同段同科多单元/多册生成期中期末总复习专题讲义并落库。"""
    return await container.knowledge_engine.generate_topic_review(
        title=body.title,
        stage=body.stage,
        grade=body.grade,
        subject=body.subject,
        unit_ids=body.unit_ids,
    )


@router.get("/topic-reviews/{review_id}")
async def get_topic_review_detail(
    review_id: str,
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    """按主键 ID 查询跨单元总复习专题讲义详情（不存在返回 404）。"""
    review = container.knowledge_engine.get_topic_review(review_id)
    if review is None:
        raise HTTPException(status_code=404, detail=f"专题讲义不存在: {review_id}")
    return review


@router.put("/topic-reviews/{review_id}")
async def update_topic_review(
    review_id: str,
    payload: dict[str, Any],
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    """在线修订跨单元总复习专题标题或六大板块内容（保存单步回滚快照并递增版本）。"""
    if not isinstance(payload, dict) or not payload:
        raise ValueError("专题讲义修订请求体不能为空")
    title_override: str | None = (
        str(payload["title"])
        if "title" in payload and payload["title"] is not None
        else None
    )
    if "sections" in payload and isinstance(payload["sections"], dict):
        sections_data = payload["sections"]
    else:
        sections_data = {k: v for k, v in payload.items() if k != "title"}
    return container.knowledge_engine.update_topic_review(
        review_id, sections_data, title=title_override
    )


@router.post("/topic-reviews/{review_id}/rollback")
async def rollback_topic_review(
    review_id: str,
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    """从上一历史快照执行单步回滚，还原跨单元总复习专题内容与标题。"""
    return container.knowledge_engine.rollback_topic_review(review_id)


@router.delete("/topic-reviews/{review_id}")
async def delete_topic_review(
    review_id: str,
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    """删除跨单元总复习专题讲义（不存在返回 404）。"""
    deleted = container.knowledge_engine.delete_topic_review(review_id)
    if not deleted:
        raise HTTPException(status_code=404, detail=f"专题讲义不存在: {review_id}")
    return {"deleted": True, "id": review_id}


@router.get("/topic-reviews/{review_id}/export")
async def export_topic_review(
    review_id: str,
    fmt: str = Query(default="md", alias="format"),
    container: AppContainer = Depends(get_container),
) -> FileResponse:
    """将跨单元总复习专题讲义导出为 PDF、Word (docx) 或 Markdown 文件流。"""
    artifact = container.document_exporter.export_topic_review(review_id, fmt)  # type: ignore[arg-type]
    return build_artifact_response(artifact)
