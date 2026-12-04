"""平台目录同步下载、本地教材上传扫描、目录切分与按需混合解析路由。"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Literal

from fastapi import APIRouter, Body, Depends, File, Form, Query, Response, UploadFile
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.api.deps import AppContainer, get_container, list_dict_response
from app.config import resolve_config_relative_path
from app.parser import TocNode
from app.parser.base import fetch_textbook_record
from app.sources.base import normalize_grade, normalize_subject

router = APIRouter(prefix="/api", tags=["textbooks"])


class PlatformDownloadRequest(BaseModel):
    """智慧教育平台教材下载请求体。"""

    model_config = ConfigDict(extra="ignore")

    content_id: str
    metadata_override: dict[str, Any] | None = None


class ScanLocalRequest(BaseModel):
    """本地配置目录扫描导入请求体。"""

    model_config = ConfigDict(extra="ignore")

    directory: str | None = None
    default_metadata: dict[str, Any] | None = None


class TocVlmRequest(BaseModel):
    """扫描版教材目录页视觉识别请求体。"""

    model_config = ConfigDict(extra="ignore")

    page_nos: list[int] = Field(default_factory=list)
    page_offset: int = 0


class UpdateParsedPageRequest(BaseModel):
    """人工修订单页解析 Markdown 请求体。"""

    model_config = ConfigDict(extra="ignore")

    markdown_content: str


class UnitParseRequest(BaseModel):
    """按单元触发按需解析请求体。"""

    model_config = ConfigDict(extra="ignore")

    force_reparse: bool = False


class ReparsePageRequest(BaseModel):
    """指定单页强制重解请求体。"""

    model_config = ConfigDict(extra="ignore")

    mode: Literal["auto", "text", "vlm"] = "vlm"


@router.post("/platform/sync")
async def sync_platform_catalog(
    container: AppContainer = Depends(get_container),
) -> dict[str, int]:
    """从国家中小学智慧教育平台公开目录同步教材元数据到本地缓存表。"""
    return await container.zxx_source.sync_catalog()


@router.get("/platform/catalog")
async def query_platform_catalog(
    stage: str | None = Query(default=None),
    grade: str | None = Query(default=None),
    term: str | None = Query(default=None),
    subject: str | None = Query(default=None),
    keyword: str | None = Query(default=None),
    district: str = Query(default="default"),
    only_tianjin_matched: bool = Query(default=False),
    only_latest_curriculum: bool = Query(default=False),
    limit: int = Query(default=100, ge=1, le=500),
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    """检索本地同步缓存的平台教材目录，结合天津教材版本匹配度与新课标年度排序。"""
    items = container.zxx_source.search_catalog(
        stage=stage,
        grade=grade,
        term=term,
        subject=subject,
        keyword=keyword,
        district=district,
        only_tianjin_matched=only_tianjin_matched,
        only_latest_curriculum=only_latest_curriculum,
        limit=limit,
    )
    return list_dict_response(items)


@router.post("/platform/download")
async def download_platform_textbook(
    body: PlatformDownloadRequest,
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    """使用合规凭据拉取平台教材 PDF 并校验去重入库；受限时返回结构化降级指引。"""
    return await container.zxx_source.download_textbook(
        body.content_id, metadata_override=body.metadata_override
    )


@router.get("/textbooks")
async def list_textbooks(
    stage: str | None = Query(default=None),
    grade: str | None = Query(default=None),
    subject: str | None = Query(default=None),
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    """查询本地已入库教材列表，支持学段、年级与学科筛选。"""
    norm_stage = (stage or "").strip() or None
    norm_grade = normalize_grade(grade) or None
    norm_subject = normalize_subject(subject) or None

    with container.db.connect() as conn:
        rows = conn.execute(
            "SELECT * FROM textbooks ORDER BY created_at DESC, rowid DESC"
        ).fetchall()

    items: list[dict[str, Any]] = []
    for row in rows:
        if norm_stage and str(row["stage"]) != norm_stage:
            continue
        if norm_grade and normalize_grade(str(row["grade"])) != norm_grade:
            continue
        if norm_subject and normalize_subject(str(row["subject"])) != norm_subject:
            continue
        items.append(
            {
                "id": str(row["id"]),
                "title": str(row["title"]),
                "stage": str(row["stage"]),
                "grade": str(row["grade"]),
                "term": str(row["term"]),
                "subject": str(row["subject"]),
                "publisher_version": str(row["publisher_version"]),
                "edition_year": str(row["edition_year"]),
                "source_type": str(row["source_type"]),
                "zxx_content_id": (
                    str(row["zxx_content_id"])
                    if row["zxx_content_id"] is not None
                    else None
                ),
                "file_path": str(row["file_path"]),
                "sha256": str(row["sha256"]),
                "page_count": int(row["page_count"]),
                "toc_status": str(row["toc_status"]),
                "created_at": str(row["created_at"]),
            }
        )
    return list_dict_response(items)


@router.post("/textbooks/upload")
async def upload_textbook_pdf(
    file: UploadFile = File(...),
    title: str = Form(default=""),
    stage: str = Form(default=""),
    grade: str = Form(default=""),
    term: str = Form(default=""),
    subject: str = Form(default=""),
    publisher_version: str = Form(default=""),
    edition_year: str = Form(default=""),
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    """通过 multipart/form-data 上传本地教材 PDF，校验魔数并 SHA-256 去重入库。"""
    content = await file.read()
    metadata = {
        "title": title,
        "stage": stage,
        "grade": grade,
        "term": term,
        "subject": subject,
        "publisher_version": publisher_version,
        "edition_year": edition_year,
    }
    return container.local_pdf_source.import_uploaded_pdf(
        filename=file.filename or "textbook.pdf",
        content=content,
        metadata=metadata,
    )


@router.post("/textbooks/scan-local")
async def scan_local_textbooks(
    body: ScanLocalRequest | None = Body(default=None),
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    """扫描配置中的本地导入目录或其合法子目录并批量校验入库 PDF 教材（严防目录越界）。"""
    settings = container.config_loader.load()
    allowed_root = resolve_config_relative_path(
        settings.paths.local_import_dir, container.config_path, must_exist=False
    )

    raw_dir = body.directory if body is not None else None
    if raw_dir is not None and raw_dir.strip():
        if "\x00" in raw_dir:
            raise ValueError("扫描目录路径包含非法控制字符")
        candidate = Path(raw_dir.strip()).expanduser()
        target_dir = (
            candidate.resolve()
            if candidate.is_absolute()
            else (allowed_root / candidate).resolve()
        )
        if not target_dir.is_relative_to(allowed_root):
            raise ValueError(
                f"安全限制：仅允许扫描配置的本地导入目录 {allowed_root} 及其子目录，拒绝越界路径 '{raw_dir}'"
            )
    else:
        target_dir = allowed_root

    default_meta = body.default_metadata if body is not None else None
    return container.local_pdf_source.scan_local_directory(
        directory=target_dir, default_metadata=default_meta
    )


@router.get("/textbooks/{textbook_id}")
async def get_textbook_detail(
    textbook_id: str,
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    """获取单本教材详细元信息及已划分目录单元数统计。"""
    record = fetch_textbook_record(container.db, textbook_id)
    with container.db.connect() as conn:
        unit_row = conn.execute(
            "SELECT COUNT(*) AS cnt FROM textbook_units WHERE textbook_id = ?",
            (record["id"],),
        ).fetchone()
        page_row = conn.execute(
            "SELECT COUNT(*) AS cnt FROM parsed_pages WHERE textbook_id = ?",
            (record["id"],),
        ).fetchone()
    record["unit_count"] = int(unit_row["cnt"]) if unit_row is not None else 0
    record["parsed_page_count"] = int(page_row["cnt"]) if page_row is not None else 0
    return record


@router.delete("/textbooks/{textbook_id}")
async def delete_textbook(
    textbook_id: str,
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    """级联删除教材及其单元、解析缓存与讲义记录，并安全清理对应磁盘 PDF 文件。"""
    textbook = fetch_textbook_record(container.db, textbook_id)
    clean_id = textbook["id"]

    with container.db.connect() as conn:
        guide_rows = conn.execute(
            "SELECT id FROM knowledge_guides WHERE textbook_id = ?",
            (clean_id,),
        ).fetchall()
    guide_ids = [str(r["id"]) for r in guide_rows]

    # 先清理关联讲义的配图资产及磁盘图片文件
    for gid in guide_ids:
        for asset in container.diagram_manager.list_figures("knowledge", gid):
            container.diagram_manager.delete_figure(asset["id"])

    file_path_str = str(textbook["file_path"] or "").strip()
    with container.db.connect() as conn:
        conn.execute("BEGIN IMMEDIATE;")
        conn.execute("DELETE FROM textbooks WHERE id = ?", (clean_id,))
        remaining_ref = conn.execute(
            "SELECT 1 FROM textbooks WHERE file_path = ? LIMIT 1",
            (file_path_str,),
        ).fetchone()

    if file_path_str and remaining_ref is None:
        settings = container.config_loader.load()
        data_dir = resolve_config_relative_path(
            settings.paths.data_dir, container.config_path, must_exist=False
        )
        textbooks_dir = (data_dir / "textbooks").resolve()
        candidate = Path(file_path_str).resolve()
        if candidate.is_relative_to(textbooks_dir) and candidate.is_file():
            candidate.unlink(missing_ok=True)

    return {"deleted": True, "id": clean_id}


@router.get("/textbooks/{textbook_id}/units")
async def list_textbook_units(
    textbook_id: str,
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    """按排序顺序查询教材的单元与课节目录树列表。"""
    units = container.toc_extractor.list_units(textbook_id)
    return list_dict_response(units)


@router.post("/textbooks/{textbook_id}/toc/bookmarks")
async def extract_toc_from_bookmarks(
    textbook_id: str,
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    """读取 PDF 原生书签树并切分落库，无书签时返回空列表与引导提示。"""
    nodes = container.toc_extractor.extract_from_bookmarks(textbook_id)
    items = [node.model_dump() for node in nodes]
    resp = list_dict_response(items)
    resp["has_bookmarks"] = bool(items)
    if not items:
        resp["message"] = "该 PDF 未检测到可用原生书签，请改用目录页缩略图勾选识别或手工配置"
    return resp


@router.get("/textbooks/{textbook_id}/toc/candidates")
async def get_toc_candidates(
    textbook_id: str,
    dpi: int | None = Query(default=None, ge=36, le=600),
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    """渲染教材前 N 页目录候选缩略图（Base64 PNG）供用户勾选目录页与核对偏移。"""
    candidates = container.toc_extractor.render_toc_candidates(textbook_id, dpi=dpi)
    return list_dict_response(candidates)


@router.post("/textbooks/{textbook_id}/toc/vlm")
async def extract_toc_from_vlm(
    textbook_id: str,
    body: TocVlmRequest,
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    """使用 VLM 识别用户选定目录页并结合物理页码偏移量切分落库。"""
    nodes = await container.toc_extractor.extract_from_toc_pages(
        textbook_id, page_nos=body.page_nos, page_offset=body.page_offset
    )
    return list_dict_response([node.model_dump() for node in nodes])


@router.put("/textbooks/{textbook_id}/units")
async def save_textbook_units(
    textbook_id: str,
    payload: list[dict[str, Any]] | dict[str, Any],
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    """人工修订并全量保存教材目录节点（强校验起止物理页码合法性与两级层级）。"""
    raw_nodes: Any
    if isinstance(payload, list):
        raw_nodes = payload
    elif isinstance(payload, dict):
        if isinstance(payload.get("nodes"), list):
            raw_nodes = payload["nodes"]
        elif isinstance(payload.get("units"), list):
            raw_nodes = payload["units"]
        else:
            raise ValueError("请求体必须包含 nodes 或 units 目录节点列表")
    else:
        raise ValueError("请求体格式无效，必须为节点列表或包含 nodes 的 JSON 对象")

    try:
        nodes = [TocNode.model_validate(item) for item in raw_nodes]
    except (ValidationError, ValueError) as exc:
        raise ValueError(f"目录节点格式校验失败: {exc}") from exc

    saved = container.toc_extractor.save_units(textbook_id, nodes)
    return list_dict_response(saved)


@router.get("/textbooks/{textbook_id}/pages/{page_no}/image")
async def get_textbook_page_image(
    textbook_id: str,
    page_no: int,
    dpi: int | None = Query(default=None, ge=36, le=600),
    container: AppContainer = Depends(get_container),
) -> Response:
    """渲染并返回教材指定物理页码的 PNG 原页图像。"""
    png_bytes = container.hybrid_parser.render_page_png(textbook_id, page_no, dpi=dpi)
    return Response(content=png_bytes, media_type="image/png")


@router.get("/textbooks/{textbook_id}/pages")
async def list_parsed_pages(
    textbook_id: str,
    unit_id: str | None = Query(default=None),
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    """读取整本教材或指定单元区间内已缓存的逐页解析 Markdown 记录。"""
    if unit_id is not None and unit_id.strip():
        unit_info = container.hybrid_parser._fetch_unit_with_textbook(unit_id.strip())
        if str(unit_info["textbook_id"]) != textbook_id:
            raise ValueError(f"单元 '{unit_id}' 不属于教材 '{textbook_id}'")
        pages = container.hybrid_parser.get_unit_parsed_pages(unit_id.strip())
    else:
        pages = container.hybrid_parser.get_textbook_parsed_pages(textbook_id)
    return list_dict_response(pages)


@router.put("/textbooks/{textbook_id}/pages/{page_no}")
async def update_parsed_page(
    textbook_id: str,
    page_no: int,
    body: UpdateParsedPageRequest,
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    """保存人工校对修订后的单页解析 Markdown 内容，并标记 quality_flag 为 ok。"""
    return container.hybrid_parser.update_parsed_page(
        textbook_id, page_no, body.markdown_content
    )


@router.post("/units/{unit_id}/parse")
async def parse_unit(
    unit_id: str,
    sync: bool = Query(default=False),
    force_reparse: bool = Query(default=False),
    body: UnitParseRequest | None = Body(default=None),
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    """按需解析指定单元：默认提交异步任务返回 {task_id}，传 ?sync=true 时同步等待返回结果。"""
    unit_info = container.hybrid_parser._fetch_unit_with_textbook(unit_id)
    effective_force = force_reparse or (body.force_reparse if body is not None else False)

    if sync:
        return await container.hybrid_parser.parse_unit(
            unit_info["unit_id"], force_reparse=effective_force
        )

    task_id = container.task_manager.submit_task(
        "unit_parse",
        unit_info["unit_id"],
        {"unit_id": unit_info["unit_id"], "force_reparse": effective_force},
        stage_name="unit_parse",
    )
    return {
        "task_id": task_id,
        "status": "pending",
        "unit_id": unit_info["unit_id"],
    }


@router.post("/textbooks/{textbook_id}/pages/{page_no}/reparse")
async def reparse_single_page(
    textbook_id: str,
    page_no: int,
    mode: Literal["auto", "text", "vlm"] | None = Query(default=None),
    body: ReparsePageRequest | None = Body(default=None),
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    """对指定单页按 auto / text / vlm 模式强制重解并覆盖解析缓存。"""
    effective_mode = mode if mode is not None else (body.mode if body is not None else "vlm")
    return await container.hybrid_parser.reparse_single_page(
        textbook_id, page_no, mode=effective_mode
    )
