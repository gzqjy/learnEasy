"""PDF 解析模块基础数据模型、图像解析插件协议（BasePageImageParser）与共用工具函数。"""

from __future__ import annotations

import sqlite3
from abc import ABC, abstractmethod
from pathlib import Path
from typing import Any, Literal

import pymupdf
from pydantic import BaseModel, ConfigDict

from app.config.models import AppSettings
from app.db.connection import DatabaseManager
from app.llm import LLMRouter, TokenUsage, parse_structured_json
from app.llm.models import JSONRepairError

QualityFlag = Literal["ok", "low_confidence", "needs_review"]
PageImageParserType = Literal["vlm", "ocr"]
PageParserType = Literal["text", "vlm", "ocr"]
TocLevel = Literal["unit", "lesson"]

_VALID_QUALITY_FLAGS: frozenset[str] = frozenset({"ok", "low_confidence", "needs_review"})
_FIGURE_HINTS: tuple[str, ...] = ("![", "[教材配图", "[配图", "[插图", "[示意图", "[图表", "<svg")


class ParsedPageResult(BaseModel):
    """单页图像（VLM 或二期本地 OCR）解析后的标准化返回模型。"""

    model_config = ConfigDict(extra="ignore")

    markdown_content: str
    has_figures: bool = False
    quality_flag: QualityFlag = "ok"
    usage: TokenUsage | None = None


class TocNode(BaseModel):
    """教材目录树节点（最多支持 unit 单元与 lesson 课节两级）。"""

    model_config = ConfigDict(extra="ignore")

    id: str | None = None
    parent_id: str | None = None
    level: TocLevel = "unit"
    title: str
    sort_order: int = 0
    start_page: int = 1
    end_page: int = 1


class BasePageImageParser(ABC):
    """页面图像解析插件抽象协议（一期默认使用 VlmPageImageParser，二期无缝对接本地 OCR）。"""

    parser_type: PageImageParserType

    @abstractmethod
    async def parse_page_image(
        self,
        image_bytes: bytes,
        page_no: int,
        context: dict[str, Any],
    ) -> ParsedPageResult:
        """将渲染后的单页教材图像解析为规范 Markdown + LaTeX 文本。"""


def _build_vlm_page_prompt(page_no: int, context: dict[str, Any]) -> str:
    """构造面向多模态视觉大模型的教材单页转录提示词。"""
    subject = str(context.get("subject") or "").strip()
    stage = str(context.get("stage") or "").strip()
    grade = str(context.get("grade") or "").strip()
    title = str(context.get("textbook_title") or "").strip()
    unit_title = str(context.get("unit_title") or "").strip()

    meta_parts = [part for part in (title, stage, grade, subject, unit_title) if part]
    meta_desc = " / ".join(meta_parts) if meta_parts else "中小学教材"

    return (
        f"你是一位严谨的中小学教材数字化排版专家。请精确转录当前教材第 {page_no} 页（背景：{meta_desc}）的全部教学内容。\n"
        "严格要求：\n"
        "1. 忠实保留标题层级、段落、例题编号、选项、表格（Markdown 表格）与知识点提示，严禁编造或省略原文；\n"
        "2. 所有数学/物理/化学公式统一使用标准 LaTeX 定界符：行内公式用 $...$，独立公式块用 $$...$$，不要使用 \\(...\\) 或 \\[...\\]；\n"
        "3. 若页面中包含几何图、函数图像、实验装置图、统计图表或插图，请设 has_figures 为 true，并在对应位置用 `> [配图说明：...]` 简要描述图形关键信息；\n"
        "4. 若图像模糊、局部缺失或公式难以辨认，请将 quality_flag 设为 \"low_confidence\" 或 \"needs_review\"，否则设为 \"ok\"；\n"
        "5. 请严格输出合法 JSON 对象格式："
        "{\"markdown_content\": \"...\", \"has_figures\": false, \"quality_flag\": \"ok\"}。"
    )


def _try_parse_vlm_json_payload(raw_content: str) -> dict[str, Any] | None:
    """仅当 VLM 响应明确为结构化 JSON 对象且含内容键时才解析，避免误截 Markdown 正文中的大括号。"""
    stripped = raw_content.lstrip("\ufeff \t\r\n")
    if not (stripped.startswith("{") or stripped.startswith("```")):
        return None
    try:
        parsed = parse_structured_json(raw_content)
    except JSONRepairError:
        return None
    if not isinstance(parsed, dict):
        return None
    if not any(key in parsed for key in ("markdown_content", "markdown", "content", "text")):
        return None
    return parsed


def _coerce_bool(value: Any) -> bool:
    """将模型返回的多样化布尔值安全规范化为 bool。"""
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    if isinstance(value, str):
        return value.strip().lower() in {"true", "1", "yes", "是"}
    return False


class VlmPageImageParser(BasePageImageParser):
    """基于 LLMRouter(role='vision') 的多模态视觉单页解析实现。"""

    parser_type: PageImageParserType = "vlm"

    def __init__(self, llm_router: LLMRouter) -> None:
        self._llm_router = llm_router

    async def parse_page_image(
        self,
        image_bytes: bytes,
        page_no: int,
        context: dict[str, Any],
    ) -> ParsedPageResult:
        """调用 vision 角色将教材单页 PNG 转录为规范 Markdown + LaTeX。"""
        if not image_bytes:
            raise ValueError(f"第 {page_no} 页图像字节为空，无法执行视觉解析")
        if page_no < 1:
            raise ValueError(f"页码必须大于等于 1，当前为: {page_no}")

        prompt = _build_vlm_page_prompt(page_no, context)
        response = await self._llm_router.vision_extract(image_bytes, "image/png", prompt)
        raw_text = response.content or ""

        parsed_obj = _try_parse_vlm_json_payload(raw_text)
        if parsed_obj is not None:
            md_raw = (
                parsed_obj.get("markdown_content")
                if parsed_obj.get("markdown_content") is not None
                else parsed_obj.get("markdown")
                or parsed_obj.get("content")
                or parsed_obj.get("text")
                or ""
            )
            markdown_content = str(md_raw).strip()
            has_figures = _coerce_bool(parsed_obj.get("has_figures", False))
            raw_flag = str(parsed_obj.get("quality_flag") or "ok").strip()
            quality_flag: QualityFlag = (
                raw_flag  # type: ignore[assignment]
                if raw_flag in _VALID_QUALITY_FLAGS
                else "needs_review"
            )
            if not markdown_content and quality_flag == "ok":
                quality_flag = "needs_review"
        else:
            markdown_content = raw_text.strip()
            has_figures = any(hint in markdown_content for hint in _FIGURE_HINTS)
            quality_flag = "ok" if markdown_content else "needs_review"

        return ParsedPageResult(
            markdown_content=markdown_content,
            has_figures=has_figures,
            quality_flag=quality_flag,
            usage=response.usage,
        )


def require_toc_scan_pages(settings: AppSettings) -> int:
    """从配置读取并严格校验目录初筛页数上限（严禁硬编码兜底）。"""
    val = settings.parser.toc_scan_pages
    if val is None:
        raise ValueError("缺少解析器配置 parser.toc_scan_pages，请在配置文件或环境变量中指定")
    if val < 1:
        raise ValueError(f"解析器配置 parser.toc_scan_pages 必须大于等于 1，当前为: {val}")
    return int(val)


def require_render_dpi(settings: AppSettings) -> int:
    """从配置读取并严格校验渲染 DPI（严禁硬编码兜底）。"""
    val = settings.parser.render_dpi
    if val is None:
        raise ValueError("缺少解析器配置 parser.render_dpi，请在配置文件或环境变量中指定")
    if val < 1:
        raise ValueError(f"解析器配置 parser.render_dpi 必须大于等于 1，当前为: {val}")
    return int(val)


def require_min_text_chars(settings: AppSettings) -> int:
    """从配置读取并严格校验纯文本页最少有效字符数（严禁硬编码兜底）。"""
    val = settings.parser.min_text_chars_per_page
    if val is None:
        raise ValueError(
            "缺少解析器配置 parser.min_text_chars_per_page，请在配置文件或环境变量中指定"
        )
    if val < 0:
        raise ValueError(
            f"解析器配置 parser.min_text_chars_per_page 不能为负数，当前为: {val}"
        )
    return int(val)


def require_max_image_coverage(settings: AppSettings) -> float:
    """从配置读取并严格校验单页图像最大覆盖占比阈值（严禁硬编码兜底）。"""
    val = settings.parser.max_image_coverage_ratio
    if val is None:
        raise ValueError(
            "缺少解析器配置 parser.max_image_coverage_ratio，请在配置文件或环境变量中指定"
        )
    if val < 0.0 or val > 1.0:
        raise ValueError(
            f"解析器配置 parser.max_image_coverage_ratio 必须在 0.0 至 1.0 之间，当前为: {val}"
        )
    return float(val)


def fetch_textbook_record(db: DatabaseManager, textbook_id: str) -> dict[str, Any]:
    """按 ID 查询教材主记录；若教材不存在则抛出明确的 ValueError。"""
    clean_id = (textbook_id or "").strip()
    if not clean_id:
        raise ValueError("教材 ID 不能为空")
    with db.connect() as conn:
        row = conn.execute(
            "SELECT * FROM textbooks WHERE id = ?",
            (clean_id,),
        ).fetchone()
    if row is None:
        raise ValueError(f"教材不存在: {clean_id}")
    return {
        "id": str(row["id"]),
        "title": str(row["title"]),
        "stage": str(row["stage"]),
        "grade": str(row["grade"]),
        "term": str(row["term"]),
        "subject": str(row["subject"]),
        "publisher_version": str(row["publisher_version"]),
        "edition_year": str(row["edition_year"]),
        "source_type": str(row["source_type"]),
        "zxx_content_id": str(row["zxx_content_id"]) if row["zxx_content_id"] is not None else None,
        "file_path": str(row["file_path"]),
        "sha256": str(row["sha256"]),
        "page_count": int(row["page_count"]),
        "toc_status": str(row["toc_status"]),
        "created_at": str(row["created_at"]),
    }


def resolve_textbook_pdf_path(textbook: dict[str, Any]) -> Path:
    """校验并返回教材 PDF 磁盘文件路径。"""
    pdf_path = Path(str(textbook["file_path"]))
    if not pdf_path.is_file():
        raise FileNotFoundError(f"教材 PDF 文件不存在: {pdf_path}")
    return pdf_path


def render_pdf_page_png(pdf_path: Path, page_no: int, dpi: int) -> tuple[bytes, int, int]:
    """按指定 DPI 渲染 PDF 单页为 PNG 字节，返回 (png_bytes, width, height)。"""
    if dpi < 1:
        raise ValueError(f"渲染 DPI 必须大于等于 1，当前为: {dpi}")
    if page_no < 1:
        raise ValueError(f"页码必须大于等于 1，当前为: {page_no}")
    if not pdf_path.is_file():
        raise FileNotFoundError(f"PDF 文件不存在: {pdf_path}")

    with pymupdf.open(str(pdf_path)) as doc:
        page_count = int(doc.page_count)
        if page_no > page_count:
            raise ValueError(f"请求页码 {page_no} 超出 PDF 总页数 ({page_count})")
        page = doc.load_page(page_no - 1)
        pixmap = page.get_pixmap(dpi=dpi, alpha=False)
        return pixmap.tobytes("png"), int(pixmap.width), int(pixmap.height)


def row_to_unit_dict(row: sqlite3.Row) -> dict[str, Any]:
    """将 textbook_units 查询行转换为标准业务字典。"""
    return {
        "id": str(row["id"]),
        "textbook_id": str(row["textbook_id"]),
        "parent_id": str(row["parent_id"]) if row["parent_id"] is not None else None,
        "level": str(row["level"]),
        "title": str(row["title"]),
        "sort_order": int(row["sort_order"]),
        "start_page": int(row["start_page"]),
        "end_page": int(row["end_page"]),
        "parse_status": str(row["parse_status"]),
    }


def row_to_parsed_page_dict(row: sqlite3.Row) -> dict[str, Any]:
    """将 parsed_pages 查询行转换为标准业务字典。"""
    return {
        "id": str(row["id"]),
        "textbook_id": str(row["textbook_id"]),
        "page_no": int(row["page_no"]),
        "parser_type": str(row["parser_type"]),
        "markdown_content": str(row["markdown_content"]),
        "has_figures": bool(row["has_figures"]),
        "quality_flag": str(row["quality_flag"]),
        "updated_at": str(row["updated_at"]),
    }
