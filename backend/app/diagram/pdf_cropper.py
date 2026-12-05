"""教材 PDF 原页归一化坐标高清裁剪引擎：强校验选区、PyMuPDF 精准裁剪、原子落盘与资产入库。"""

from __future__ import annotations

import json
import math
import uuid
from pathlib import Path
from typing import Any

import pymupdf
from pydantic import BaseModel, ConfigDict, field_validator, model_validator

from app.config.loader import ConfigLoader, resolve_config_relative_path
from app.db.connection import DatabaseManager
from app.diagram.manager import (
    FigureOwnerType,
    _row_to_figure_dict,
    _validate_owner,
    _validate_width_percent,
    _write_bytes_atomic,
)
from app.parser.base import fetch_textbook_record

MIN_CROP_SPAN: float = 0.01
# 规避 IEEE-754 浮点减法微小误差（例如 0.11 - 0.1 == 0.009999999999999995）误杀合法临界选区
_FLOAT_EPSILON: float = 1e-12
_MAX_CROP_DPI: int = 1200


class CropBox(BaseModel):
    """教材页面归一化裁剪矩形框（坐标系相对可视页面左上角为 (0,0)、右下角为 (1,1)）。"""

    model_config = ConfigDict(extra="ignore", validate_assignment=True)

    x0: float
    y0: float
    x1: float
    y1: float

    @field_validator("x0", "y0", "x1", "y1", mode="before")
    @classmethod
    def _validate_finite_float(cls, value: Any) -> float:
        """强制要求坐标为有限数值，拒绝布尔值、空值、NaN 与无穷大。"""
        if isinstance(value, bool) or value is None:
            raise ValueError("归一化裁剪坐标必须为有限数值，不能为布尔值或空值")
        try:
            num = float(value)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"归一化裁剪坐标必须为有效数值，当前为: {value!r}") from exc
        if not math.isfinite(num):
            raise ValueError("归一化裁剪坐标必须为有限数值，不能包含 NaN 或无穷大")
        return num

    @model_validator(mode="after")
    def _validate_bounds_and_min_size(self) -> CropBox:
        """校验坐标落入 [0.0, 1.0]、严格满足 x0 < x1 与 y0 < y1 且宽高不小于 0.01。"""
        if self.x0 < 0.0 or self.x0 > 1.0 or self.x1 < 0.0 or self.x1 > 1.0:
            raise ValueError(
                f"归一化水平坐标 x0/x1 必须在 0.0 至 1.0 之间，当前为: ({self.x0}, {self.x1})"
            )
        if self.y0 < 0.0 or self.y0 > 1.0 or self.y1 < 0.0 or self.y1 > 1.0:
            raise ValueError(
                f"归一化垂直坐标 y0/y1 必须在 0.0 至 1.0 之间，当前为: ({self.y0}, {self.y1})"
            )
        if self.x0 >= self.x1:
            raise ValueError(
                f"裁剪区域非法：左边界 x0 ({self.x0}) 必须严格小于右边界 x1 ({self.x1})"
            )
        if self.y0 >= self.y1:
            raise ValueError(
                f"裁剪区域非法：上边界 y0 ({self.y0}) 必须严格小于下边界 y1 ({self.y1})"
            )
        if (self.x1 - self.x0) < (MIN_CROP_SPAN - _FLOAT_EPSILON) or (
            self.y1 - self.y0
        ) < (MIN_CROP_SPAN - _FLOAT_EPSILON):
            raise ValueError(
                f"裁剪区域过小：选区宽度与高度均必须大于等于 {MIN_CROP_SPAN}（防止零面积或误触空框）"
            )
        return self


def _coerce_crop_box(bbox: CropBox | dict[str, Any]) -> CropBox:
    """规范化并再次执行 CropBox 强校验，防范未校验构造实例绕过检查。"""
    if isinstance(bbox, CropBox):
        return CropBox.model_validate(bbox.model_dump())
    if isinstance(bbox, dict):
        return CropBox.model_validate(bbox)
    raise ValueError(f"bbox 参数必须为 CropBox 实例，当前类型: {type(bbox).__name__}")


def _validate_page_no(page_no: int) -> int:
    """校验页码必须为大于等于 1 的整数。"""
    if isinstance(page_no, bool) or not isinstance(page_no, int):
        raise ValueError(f"页码 page_no 必须为整数，当前类型: {type(page_no).__name__}")
    if page_no < 1:
        raise ValueError(f"页码 page_no 必须大于等于 1，当前为: {page_no}")
    return page_no


def _resolve_crop_dpi(config_loader: ConfigLoader, dpi: int | None) -> int:
    """解析并校验裁图 DPI：优先使用显式参数，未指定时读取 settings.diagram.crop_dpi。"""
    if dpi is not None:
        if isinstance(dpi, bool) or not isinstance(dpi, int):
            raise ValueError(f"裁剪 DPI 必须为整数，当前类型: {type(dpi).__name__}")
        if dpi <= 0 or dpi > _MAX_CROP_DPI:
            raise ValueError(
                f"裁剪 DPI 必须在 1 至 {_MAX_CROP_DPI} 之间，当前为: {dpi}"
            )
        return dpi

    settings = config_loader.load()
    configured = settings.diagram.crop_dpi
    if configured is None:
        raise ValueError("缺少配图裁剪配置 diagram.crop_dpi，请在配置文件或环境变量中指定")
    if isinstance(configured, bool) or not isinstance(configured, int) or configured <= 0:
        raise ValueError(f"配图裁剪配置 diagram.crop_dpi 必须为正整数，当前为: {configured}")
    if configured > _MAX_CROP_DPI:
        raise ValueError(
            f"配图裁剪配置 diagram.crop_dpi 不能超过 {_MAX_CROP_DPI}，当前为: {configured}"
        )
    return int(configured)


def _render_cropped_png(
    pdf_path: Path,
    page_no: int,
    bbox: CropBox,
    dpi: int,
) -> tuple[bytes, int, int]:
    """打开物理 PDF 并按归一化矩形精准渲染裁剪区域为 PNG 字节流与像素尺寸。"""
    try:
        doc = pymupdf.open(str(pdf_path))
    except Exception as exc:
        raise ValueError(f"教材 PDF 文件无效或无法打开 ({pdf_path}): {exc}") from exc

    try:
        page_count = int(doc.page_count)
        if page_count < 1:
            raise ValueError(f"教材 PDF 不包含任何有效页面: {pdf_path}")
        if page_no > page_count:
            raise ValueError(f"请求页码 {page_no} 超出教材 PDF 总页数范围 (1~{page_count})")

        page = doc.load_page(page_no - 1)
        page_rect = page.rect
        if page_rect.width <= 0.0 or page_rect.height <= 0.0:
            raise ValueError(f"教材第 {page_no} 页页面尺寸无效，无法执行区域裁剪")

        clip_rect = pymupdf.Rect(
            page_rect.x0 + bbox.x0 * page_rect.width,
            page_rect.y0 + bbox.y0 * page_rect.height,
            page_rect.x0 + bbox.x1 * page_rect.width,
            page_rect.y0 + bbox.y1 * page_rect.height,
        )
        pixmap = page.get_pixmap(dpi=dpi, clip=clip_rect, alpha=False)
        pixel_width = int(pixmap.width)
        pixel_height = int(pixmap.height)
        if pixel_width < 1 or pixel_height < 1:
            raise ValueError("裁剪区域渲染输出像素尺寸无效（宽高必须大于 0）")

        png_bytes = pixmap.tobytes("png")
        if not png_bytes:
            raise ValueError("裁剪区域 PNG 编码输出为空")
        return png_bytes, pixel_width, pixel_height
    finally:
        doc.close()


class PdfCropManager:
    """教材 PDF 原页框选区域高清裁剪并持久化至 figure_assets 的业务管理器。"""

    def __init__(self, config_loader: ConfigLoader, db: DatabaseManager) -> None:
        self._config_loader = config_loader
        self._db = db

    def _resolve_figures_dir(self) -> Path:
        """从运行时配置动态解析配图存储根目录（data_dir/figures），严禁硬编码路径。"""
        settings = self._config_loader.load()
        data_dir = resolve_config_relative_path(
            settings.paths.data_dir, self._config_loader.config_path, must_exist=False
        )
        return (data_dir / "figures").resolve()

    def _resolve_existing_pdf_path(self, textbook: dict[str, Any]) -> Path:
        """校验教材记录关联的物理 PDF 路径并确认文件存在。"""
        raw_path = str(textbook.get("file_path") or "").strip()
        if not raw_path:
            raise ValueError(f"教材 '{textbook['id']}' 未关联有效的 PDF 文件路径")
        candidate = Path(raw_path).expanduser()
        if candidate.is_absolute():
            pdf_path = candidate.resolve()
        else:
            pdf_path = resolve_config_relative_path(
                raw_path, self._config_loader.config_path, must_exist=True
            )
        if not pdf_path.is_file():
            raise FileNotFoundError(f"教材 PDF 文件不存在: {pdf_path}")
        return pdf_path

    def crop_page_region(
        self,
        textbook_id: str,
        page_no: int,
        bbox: CropBox,
        *,
        owner_type: FigureOwnerType,
        owner_id: str,
        caption: str = "",
        width_percent: int = 60,
        dpi: int | None = None,
    ) -> dict[str, Any]:
        """按归一化矩形框精准裁剪教材指定物理页，原子落盘 PNG 并入库 figure_assets。"""
        valid_owner_type, valid_owner_id = _validate_owner(owner_type, owner_id)
        valid_width = _validate_width_percent(width_percent)
        valid_page_no = _validate_page_no(page_no)
        valid_bbox = _coerce_crop_box(bbox)
        effective_dpi = _resolve_crop_dpi(self._config_loader, dpi)
        clean_caption = (caption or "").strip()

        textbook = fetch_textbook_record(self._db, textbook_id)
        pdf_path = self._resolve_existing_pdf_path(textbook)

        # 在触碰磁盘之前先完成全部 PDF 打开、页码检查与内存 PNG 裁剪渲染，确保参数错误零残留
        png_bytes, pixel_width, pixel_height = _render_cropped_png(
            pdf_path, valid_page_no, valid_bbox, effective_dpi
        )

        figures_dir = self._resolve_figures_dir()
        figures_dir.mkdir(parents=True, exist_ok=True)

        asset_id = uuid.uuid4().hex
        target_path = (figures_dir / f"{asset_id}.png").resolve()
        if target_path.parent != figures_dir or not target_path.is_relative_to(figures_dir):
            raise ValueError("非法的裁图目标存储路径，已阻止潜在路径穿越")

        crop_meta = {
            "textbook_id": textbook["id"],
            "page_no": valid_page_no,
            "bbox": {
                "x0": valid_bbox.x0,
                "y0": valid_bbox.y0,
                "x1": valid_bbox.x1,
                "y1": valid_bbox.y1,
            },
            "dpi": effective_dpi,
            "pixel_width": pixel_width,
            "pixel_height": pixel_height,
        }
        crop_meta_json = json.dumps(crop_meta, ensure_ascii=False)

        _write_bytes_atomic(target_path, png_bytes)

        try:
            with self._db.connect() as conn:
                conn.execute("BEGIN IMMEDIATE;")
                conn.execute(
                    """
                    INSERT INTO figure_assets (
                        id, owner_type, owner_id, source_type, file_path,
                        svg_content, caption, width_percent, crop_meta_json
                    ) VALUES (?, ?, ?, 'pdf_crop', ?, '', ?, ?, ?)
                    """,
                    (
                        asset_id,
                        valid_owner_type,
                        valid_owner_id,
                        str(target_path),
                        clean_caption,
                        valid_width,
                        crop_meta_json,
                    ),
                )
                if valid_owner_type == "question":
                    conn.execute(
                        "UPDATE exam_questions SET figure_status = 'uploaded' WHERE id = ?",
                        (valid_owner_id,),
                    )
                row = conn.execute(
                    "SELECT * FROM figure_assets WHERE id = ?",
                    (asset_id,),
                ).fetchone()
        except Exception:
            if target_path.exists():
                target_path.unlink(missing_ok=True)
            raise

        assert row is not None
        return _row_to_figure_dict(row)
