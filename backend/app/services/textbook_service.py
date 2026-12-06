"""教材书架管理、目录树识别（书签优先 + AI 目录页分析）及按单元按需解析缓存服务。"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import re
import uuid
from pathlib import Path
from typing import Any

import pymupdf as fitz  # PyMuPDF

from app.ai.prompts import PAGE_VISION_PARSE_SYSTEM, TOC_EXTRACTION_SYSTEM
from app.ai.service import AIService
from app.core.config import ConfigLoader
from app.core.database import DatabaseManager
from app.infra.offline_ocr import is_rapidocr_available, ocr_image_bytes
from app.infra.zxx_client import ZxxCatalogClient

logger = logging.getLogger(__name__)


_WATERMARK_RE = re.compile(r"仅供个人学习使用[，,]?未经授权不得另做他用")
_TOC_KEYWORD_RE = re.compile(r"(?:目\s*录|\bcontents\b)", re.IGNORECASE)
_BACK_MATTER_TITLE_RE = re.compile(
    r"^(?:附\s*表|附\s*录|识\s*字\s*表|写\s*字\s*表|生\s*字\s*表|词\s*语\s*表|常\s*用\s*笔\s*画.*|常\s*用\s*偏\s*旁.*|后\s*记|编\s*后\s*记|版权.*)$"
)
_FALLBACK_CHUNK_TITLE_RE = re.compile(r"^第\s*\d+\s*单元（第\s*\d+-\d+\s*页）$")
_PRINTER_BOOKMARK_RE = re.compile(
    r"(?:-学生用书-|-扉页|-前言|-总目录|-目录|-内文|内文\s*U\d|内文.*\(\d+-\d+\)|\.pdf$|_\d+-\d+$)",
    re.IGNORECASE,
)
_BOILERPLATE_UNIT_RE = re.compile(
    r"^(?:封面|封底|扉页|版权页?|前言|编者的话|致同学|目录|总目录|附录|附表|后记|编后记|致谢)$"
)


def _normalize_match_title(raw: str | None) -> str:
    """规范化教材标题用于本地上传自动识别同书更新（忽略课标修订前缀、空白与中点符号差异）。"""
    text = re.sub(r"[（(]根据\d{4}年版[^）)]*[）)]", "", str(raw or ""))
    text = re.sub(r"[\s·•・\-_—–:：.]+", "", text).lower()
    return text


def _normalize_chapter_title_key(raw: str | None) -> str:
    return re.sub(r"[\s·•・\-_—–:：.]+", "", str(raw or "")).lower()


def _normalize_match_publisher(raw: str | None) -> str:
    text = re.sub(r"\s+", "", str(raw or "")).lower()
    if text in ("外研版", "外研社版"):
        return "外研社版"
    if text in ("部编版", "统编版"):
        return "统编版"
    return text


def evaluate_toc_needs_ai(book: dict[str, Any], chapters: list[dict[str, Any]]) -> tuple[bool, str]:
    """自动目录质检：判断当前目录是否需要自动调用 AI 视觉识别（已 AI/手工确认或书签完整含章+节则零消耗跳过）。"""
    toc_source = str(book.get("toc_source") or "").strip().lower()
    toc_status = str(book.get("toc_status") or "").strip().lower()
    page_count = int(book.get("page_count") or 0)

    if toc_source in ("ai", "manual") and toc_status == "ready" and chapters:
        return False, ""

    if toc_status != "ready" or not chapters:
        return True, "目录尚未就绪"

    units = [c for c in chapters if str(c.get("level") or "unit") == "unit"]
    sections = [c for c in chapters if str(c.get("level") or "unit") != "unit"]
    if not units:
        return True, "缺少一级单元目录"

    if any(_FALLBACK_CHUNK_TITLE_RE.match(str(u.get("title") or "").strip()) for u in units):
        return True, "当前为页段兜底目录"

    printer_hits = sum(1 for u in units if _PRINTER_BOOKMARK_RE.search(str(u.get("title") or "").strip()))
    if printer_hits >= 2:
        return True, "PDF 书签为印刷文件名格式"

    boiler_hits = sum(1 for u in units if _BOILERPLATE_UNIT_RE.match(str(u.get("title") or "").strip()))
    if len(units) >= 3 and (boiler_hits / len(units)) >= 0.35:
        return True, "PDF 书签包含大量非正文项"

    if page_count >= 40 and len(units) < 3:
        return True, "目录单元数过少"

    # 大部头教材若仅有大单元、完全缺失小节且尚未经过 AI 视觉识别校验，自动跑一次 AI 补全小节
    if page_count >= 60 and len(units) >= 3 and len(sections) == 0 and (page_count / len(units)) >= 12.0:
        return True, "PDF 书签仅有大单元缺少小节"

    return False, ""


def _compute_file_md5(file_path: Path) -> str:
    h = hashlib.md5()
    with file_path.open("rb") as f:
        while True:
            chunk = f.read(1024 * 1024)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()

_GRADE_CANONICAL_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    # 先匹配高中/初中，避免「高一年级」「初中一年级」被「一年级」误命中
    (re.compile(r"(?:高中一年级|高一年级|高一|十年级|10年级)"), "高一"),
    (re.compile(r"(?:高中二年级|高二年级|高二|十一年级|11年级)"), "高二"),
    (re.compile(r"(?:高中三年级|高三年级|高三|十二年级|12年级)"), "高三"),
    (re.compile(r"(?:初中一年级|七年级|7年级|初一)"), "七年级"),
    (re.compile(r"(?:初中二年级|八年级|8年级|初二)"), "八年级"),
    (re.compile(r"(?:初中三年级|九年级|9年级|初三)"), "九年级"),
    (re.compile(r"(?:小学)?(?:一年级|1年级|小一)"), "一年级"),
    (re.compile(r"(?:小学)?(?:二年级|2年级|小二)"), "二年级"),
    (re.compile(r"(?:小学)?(?:三年级|3年级|小三)"), "三年级"),
    (re.compile(r"(?:小学)?(?:四年级|4年级|小四)"), "四年级"),
    (re.compile(r"(?:小学)?(?:五年级|5年级|小五)"), "五年级"),
    (re.compile(r"(?:小学)?(?:六年级|6年级|小六)"), "六年级"),
)


def normalize_grade(raw: str | None) -> str:
    """将各种年级写法（如 初一/7年级/七年级上册 -> 七年级，1年级/小一 -> 一年级）归一化为标准年级名。"""
    text = re.sub(r"\s+", "", str(raw or ""))
    if not text:
        return ""
    for pat, canonical in _GRADE_CANONICAL_PATTERNS:
        if pat.search(text):
            return canonical
    # 兜底去掉常见册次后缀
    cleaned = re.sub(r"(?:上册|下册|全一册|必修.*|选修.*|[（(].*?[）)])$", "", text).strip()
    return cleaned


def compact_chapter_md(md: str, max_chars: int = 9000) -> str:
    """清理教材原文中的水印、多余空行、纯页码噪声并安全裁剪至目标字符预算，降低输入 Token 消耗。"""
    if not md:
        return ""
    text = _WATERMARK_RE.sub("", md)
    lines: list[str] = []
    prev_blank = False
    for raw_line in text.splitlines():
        line = re.sub(r"[ \t\u3000]+", " ", raw_line).strip()
        if not line:
            if not prev_blank and lines:
                lines.append("")
            prev_blank = True
            continue
        # 过滤纯数字页脚噪声行
        if re.fullmatch(r"\d{1,3}", line):
            continue
        lines.append(line)
        prev_blank = False
    cleaned = "\n".join(lines).strip()
    if max_chars > 0 and len(cleaned) > max_chars:
        return cleaned[:max_chars].rstrip() + "\n...(后文已精简截断)"
    return cleaned


def compute_content_hash(md: str) -> str:
    """计算章节压缩后正文的稳定内容指纹（用于教材更新时判断哪些章节实质变化、零 Token 跳过未变章节）。"""
    normalized = compact_chapter_md(md, max_chars=0)
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()[:16]


def _sanitize_stem(raw: str) -> str:
    cleaned = re.sub(r"[^\w\u4e00-\u9fff\-]+", "_", (raw or "").strip()).strip("_")
    return (cleaned or "textbook")[:60]


def _strip_watermark(text: str) -> str:
    return _WATERMARK_RE.sub("", text or "").strip()


def _extract_spatial_text(page: fitz.Page) -> str:
    """按页面视觉位置（从上到下、从左到右）排序文本块，减少多栏目录纯文本乱序问题。"""
    blocks = page.get_text("blocks") or []
    text_blocks = [b for b in blocks if len(b) >= 5 and isinstance(b[4], str) and _strip_watermark(b[4])]
    text_blocks.sort(key=lambda b: (round(float(b[1]) / 12.0), float(b[0])))
    return "\n".join(_strip_watermark(str(b[4])) for b in text_blocks).strip()


def _extract_page_footer_ints(page: fitz.Page) -> list[int]:
    """提取页眉/页脚区域的独立整数页码候选（排除水印与正文序号干扰）。"""
    h = float(page.rect.height or 1.0)
    header_footer_nums: list[int] = []
    fallback_nums: list[int] = []
    for blk in page.get_text("blocks") or []:
        if len(blk) < 5 or not isinstance(blk[4], str):
            continue
        cleaned = _strip_watermark(blk[4])
        if not cleaned:
            continue
        y0, y1 = float(blk[1]), float(blk[3])
        in_margin = (y0 >= h * 0.76) or (y1 <= h * 0.16)
        for line in cleaned.splitlines():
            s = line.strip()
            if re.fullmatch(r"\d{1,3}", s):
                val = int(s)
                if 1 <= val <= 80:
                    if in_margin:
                        header_footer_nums.append(val)
                    else:
                        fallback_nums.append(val)
    return header_footer_nums or fallback_nums


def _detect_toc_pages_and_offset(doc: fitz.Document, scan_limit: int) -> tuple[list[int], int | None, list[str]]:
    """自动定位教材「目录」页（支持多页连续目录）并基于正文页脚投票计算「PDF页码 - 书本印刷页码」偏移量。"""
    total = len(doc)
    effective_scan = min(total, max(scan_limit, 16))
    toc_indices: list[int] = []
    explicit_toc_found = False

    # 1) 查找含「目录 / CONTENTS」关键词的起始页，并向后识别连续目录页
    for idx in range(effective_scan):
        txt = _strip_watermark(doc.load_page(idx).get_text("text") or "")
        compact = re.sub(r"\s+", "", txt)
        if _TOC_KEYWORD_RE.search(txt) or "目录" in compact:
            # 排除极长的序言/版权页正文偶然提及“目录”二字（真正目录页往往出现多个数字页码或较短）
            nums = [int(n) for n in re.findall(r"\b(\d{1,3})\b", txt) if 1 <= int(n) <= 500]
            has_unit_marker = bool(re.search(r"(单元|第.+章|数学游戏|我上学了|复习|Unit|Lesson|目录)", txt, re.I))
            if len(nums) >= 2 or has_unit_marker:
                explicit_toc_found = True
                toc_indices.append(idx)
                for nxt in range(idx + 1, min(effective_scan, idx + 6)):
                    nxt_txt = _strip_watermark(doc.load_page(nxt).get_text("text") or "")
                    nxt_nums = [int(n) for n in re.findall(r"\b(\d{1,3})\b", nxt_txt) if 1 <= int(n) <= 500]
                    # 连续目录页通常包含至少 3 个页码数字且最大页码 >= 15（正文第 1/2 页不会如此）
                    if len(nxt_nums) >= 3 and max(nxt_nums) >= 15:
                        toc_indices.append(nxt)
                    else:
                        break
                break

    # 若纯扫描 PDF 或英文无明确目录字样，选取前若干内容页（跳过超薄封面）供视觉 AI 扫描
    if not toc_indices:
        start_scan = 1 if total > 8 else 0
        toc_indices = list(range(start_scan, min(total, start_scan + 6)))

    # 2) 基于目录页之后的正文页脚数字投票，精确计算 offset = pdf_page - book_page
    body_start = (toc_indices[-1] + 1) if explicit_toc_found else 0
    body_end = min(total, max(body_start + 18, 24))
    offset_votes: dict[int, set[int]] = {}
    for p_idx in range(body_start, body_end):
        pdf_no = p_idx + 1
        for num in _extract_page_footer_ints(doc.load_page(p_idx)):
            cand = pdf_no - num
            if 0 <= cand <= 25:
                offset_votes.setdefault(cand, set()).add(pdf_no)

    detected_offset: int | None = None
    if offset_votes:
        best_off, best_pages = max(offset_votes.items(), key=lambda kv: (len(kv[1]), -kv[0]))
        min_votes = 3 if total >= 12 else 2
        if len(best_pages) >= min_votes:
            detected_offset = best_off

    # 3) 生成按视觉坐标排序的文本降级参考（仅在无视觉模型时兜底使用）
    fallback_chunks: list[str] = []
    for p_idx in toc_indices:
        spatial = _extract_spatial_text(doc.load_page(p_idx))
        if spatial:
            fallback_chunks.append(f"--- PDF第 {p_idx + 1} 页 ---\n{spatial[:2000]}")
    if not fallback_chunks:
        for p_idx in range(min(total, 8)):
            spatial = _extract_spatial_text(doc.load_page(p_idx))
            if len(spatial) >= 40:
                fallback_chunks.append(f"--- PDF第 {p_idx + 1} 页 ---\n{spatial[:1500]}")

    return toc_indices[:6], detected_offset, fallback_chunks


def _safe_int(val: Any) -> int | None:
    if val is None or isinstance(val, bool):
        return None
    try:
        n = int(str(val).strip())
        return n if n >= 1 else None
    except Exception:
        return None


def _normalize_ai_toc_chapters(
    raw_chapters: list[dict[str, Any]],
    *,
    total_pages: int,
    detected_offset: int | None,
    ai_offset: int | None = None,
    content_end_book_page: int | None = None,
) -> list[dict[str, Any]]:
    """将 AI 返回的目录（支持 book_start_page 印刷页码或 start_page PDF页码）精确换算为无重叠、覆盖全书的 PDF 页码区间。"""
    if total_pages <= 0 or not raw_chapters:
        return []

    eff_offset = detected_offset if detected_offset is not None else (ai_offset if (ai_offset is not None and 0 <= ai_offset <= 25) else 0)
    uses_book_pages = any(
        isinstance(u, dict) and _safe_int(u.get("book_start_page")) is not None
        for u in raw_chapters
    )

    # 若 AI 未返回 book_start_page 而直接填了 start_page，但首位页码明显是印刷页码（如 P1 <= detected_offset），自动补加偏移
    auto_shift_legacy = False
    if not uses_book_pages and detected_offset and detected_offset > 0:
        first_starts = [_safe_int(u.get("start_page")) for u in raw_chapters if isinstance(u, dict)]
        valid_first = [s for s in first_starts if s is not None]
        if valid_first and min(valid_first) <= detected_offset:
            auto_shift_legacy = True

    def _to_pdf_page(item: dict[str, Any], field_book: str, field_pdf: str) -> int | None:
        bp = _safe_int(item.get(field_book))
        if bp is not None:
            return bp + eff_offset
        pp = _safe_int(item.get(field_pdf))
        if pp is not None:
            return pp + (detected_offset or 0) if auto_shift_legacy else pp
        return None

    parsed_units: list[dict[str, Any]] = []
    explicit_content_end_pdf: int | None = (
        min(total_pages, content_end_book_page + eff_offset)
        if content_end_book_page is not None and content_end_book_page >= 1
        else None
    )

    for idx, raw_u in enumerate(raw_chapters):
        if not isinstance(raw_u, dict):
            continue
        title = str(raw_u.get("title") or "").strip()
        if not title:
            continue
        u_start = _to_pdf_page(raw_u, "book_start_page", "start_page")
        if u_start is None:
            continue
        u_start = min(max(1, u_start), total_pages)

        # 过滤尾部纯附表（识字表/写字表/附表等），并利用其起始页作为正文教学单元的精准结束边界
        if parsed_units and _BACK_MATTER_TITLE_RE.match(title):
            if explicit_content_end_pdf is None or u_start - 1 < explicit_content_end_pdf:
                explicit_content_end_pdf = max(1, u_start - 1)
            continue

        u_explicit_end = _to_pdf_page(raw_u, "book_end_page", "end_page")
        raw_secs = raw_u.get("sections") if isinstance(raw_u.get("sections"), list) else []
        secs: list[dict[str, Any]] = []
        for s_idx, raw_s in enumerate(raw_secs):
            if not isinstance(raw_s, dict):
                continue
            s_title = str(raw_s.get("title") or "").strip()
            if not s_title:
                continue
            s_start = _to_pdf_page(raw_s, "book_start_page", "start_page")
            if s_start is None:
                s_start = u_start
            s_start = min(max(1, s_start), total_pages)
            secs.append({"title": s_title, "start_page": s_start, "end_page": s_start, "_ord": s_idx})

        parsed_units.append(
            {
                "title": title,
                "start_page": u_start,
                "_explicit_end": u_explicit_end,
                "_ord": idx,
                "sections": secs,
            }
        )

    if not parsed_units:
        return []

    parsed_units.sort(key=lambda u: (u["start_page"], u["_ord"]))

    # 确定性推算每个单元及下属小节的无重叠起止页码
    result: list[dict[str, Any]] = []
    for i, u in enumerate(parsed_units):
        u_start = u["start_page"]
        if i + 1 < len(parsed_units):
            next_start = parsed_units[i + 1]["start_page"]
            u_end = max(u_start, min(total_pages, next_start - 1)) if next_start > u_start else u_start
        else:
            if explicit_content_end_pdf is not None and explicit_content_end_pdf >= u_start:
                u_end = min(total_pages, explicit_content_end_pdf)
            elif not uses_book_pages and u["_explicit_end"] is not None and u["_explicit_end"] >= u_start:
                u_end = min(total_pages, u["_explicit_end"])
            else:
                u_end = total_pages

        secs_out: list[dict[str, Any]] = []
        raw_secs = sorted(u["sections"], key=lambda s: (s["start_page"], s["_ord"]))
        for j, s in enumerate(raw_secs):
            s_start = min(max(u_start, s["start_page"]), u_end)
            if j + 1 < len(raw_secs):
                next_s = min(max(u_start, raw_secs[j + 1]["start_page"]), u_end)
                s_end = max(s_start, next_s - 1) if next_s > s_start else s_start
            else:
                s_end = u_end
            secs_out.append({"title": s["title"], "start_page": s_start, "end_page": s_end})

        result.append(
            {
                "title": u["title"],
                "start_page": u_start,
                "end_page": u_end,
                "sections": secs_out,
            }
        )
    return result


def _render_toc_sync(file_path: str, scan_pages: int) -> tuple[list[int], int | None, list[str], list[tuple[bytes, str]]]:
    """在独立工作线程中打开 PDF、定位目录页并渲染为清晰省流的 JPEG（PyMuPDF 线程安全，不阻塞事件循环）。"""
    doc = fitz.open(file_path)
    try:
        toc_indices, detected_offset, fallback_chunks = _detect_toc_pages_and_offset(doc, scan_pages)
        toc_images: list[tuple[bytes, str]] = []
        for p_idx in toc_indices:
            pix = doc.load_page(p_idx).get_pixmap(dpi=130)
            toc_images.append((pix.tobytes("jpeg", jpg_quality=75), "image/jpeg"))
        return toc_indices, detected_offset, fallback_chunks, toc_images
    finally:
        doc.close()


def _extract_chapter_pages_sync(
    file_path: str,
    page_numbers: list[int],
    *,
    min_text_chars: int,
    max_image_ratio: float,
    render_dpi: int,
    sufficient_text_chars_override: int = 180,
) -> tuple[dict[int, str], list[tuple[int, bytes, str]]]:
    """在独立工作线程中批量读取文本页并渲染纯扫描/低文本页 JPEG（文本层充足时跳过 VLM 节省视觉 Token）。"""
    text_pages: dict[int, str] = {}
    vlm_jobs: list[tuple[int, bytes, str]] = []
    if not page_numbers:
        return text_pages, vlm_jobs
    doc = fitz.open(file_path)
    try:
        for page_no in page_numbers:
            page = doc.load_page(page_no - 1)
            raw_text = _strip_watermark(page.get_text("text") or "")
            # 若 PDF 原生文本层已相当完整（>= sufficient_text_chars_override），即便背景插图覆盖率高也直接走零 Token 文本解析
            if sufficient_text_chars_override > 0 and len(raw_text) >= sufficient_text_chars_override:
                text_pages[page_no] = raw_text
                continue

            page_area = max(1.0, abs(page.rect.width * page.rect.height))
            img_area = 0.0
            for img in page.get_images(full=True):
                for rect in page.get_image_rects(img[0]):
                    img_area += abs(rect.width * rect.height)
            img_ratio = min(1.0, img_area / page_area)

            if len(raw_text) >= min_text_chars and img_ratio < max_image_ratio:
                text_pages[page_no] = raw_text
            else:
                pix = page.get_pixmap(dpi=render_dpi)
                vlm_jobs.append((page_no, pix.tobytes("jpeg", jpg_quality=72), raw_text))
    finally:
        doc.close()
    return text_pages, vlm_jobs


class TextbookService:
    """管理教材书架（本地 PDF 上传 + 智慧教育平台同步）、单元章节拆分及按需 AI 解析缓存。"""

    def __init__(
        self,
        config_loader: ConfigLoader,
        db: DatabaseManager,
        ai: AIService,
        zxx_client: ZxxCatalogClient,
    ) -> None:
        self._config_loader = config_loader
        self._db = db
        self._ai = ai
        self._zxx = zxx_client

    def _books_dir(self) -> Path:
        settings = self._config_loader.load()
        base = self._config_loader.resolve_path(settings.paths.uploads_dir) / "textbooks"
        base.mkdir(parents=True, exist_ok=True)
        return base

    def list_textbooks(self, *, grade: str | None = None) -> list[dict[str, Any]]:
        self._db.run_migrations()
        with self._db.connect() as conn:
            rows = conn.execute(
                """
                SELECT t.*,
                       (SELECT COUNT(*) FROM textbook_chapters c WHERE c.textbook_id = t.id) AS chapter_count,
                       (SELECT COUNT(*) FROM textbook_chapters c WHERE c.textbook_id = t.id AND c.level = 'unit') AS unit_count,
                       (SELECT COUNT(*) FROM textbook_chapters c WHERE c.textbook_id = t.id AND c.parse_status = 'parsed') AS parsed_chapter_count
                FROM textbooks t
                ORDER BY t.created_at DESC
                """
            ).fetchall()
        items = [dict(r) for r in rows]
        target_grade = normalize_grade(grade)
        if target_grade:
            items = [
                b for b in items
                if (normalize_grade(b.get("grade")) or normalize_grade(b.get("title"))) == target_grade
            ]
        return items

    def get_textbook(self, textbook_id: str) -> dict[str, Any]:
        self._db.run_migrations()
        with self._db.connect() as conn:
            row = conn.execute("SELECT * FROM textbooks WHERE id = ?", (textbook_id,)).fetchone()
            if row is None:
                raise KeyError(f"教材不存在: {textbook_id}")
            chapters = conn.execute(
                "SELECT * FROM textbook_chapters WHERE textbook_id = ? ORDER BY sort_order ASC, start_page ASC",
                (textbook_id,),
            ).fetchall()
        book = dict(row)
        book["chapters"] = [dict(c) for c in chapters]
        return book

    def get_textbook_file_path(self, textbook_id: str) -> tuple[Path, str]:
        """获取教材本地 PDF 文件路径与下载/内联预览文件名。"""
        book = self.get_textbook(textbook_id)
        pdf_path = Path(book["file_path"])
        if not pdf_path.is_file():
            raise FileNotFoundError(f"教材 PDF 文件不存在或已被移除: {book['title']}")
        filename = f"{_sanitize_stem(book['title'])}.pdf"
        return pdf_path, filename

    def render_page_image(self, textbook_id: str, page_no: int, *, dpi: int = 140) -> bytes:
        """使用 PyMuPDF 将教材指定页渲染为清晰且适配 MCP 体积限制的 JPEG 图片。"""
        pdf_path, _ = self.get_textbook_file_path(textbook_id)
        safe_dpi = min(max(72, int(dpi)), 220)
        doc = fitz.open(str(pdf_path))
        try:
            total = len(doc)
            if total <= 0:
                raise ValueError("教材 PDF 没有可预览的页面")
            if page_no < 1 or page_no > total:
                raise ValueError(f"页码超出范围：请求第 {page_no} 页，全书共 {total} 页")
            page = doc.load_page(page_no - 1)
            pix = page.get_pixmap(dpi=safe_dpi)
            img_bytes = pix.tobytes("jpeg", jpg_quality=82)
            # 保障单页图片远小于 MCP 1 MiB 响应上限（Base64 后约 1.33x）
            if len(img_bytes) > 550_000:
                pix_low = page.get_pixmap(dpi=min(safe_dpi, 115))
                img_bytes = pix_low.tobytes("jpeg", jpg_quality=70)
            return img_bytes
        finally:
            doc.close()

    def get_page_preview_info(self, textbook_id: str, page_no: int) -> dict[str, Any]:
        """返回教材指定页的预览元信息、已缓存的 AI/文本解析 Markdown 及 PDF 原生文本层。"""
        book = self.get_textbook(textbook_id)
        total = int(book["page_count"] or 0)
        if page_no < 1 or (total > 0 and page_no > total):
            raise ValueError(f"页码超出范围：请求第 {page_no} 页，全书共 {total} 页")

        with self._db.connect() as conn:
            cached = conn.execute(
                "SELECT parser_type, markdown_content, updated_at FROM parsed_pages WHERE textbook_id = ? AND page_no = ?",
                (textbook_id, page_no),
            ).fetchone()

        raw_text = ""
        pdf_path = Path(book["file_path"])
        if pdf_path.is_file():
            doc = fitz.open(str(pdf_path))
            try:
                if 1 <= page_no <= len(doc):
                    total = len(doc)
                    raw_text = (doc.load_page(page_no - 1).get_text("text") or "").strip()
            finally:
                doc.close()

        return {
            "textbook_id": textbook_id,
            "title": book["title"],
            "page_no": page_no,
            "page_count": total,
            "has_parsed": cached is not None and bool((cached["markdown_content"] or "").strip()),
            "parser_type": cached["parser_type"] if cached else "",
            "parsed_markdown": (cached["markdown_content"] or "") if cached else "",
            "raw_text": raw_text,
        }

    def delete_textbook(self, textbook_id: str) -> None:
        self._db.run_migrations()
        with self._db.connect() as conn:
            row = conn.execute("SELECT file_path FROM textbooks WHERE id = ?", (textbook_id,)).fetchone()
            conn.execute("DELETE FROM textbooks WHERE id = ?", (textbook_id,))
        if row and row["file_path"]:
            try:
                p = Path(row["file_path"])
                if p.is_file():
                    p.unlink()
            except OSError:
                pass

    def _extract_pdf_bookmarks_toc(self, doc: fitz.Document) -> list[dict[str, Any]]:
        """优先从 PDF 原生书签构建两级「单元 -> 章节」目录结构。"""
        raw_toc = doc.get_toc(simple=True) or []
        total_pages = len(doc)
        if not raw_toc or total_pages <= 0:
            return []

        cleaned: list[tuple[int, str, int]] = []
        for entry in raw_toc:
            if len(entry) < 3:
                continue
            lvl, title, page = int(entry[0]), str(entry[1] or "").strip(), int(entry[2] or 1)
            if not title:
                continue
            page = min(max(1, page), total_pages)
            cleaned.append((lvl, title, page))
        if not cleaned:
            return []

        min_lvl = min(x[0] for x in cleaned)
        units: list[dict[str, Any]] = []
        for idx, (lvl, title, page) in enumerate(cleaned):
            if lvl == min_lvl or not units:
                units.append({"title": title, "start_page": page, "end_page": total_pages, "sections": []})
            else:
                units[-1]["sections"].append({"title": title, "start_page": page, "end_page": total_pages})

        # 计算各单元与章节的结束页码
        for i, u in enumerate(units):
            next_start = units[i + 1]["start_page"] if i + 1 < len(units) else total_pages + 1
            u["end_page"] = max(u["start_page"], min(total_pages, next_start - 1))
            secs = u["sections"]
            for j, s in enumerate(secs):
                sec_next = secs[j + 1]["start_page"] if j + 1 < len(secs) else u["end_page"] + 1
                s["end_page"] = max(s["start_page"], min(u["end_page"], sec_next - 1))
        return units

    def needs_auto_toc_upgrade(self, book: dict[str, Any], chapters: list[dict[str, Any]] | None = None) -> tuple[bool, str]:
        chs = chapters if chapters is not None else list(book.get("chapters") or [])
        return evaluate_toc_needs_ai(book, chs)

    def _save_chapters(
        self,
        textbook_id: str,
        units: list[dict[str, Any]],
        total_pages: int,
        *,
        toc_source: str | None = None,
        toc_status: str = "ready",
    ) -> list[dict[str, Any]]:
        """保存教材两级目录树：标题与页码范围未变的章节尽量保留原 ID，避免级联清空已生成的讲义与学生掌握度。"""
        self._db.run_migrations()
        created: list[dict[str, Any]] = []
        sort_idx = 0
        # 优先按完全匹配的 (title, start, end) 复用原 ID；其次在教材修订页码微调时按同标题/归一化标题复用原 ID
        with self._db.connect() as conn:
            existing_rows = conn.execute(
                "SELECT id, parent_id, level, title, start_page, end_page FROM textbook_chapters WHERE textbook_id = ?",
                (textbook_id,),
            ).fetchall()
            unit_reuse_pool: dict[tuple[str, int, int], list[str]] = {}
            unit_title_pool: dict[str, list[str]] = {}
            unit_norm_pool: dict[str, list[str]] = {}
            sec_reuse_pool: dict[tuple[str, str, int, int], list[str]] = {}
            sec_title_pool: dict[tuple[str, str], list[str]] = {}
            sec_norm_pool: dict[tuple[str, str], list[str]] = {}
            used_existing_ids: set[str] = set()
            for er in existing_rows:
                norm_t = _normalize_chapter_title_key(er["title"])
                if er["level"] == "unit":
                    unit_reuse_pool.setdefault((er["title"], int(er["start_page"]), int(er["end_page"])), []).append(er["id"])
                    unit_title_pool.setdefault(er["title"], []).append(er["id"])
                    if norm_t:
                        unit_norm_pool.setdefault(norm_t, []).append(er["id"])
                else:
                    sec_reuse_pool.setdefault(
                        (str(er["parent_id"] or ""), er["title"], int(er["start_page"]), int(er["end_page"])), []
                    ).append(er["id"])
                    sec_title_pool.setdefault((str(er["parent_id"] or ""), er["title"]), []).append(er["id"])
                    if norm_t:
                        sec_norm_pool.setdefault((str(er["parent_id"] or ""), norm_t), []).append(er["id"])

            def _pop_unused(pool_list: list[str] | None) -> str | None:
                if not pool_list:
                    return None
                while pool_list:
                    cand = pool_list.pop(0)
                    if cand not in used_existing_ids:
                        used_existing_ids.add(cand)
                        return cand
                return None

            kept_ids: list[str] = []
            for u in units:
                u_start = min(max(1, int(u.get("start_page") or 1)), max(1, total_pages))
                u_end = min(max(u_start, int(u.get("end_page") or u_start)), max(1, total_pages))
                u_title = str(u.get("title") or f"第 {sort_idx + 1} 单元").strip()
                u_id = _pop_unused(unit_reuse_pool.get((u_title, u_start, u_end)))
                u_pages_changed = False
                if not u_id:
                    u_id = _pop_unused(unit_title_pool.get(u_title)) or _pop_unused(
                        unit_norm_pool.get(_normalize_chapter_title_key(u_title))
                    )
                    u_pages_changed = bool(u_id)
                if u_id:
                    conn.execute(
                        """
                        UPDATE textbook_chapters
                        SET parent_id = NULL, level = 'unit', title = ?, sort_order = ?, start_page = ?, end_page = ?,
                            parse_status = CASE WHEN ? THEN 'pending' ELSE parse_status END,
                            updated_at = datetime('now')
                        WHERE id = ?
                        """,
                        (u_title, sort_idx, u_start, u_end, 1 if u_pages_changed else 0, u_id),
                    )
                else:
                    u_id = f"ch_{uuid.uuid4().hex[:10]}"
                    conn.execute(
                        """
                        INSERT INTO textbook_chapters (id, textbook_id, parent_id, level, title, sort_order, start_page, end_page)
                        VALUES (?, ?, NULL, 'unit', ?, ?, ?, ?)
                        """,
                        (u_id, textbook_id, u_title, sort_idx, u_start, u_end),
                    )
                kept_ids.append(u_id)
                sort_idx += 1

                for sec in u.get("sections") or []:
                    s_start = min(max(u_start, int(sec.get("start_page") or u_start)), u_end)
                    s_end = min(max(s_start, int(sec.get("end_page") or s_start)), u_end)
                    s_title = str(sec.get("title") or "小节").strip()
                    s_id = _pop_unused(sec_reuse_pool.get((u_id, s_title, s_start, s_end)))
                    s_pages_changed = False
                    if not s_id:
                        s_id = _pop_unused(sec_title_pool.get((u_id, s_title))) or _pop_unused(
                            sec_norm_pool.get((u_id, _normalize_chapter_title_key(s_title)))
                        )
                        s_pages_changed = bool(s_id)
                    if s_id:
                        conn.execute(
                            """
                            UPDATE textbook_chapters
                            SET parent_id = ?, level = 'section', title = ?, sort_order = ?, start_page = ?, end_page = ?,
                                parse_status = CASE WHEN ? THEN 'pending' ELSE parse_status END,
                                updated_at = datetime('now')
                            WHERE id = ?
                            """,
                            (u_id, s_title, sort_idx, s_start, s_end, 1 if s_pages_changed else 0, s_id),
                        )
                    else:
                        s_id = f"ch_{uuid.uuid4().hex[:10]}"
                        conn.execute(
                            """
                            INSERT INTO textbook_chapters (id, textbook_id, parent_id, level, title, sort_order, start_page, end_page)
                            VALUES (?, ?, ?, 'section', ?, ?, ?, ?)
                            """,
                            (s_id, textbook_id, u_id, s_title, sort_idx, s_start, s_end),
                        )
                    kept_ids.append(s_id)
                    sort_idx += 1

            if kept_ids:
                placeholders = ",".join("?" for _ in kept_ids)
                conn.execute(
                    f"DELETE FROM textbook_chapters WHERE textbook_id = ? AND id NOT IN ({placeholders})",
                    [textbook_id, *kept_ids],
                )
            else:
                conn.execute("DELETE FROM textbook_chapters WHERE textbook_id = ?", (textbook_id,))

            if toc_source is not None:
                conn.execute(
                    "UPDATE textbooks SET toc_status = ?, toc_source = ? WHERE id = ?",
                    (toc_status, toc_source, textbook_id),
                )
            else:
                conn.execute("UPDATE textbooks SET toc_status = ? WHERE id = ?", (toc_status, textbook_id))
            rows = conn.execute(
                "SELECT * FROM textbook_chapters WHERE textbook_id = ? ORDER BY sort_order ASC",
                (textbook_id,),
            ).fetchall()
            created = [dict(r) for r in rows]
        return created

    def _build_fallback_chunks(self, total_pages: int) -> list[dict[str, Any]]:
        """当 PDF 既无书签又暂未配置 AI 视觉识别目录时，按页段生成可编辑的初始单元框架。"""
        if total_pages <= 0:
            return []
        chunk_size = max(8, min(20, (total_pages + 5) // 6))
        units: list[dict[str, Any]] = []
        idx = 1
        start = 1
        while start <= total_pages:
            end = min(total_pages, start + chunk_size - 1)
            units.append({"title": f"第 {idx} 单元（第 {start}-{end} 页）", "start_page": start, "end_page": end, "sections": []})
            start = end + 1
            idx += 1
        return units

    def _find_matching_existing_book_id(
        self,
        conn: Any,
        *,
        title: str,
        grade: str,
        term: str,
        subject: str,
        publisher: str,
    ) -> str | None:
        """本地上传修订版 PDF 时自动匹配书架已有教材：优先按归一化书名匹配，其次按「同年级+同学科+同册次+同版本」匹配。"""
        norm_title = _normalize_match_title(title)
        norm_grade = normalize_grade(grade)
        norm_subj = str(subject or "").strip()
        norm_term = str(term or "").strip().replace(" ", "")
        norm_pub = _normalize_match_publisher(publisher)

        rows = conn.execute(
            "SELECT id, title, grade, term, subject, publisher FROM textbooks ORDER BY created_at DESC"
        ).fetchall()
        if norm_title and norm_title != _normalize_match_title("未命名教材"):
            for r in rows:
                if _normalize_match_title(r["title"]) == norm_title:
                    return str(r["id"])
        if norm_grade and norm_subj and norm_term and norm_pub:
            for r in rows:
                if (
                    normalize_grade(r["grade"]) == norm_grade
                    and str(r["subject"] or "").strip() == norm_subj
                    and str(r["term"] or "").strip().replace(" ", "") == norm_term
                    and _normalize_match_publisher(r["publisher"]) == norm_pub
                ):
                    return str(r["id"])
        return None

    async def ingest_pdf_bytes(
        self,
        pdf_bytes: bytes,
        *,
        title: str,
        stage: str = "junior",
        grade: str = "",
        term: str = "",
        subject: str = "数学",
        publisher: str = "",
        source_type: str = "local",
        zxx_content_id: str | None = None,
        remote_version: str = "",
    ) -> dict[str, Any]:
        """校验 PDF、SHA-256 去重/同书自动升级入库，并对 PDF 书签进行自动质量校验。"""
        if not pdf_bytes or not pdf_bytes.startswith(b"%PDF"):
            raise ValueError("上传的文件不是有效的 PDF 格式")

        sha = hashlib.sha256(pdf_bytes).hexdigest()
        file_md5 = hashlib.md5(pdf_bytes).hexdigest()
        self._db.run_migrations()
        existing_update_id: str | None = None
        with self._db.connect() as conn:
            existing = conn.execute("SELECT id FROM textbooks WHERE sha256 = ?", (sha,)).fetchone()
            if existing is not None:
                res = self.get_textbook(existing["id"])
                res["book_updated"] = False
                res["changed_pages"] = 0
                return res
            # 1) 若同一智慧教育平台教材发布了新版本 PDF（zxx_content_id 相同但 sha256 变化），自动就地升级
            if zxx_content_id:
                same_zxx = conn.execute(
                    "SELECT id FROM textbooks WHERE zxx_content_id = ?", (zxx_content_id,)
                ).fetchone()
                if same_zxx is not None:
                    existing_update_id = str(same_zxx["id"])
            # 2) 本地上传修订版 PDF 时，按同名或「同年级+同学科+同册次+同版本」自动匹配已有书就地升级，避免重复建书
            if existing_update_id is None and source_type == "local":
                existing_update_id = self._find_matching_existing_book_id(
                    conn,
                    title=title,
                    grade=grade,
                    term=term,
                    subject=subject,
                    publisher=publisher,
                )

        if existing_update_id is not None:
            return await self.update_textbook_pdf(
                existing_update_id,
                pdf_bytes,
                title=title,
                remote_version=remote_version,
            )

        try:
            doc = fitz.open(stream=pdf_bytes, filetype="pdf")
            page_count = len(doc)
        except Exception as exc:
            raise ValueError(f"无法打开或解析 PDF 文件: {exc}") from exc

        tb_id = f"tb_{uuid.uuid4().hex[:10]}"
        dest = self._books_dir() / f"{_sanitize_stem(title)}_{tb_id}.pdf"
        dest.write_bytes(pdf_bytes)

        with self._db.connect() as conn:
            conn.execute(
                """
                INSERT INTO textbooks (
                    id, title, stage, grade, term, subject, publisher,
                    source_type, zxx_content_id, file_path, sha256, page_count,
                    toc_status, toc_source, file_md5, zxx_remote_version, pending_diff_sync
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending', '', ?, ?, 0)
                """,
                (
                    tb_id, title.strip() or "未命名教材", stage or "junior",
                    grade.strip(), term.strip(), subject.strip() or "数学",
                    publisher.strip(), source_type, zxx_content_id,
                    str(dest.resolve()), sha, page_count,
                    file_md5, (remote_version or "").strip(),
                ),
            )

        units = self._extract_pdf_bookmarks_toc(doc)
        doc.close()

        if units:
            saved = self._save_chapters(tb_id, units, page_count, toc_source="bookmark", toc_status="ready")
            needs_ai, reason = evaluate_toc_needs_ai(
                {"toc_status": "ready", "toc_source": "bookmark", "page_count": page_count},
                saved,
            )
            if needs_ai:
                logger.info("教材 %s 原生书签未通过自动目录质检（%s），将自动触发 AI 视觉目录识别", tb_id, reason)
                with self._db.connect() as conn:
                    conn.execute("UPDATE textbooks SET toc_status = 'pending' WHERE id = ?", (tb_id,))
        else:
            # 无原生书签：先建临时页段框架便于预览，同时标记 toc_status=pending 由流水线自动 AI 识别目录
            fallback = self._build_fallback_chunks(page_count)
            self._save_chapters(tb_id, fallback, page_count, toc_source="fallback", toc_status="pending")

        out = self.get_textbook(tb_id)
        out["book_updated"] = False
        out["changed_pages"] = 0
        return out

    async def update_textbook_pdf(
        self,
        textbook_id: str,
        pdf_bytes: bytes,
        *,
        title: str | None = None,
        remote_version: str = "",
    ) -> dict[str, Any]:
        """更新已有教材的新版 PDF：仅失效文本发生变化的页码与受影响章节，保留未变页缓存与学生进度，并自动标记待差异同步。"""
        if not pdf_bytes or not pdf_bytes.startswith(b"%PDF"):
            raise ValueError("上传的文件不是有效的 PDF 格式")
        old_book = self.get_textbook(textbook_id)
        new_sha = hashlib.sha256(pdf_bytes).hexdigest()
        new_md5 = hashlib.md5(pdf_bytes).hexdigest()
        if new_sha == old_book.get("sha256"):
            if remote_version or not old_book.get("file_md5"):
                with self._db.connect() as conn:
                    conn.execute(
                        "UPDATE textbooks SET file_md5 = ?, zxx_remote_version = CASE WHEN ? != '' THEN ? ELSE zxx_remote_version END WHERE id = ?",
                        (new_md5, remote_version.strip(), remote_version.strip(), textbook_id),
                    )
            res = self.get_textbook(textbook_id)
            res["book_updated"] = False
            res["changed_pages"] = 0
            return res

        try:
            doc = fitz.open(stream=pdf_bytes, filetype="pdf")
            new_page_count = len(doc)
        except Exception as exc:
            raise ValueError(f"无法打开新版 PDF 文件: {exc}") from exc

        # 对比旧缓存页与新版文本，找出实际发生变动的页码
        with self._db.connect() as conn:
            old_pages = {
                int(r["page_no"]): (str(r["parser_type"]), str(r["markdown_content"] or ""))
                for r in conn.execute(
                    "SELECT page_no, parser_type, markdown_content FROM parsed_pages WHERE textbook_id = ?",
                    (textbook_id,),
                ).fetchall()
            }
            has_existing_guides = bool(
                conn.execute("SELECT 1 FROM knowledge_guides WHERE textbook_id = ? LIMIT 1", (textbook_id,)).fetchone()
                or conn.execute("SELECT 1 FROM breakthrough_guides WHERE textbook_id = ? LIMIT 1", (textbook_id,)).fetchone()
            )

        changed_page_nos: set[int] = set()
        for pno in range(1, new_page_count + 1):
            new_raw = _strip_watermark(doc.load_page(pno - 1).get_text("text") or "")
            old_entry = old_pages.get(pno)
            if old_entry is None:
                changed_page_nos.add(pno)
            elif old_entry[0] == "text":
                if compact_chapter_md(new_raw, max_chars=0) != compact_chapter_md(old_entry[1], max_chars=0):
                    changed_page_nos.add(pno)
            else:
                # 原来是 VLM 页：当 PDF 文件整体更新且缺少文本比对依据时标记待刷新
                changed_page_nos.add(pno)

        units = self._extract_pdf_bookmarks_toc(doc)
        doc.close()

        final_title = (title or "").strip() or old_book["title"]
        dest = self._books_dir() / f"{_sanitize_stem(final_title)}_{textbook_id}_{new_sha[:6]}.pdf"
        dest.write_bytes(pdf_bytes)
        old_path = Path(old_book["file_path"])

        with self._db.connect() as conn:
            conn.execute(
                """
                UPDATE textbooks
                SET title = ?, file_path = ?, sha256 = ?, file_md5 = ?, page_count = ?,
                    zxx_remote_version = CASE WHEN ? != '' THEN ? ELSE zxx_remote_version END,
                    pending_diff_sync = ?
                WHERE id = ?
                """,
                (
                    final_title,
                    str(dest.resolve()),
                    new_sha,
                    new_md5,
                    new_page_count,
                    remote_version.strip(),
                    remote_version.strip(),
                    1 if has_existing_guides else 0,
                    textbook_id,
                ),
            )
            # 删除超出新页数或发生变化的页面缓存，未变页保留缓存节省 Token
            conn.execute("DELETE FROM parsed_pages WHERE textbook_id = ? AND page_no > ?", (textbook_id, new_page_count))
            if changed_page_nos:
                ph = ",".join("?" for _ in changed_page_nos)
                conn.execute(
                    f"DELETE FROM parsed_pages WHERE textbook_id = ? AND page_no IN ({ph})",
                    [textbook_id, *sorted(changed_page_nos)],
                )

        if old_path.is_file() and old_path.resolve() != dest.resolve():
            try:
                old_path.unlink()
            except OSError:
                pass

        if units:
            saved = self._save_chapters(textbook_id, units, new_page_count, toc_source="bookmark", toc_status="ready")
            needs_ai, reason = evaluate_toc_needs_ai(
                {"toc_status": "ready", "toc_source": "bookmark", "page_count": new_page_count},
                saved,
            )
            if needs_ai:
                logger.info("更新后的教材 %s 书签未通过目录质检（%s），标记自动 AI 识别目录", textbook_id, reason)
                with self._db.connect() as conn:
                    conn.execute("UPDATE textbooks SET toc_status = 'pending' WHERE id = ?", (textbook_id,))
        else:
            # 无原生书签时标记待重识目录（清除旧 ai 标记以便按新版 PDF 重新识别）
            with self._db.connect() as conn:
                conn.execute("UPDATE textbooks SET toc_status = 'pending', toc_source = '' WHERE id = ?", (textbook_id,))

        # 仅将覆盖了变动页码的章节标记为待重析，其余未变章节保持 parsed 与原 content_hash
        if changed_page_nos:
            with self._db.connect() as conn:
                chs = conn.execute(
                    "SELECT id, start_page, end_page FROM textbook_chapters WHERE textbook_id = ?",
                    (textbook_id,),
                ).fetchall()
                affected = [
                    c["id"]
                    for c in chs
                    if any(int(c["start_page"]) <= p <= int(c["end_page"]) for p in changed_page_nos)
                ]
                if affected:
                    ph = ",".join("?" for _ in affected)
                    conn.execute(
                        f"UPDATE textbook_chapters SET parse_status = 'pending', updated_at = datetime('now') WHERE id IN ({ph})",
                        affected,
                    )

        updated = self.get_textbook(textbook_id)
        updated["book_updated"] = True
        updated["changed_pages"] = len(changed_page_nos)
        return updated

    async def ingest_from_zxx(self, content_id: str) -> dict[str, Any]:
        """从国家中小学智慧教育平台下载 PDF 并入库到教材书架。"""
        pdf_bytes, meta = await self._zxx.download_pdf_bytes(content_id)
        return await self.ingest_pdf_bytes(
            pdf_bytes,
            title=str(meta.get("title") or content_id),
            stage=str(meta.get("stage") or "junior"),
            grade=str(meta.get("grade") or ""),
            term=str(meta.get("term") or ""),
            subject=str(meta.get("subject") or "数学"),
            publisher=str(meta.get("publisher") or ""),
            source_type="zxx",
            zxx_content_id=content_id,
            remote_version=str(meta.get("remote_version") or ""),
        )

    async def check_and_auto_update_zxx_books(self, *, only_textbook_ids: list[str] | None = None) -> dict[str, Any]:
        """巡检书架中所有智慧教育平台入库教材：比对远程 ti_md5/版本指纹，发现新版时自动下载并就地更新 PDF。"""
        self._db.run_migrations()
        with self._db.connect() as conn:
            rows = conn.execute(
                """
                SELECT id, title, zxx_content_id, file_path, file_md5, zxx_remote_version
                FROM textbooks
                WHERE source_type = 'zxx' AND zxx_content_id IS NOT NULL AND zxx_content_id != ''
                ORDER BY created_at DESC
                """
            ).fetchall()

        target_rows = [dict(r) for r in rows]
        if only_textbook_ids is not None:
            allowed = {str(x).strip() for x in only_textbook_ids if str(x).strip()}
            target_rows = [r for r in target_rows if r["id"] in allowed]

        checked = 0
        updated_books: list[dict[str, Any]] = []
        skipped_auth = 0
        errors: list[str] = []

        for row in target_rows:
            bid = row["id"]
            cid = str(row["zxx_content_id"] or "").strip()
            if not cid:
                continue
            local_md5 = str(row.get("file_md5") or "").strip().lower()
            if not local_md5 and row.get("file_path"):
                p = Path(row["file_path"])
                if p.is_file():
                    try:
                        local_md5 = await asyncio.to_thread(_compute_file_md5, p)
                        with self._db.connect() as conn:
                            conn.execute("UPDATE textbooks SET file_md5 = ? WHERE id = ?", (local_md5, bid))
                    except OSError:
                        local_md5 = ""

            remote = await self._zxx.fetch_remote_version_info(cid)
            if not remote:
                continue
            checked += 1
            remote_md5 = str(remote.get("ti_md5") or "").strip().lower()
            remote_fp = str(remote.get("version_fingerprint") or "").strip()
            old_fp = str(row.get("zxx_remote_version") or "").strip()

            changed = False
            if remote_md5 and local_md5:
                changed = remote_md5 != local_md5
            elif remote_fp and old_fp:
                changed = remote_fp != old_fp
            elif remote_fp and not old_fp:
                # 首次建立版本基线，不触发误下载
                with self._db.connect() as conn:
                    conn.execute("UPDATE textbooks SET zxx_remote_version = ? WHERE id = ?", (remote_fp, bid))
                continue

            if not changed:
                if remote_fp and remote_fp != old_fp:
                    with self._db.connect() as conn:
                        conn.execute("UPDATE textbooks SET zxx_remote_version = ? WHERE id = ?", (remote_fp, bid))
                continue

            # 远程教材确已发布新版 PDF -> 自动静默拉取并就地升级
            try:
                pdf_bytes, meta = await self._zxx.download_pdf_bytes(cid)
                res = await self.update_textbook_pdf(
                    bid,
                    pdf_bytes,
                    title=str(remote.get("title") or meta.get("title") or row["title"]),
                    remote_version=remote_fp,
                )
                if res.get("book_updated"):
                    updated_books.append(
                        {
                            "id": bid,
                            "title": res["title"],
                            "changed_pages": int(res.get("changed_pages") or 0),
                        }
                    )
                    logger.info(
                        "自动检测到智慧教育平台新版教材《%s》（%s），已完成就地更新（变动 %s 页）",
                        res["title"],
                        bid,
                        res.get("changed_pages", 0),
                    )
            except Exception as exc:
                err_code = getattr(exc, "code", "")
                if err_code in ("AUTH_MISSING", "AUTH_EXPIRED"):
                    skipped_auth += 1
                    logger.info("检测到教材《%s》有新版但平台未登录/凭据失效，待重新登录后自动更新", row["title"])
                else:
                    errors.append(f"《{row['title']}》: {exc}")
                    logger.warning("自动更新智慧平台教材《%s》失败: %s", row["title"], exc)

        summary = {
            "checked": checked,
            "updated_count": len(updated_books),
            "updated_books": updated_books,
            "skipped_auth": skipped_auth,
            "errors": errors,
        }
        import time as _time
        self._db.set_setting(
            "zxx_auto_update_state",
            {
                "last_checked_ts": int(_time.time()),
                "checked": checked,
                "updated_count": len(updated_books),
                "updated_titles": [b["title"] for b in updated_books],
                "skipped_auth": skipped_auth,
            },
        )
        return summary

    async def extract_toc_with_ai(self, textbook_id: str) -> dict[str, Any]:
        """优先将教材真实「目录」页渲染为清晰图片交由视觉 AI 识别，并结合正文页脚自动校对印刷页码偏移量，避免多栏纯文本乱序。"""
        book = self.get_textbook(textbook_id)
        settings = self._config_loader.load()
        scan_pages = min(book["page_count"], max(16, settings.parser.toc_scan_pages))
        toc_indices, detected_offset, fallback_chunks, toc_images = await asyncio.to_thread(
            _render_toc_sync, book["file_path"], scan_pages
        )

        toc_pages_desc = "、".join(f"第{i + 1}页" for i in toc_indices)
        offset_note = (
            f"程序已从正文页脚精确校验：PDF页码 = 书本印刷页码 + {detected_offset}（你只需准确抄录目录图上的印刷起始页码 book_start_page 即可，无需手工换算）。"
            if detected_offset is not None
            else "请准确读取目录图上的每个单元标题及其右侧印刷起始页码 book_start_page（若目录无印刷页码则直接给出 start_page）。"
        )
        base_prompt = (
            f"教材名称：《{book['title']}》（学科：{book['subject']}，年级：{book.get('grade') or '未知'}，共 {book['page_count']} 页）。\n"
            f"以下图片为教材的目录相关页面（PDF {toc_pages_desc}）。{offset_note}\n"
            "请仔细对照目录图片的视觉行/列对齐关系，按顺序列出全书全部并列的一级教学单元（不要把多个并列单元合并到同一个单元的 sections 中）。"
        )

        result: dict[str, Any] | None = None
        if toc_images:
            try:
                result = await self._ai.complete_json(
                    TOC_EXTRACTION_SYSTEM,
                    base_prompt,
                    role="vision",
                    images=toc_images,
                    temperature=0.1,
                    thinking_budget=0,
                )
            except Exception as vis_exc:
                if fallback_chunks:
                    logger.warning("视觉 AI 识别目录失败，降级使用坐标排序文本尝试: %s", vis_exc)
                else:
                    raise

        if result is None:
            if not fallback_chunks:
                raise ValueError("未能从教材前几页提取到可读内容")
            text_prompt = base_prompt + "\n\n【目录页坐标排序文本参考】\n" + "\n".join(fallback_chunks)
            result = await self._ai.complete_json(
                TOC_EXTRACTION_SYSTEM,
                text_prompt,
                role="text",
                temperature=0.1,
                thinking_budget=0,
            )

        raw_chapters = result.get("chapters")
        if not isinstance(raw_chapters, list) or not raw_chapters:
            raise ValueError("AI 未能识别出有效的单元目录结构")

        normalized = _normalize_ai_toc_chapters(
            raw_chapters,
            total_pages=book["page_count"],
            detected_offset=detected_offset,
            ai_offset=_safe_int(result.get("page_offset")),
            content_end_book_page=_safe_int(result.get("content_end_book_page")),
        )
        if not normalized:
            raise ValueError("AI 目录结果缺少有效页码信息")

        self._save_chapters(textbook_id, normalized, book["page_count"], toc_source="ai", toc_status="ready")
        return self.get_textbook(textbook_id)

    def save_manual_chapters(self, textbook_id: str, chapters: list[dict[str, Any]]) -> dict[str, Any]:
        """支持用户在设置页手工微调单元/章节名称与页码范围。"""
        book = self.get_textbook(textbook_id)
        self._save_chapters(textbook_id, chapters, book["page_count"], toc_source="manual", toc_status="ready")
        return self.get_textbook(textbook_id)

    async def parse_chapter_on_demand(
        self,
        chapter_id: str,
        *,
        force: bool = False,
        vlm_concurrency: int = 4,
    ) -> dict[str, Any]:
        """按需解析单个单元/章节的所有页码（工作线程提取 PDF + 扫描页并发调用视觉 AI 并持久化缓存）。"""
        self._db.run_migrations()
        with self._db.connect() as conn:
            ch = conn.execute("SELECT * FROM textbook_chapters WHERE id = ?", (chapter_id,)).fetchone()
            if ch is None:
                raise KeyError(f"章节不存在: {chapter_id}")
            book = conn.execute("SELECT * FROM textbooks WHERE id = ?", (ch["textbook_id"],)).fetchone()
            if book is None:
                raise KeyError("所属教材不存在")

        ch_dict = dict(ch)
        book_dict = dict(book)
        start_p = max(1, int(ch_dict["start_page"]))
        end_p = min(int(book_dict["page_count"]), max(start_p, int(ch_dict["end_page"])))
        settings = self._config_loader.load()

        with self._db.connect() as conn:
            conn.execute(
                "UPDATE textbook_chapters SET parse_status = 'parsing', updated_at = datetime('now') WHERE id = ?",
                (chapter_id,),
            )

        try:
            # 1) 一次性读取已缓存页面，找出需要新解析的页码
            cached_map: dict[int, str] = {}
            if not force:
                with self._db.connect() as conn:
                    rows = conn.execute(
                        """
                        SELECT page_no, markdown_content FROM parsed_pages
                        WHERE textbook_id = ? AND page_no BETWEEN ? AND ?
                        """,
                        (book_dict["id"], start_p, end_p),
                    ).fetchall()
                for r in rows:
                    txt = (r["markdown_content"] or "").strip()
                    if txt:
                        cached_map[int(r["page_no"])] = txt

            missing_pages = [p for p in range(start_p, end_p + 1) if p not in cached_map]

            # 2) 在后台工作线程安全执行 PyMuPDF 文本提取与图片渲染，避免阻塞异步事件循环
            text_pages, vlm_jobs = await asyncio.to_thread(
                _extract_chapter_pages_sync,
                book_dict["file_path"],
                missing_pages,
                min_text_chars=settings.parser.min_text_chars_per_page,
                max_image_ratio=settings.parser.max_image_coverage_ratio,
                render_dpi=settings.parser.render_dpi,
                sufficient_text_chars_override=settings.parser.sufficient_text_chars_override,
            )

            # 3) 对需要视觉识图的页面并发调用 VLM（受信号量限流保护）
            new_rows: list[tuple[str, str, int, str, str]] = [
                (f"pg_{uuid.uuid4().hex[:10]}", book_dict["id"], pno, "text", md)
                for pno, md in text_pages.items()
            ]
            page_results: dict[int, str] = dict(cached_map)
            page_results.update(text_pages)

            if vlm_jobs:
                sem = asyncio.Semaphore(max(1, min(int(vlm_concurrency), 8)))
                ai_st = {}
                try:
                    ai_st = self._ai.get_config_state()
                except Exception:
                    ai_st = {}
                prefer_local_ocr = (
                    str(ai_st.get("active_vision_provider") or "").lower() == "ollama_local"
                    and is_rapidocr_available()
                )

                async def _parse_one_vlm(pno: int, img_bytes: bytes, fallback_raw: str) -> tuple[int, str, str]:
                    async with sem:
                        # 离线模式下优先采用本机 RapidOCR（纯 CPU 秒级），避免无独显时多模态小模型逐页 OCR 过慢
                        if prefer_local_ocr:
                            ocr_md = await asyncio.to_thread(ocr_image_bytes, img_bytes)
                            if len(ocr_md.strip()) >= 30:
                                return pno, "rapidocr", ocr_md
                        try:
                            md_out = await self._ai.complete(
                                [
                                    {"role": "system", "content": PAGE_VISION_PARSE_SYSTEM},
                                    {
                                        "role": "user",
                                        "content": [
                                            {"type": "text", "text": f"这是教材《{book_dict['title']}》第 {pno} 页，请精准转录为 Markdown 与 LaTeX。"},
                                            {"type": "image_bytes", "data": img_bytes, "mime_type": "image/jpeg"},
                                        ],
                                    },
                                ],
                                role="vision",
                                temperature=0.1,
                                thinking_budget=0,
                            )
                            return pno, "vlm", md_out
                        except Exception as exc:
                            if is_rapidocr_available():
                                ocr_md = await asyncio.to_thread(ocr_image_bytes, img_bytes)
                                if ocr_md.strip():
                                    logger.warning("视觉解析第 %s 页失败，已降级为本机 RapidOCR 离线识别: %s", pno, exc)
                                    return pno, "rapidocr", ocr_md
                            if fallback_raw:
                                logger.warning("视觉解析第 %s 页失败，回退文本层: %s", pno, exc)
                                return pno, "text", fallback_raw
                            raise

                vlm_results = await asyncio.gather(
                    *(_parse_one_vlm(pno, img_b, raw_t) for pno, img_b, raw_t in vlm_jobs)
                )
                for pno, ptype, md_out in vlm_results:
                    page_results[pno] = md_out
                    new_rows.append((f"pg_{uuid.uuid4().hex[:10]}", book_dict["id"], pno, ptype, md_out))

            # 4) 批量持久化解析缓存，大幅减少 SQLite 写锁竞争
            if new_rows:
                with self._db.connect() as conn:
                    conn.executemany(
                        """
                        INSERT INTO parsed_pages (id, textbook_id, page_no, parser_type, markdown_content, updated_at)
                        VALUES (?, ?, ?, ?, ?, datetime('now'))
                        ON CONFLICT(textbook_id, page_no) DO UPDATE SET
                            parser_type = excluded.parser_type,
                            markdown_content = excluded.markdown_content,
                            updated_at = datetime('now')
                        """,
                        new_rows,
                    )

            parsed_texts = [f"### 第 {pno} 页\n{page_results.get(pno, '')}" for pno in range(start_p, end_p + 1)]
            combined = "\n\n".join(parsed_texts)
            summary = combined[:220].replace("\n", " ").strip()
            c_hash = compute_content_hash(combined)
            with self._db.connect() as conn:
                conn.execute(
                    """
                    UPDATE textbook_chapters
                    SET parse_status = 'parsed', parsed_summary = ?, content_hash = ?, updated_at = datetime('now')
                    WHERE id = ?
                    """,
                    (summary, c_hash, chapter_id),
                )
            return {
                "chapter_id": chapter_id,
                "textbook_id": book_dict["id"],
                "title": ch_dict["title"],
                "start_page": start_p,
                "end_page": end_p,
                "page_count": end_p - start_p + 1,
                "content_hash": c_hash,
                "content_md": combined,
            }
        except Exception:
            with self._db.connect() as conn:
                conn.execute(
                    "UPDATE textbook_chapters SET parse_status = 'failed', updated_at = datetime('now') WHERE id = ?",
                    (chapter_id,),
                )
            raise

    async def get_chapter_content_md(self, chapter_id: str) -> tuple[dict[str, Any], dict[str, Any], str]:
        """获取章节及其所属教材信息和已解析内容；若尚未解析则自动按需触发解析并缓存。"""
        self._db.run_migrations()
        with self._db.connect() as conn:
            ch = conn.execute("SELECT * FROM textbook_chapters WHERE id = ?", (chapter_id,)).fetchone()
            if ch is None:
                raise KeyError(f"章节不存在: {chapter_id}")
            book = conn.execute("SELECT * FROM textbooks WHERE id = ?", (ch["textbook_id"],)).fetchone()
            if book is None:
                raise KeyError("所属教材不存在")
            pages = conn.execute(
                """
                SELECT page_no, markdown_content FROM parsed_pages
                WHERE textbook_id = ? AND page_no BETWEEN ? AND ?
                ORDER BY page_no ASC
                """,
                (ch["textbook_id"], ch["start_page"], ch["end_page"]),
            ).fetchall()

        ch_dict = dict(ch)
        book_dict = dict(book)
        expected_pages = max(1, int(ch_dict["end_page"]) - int(ch_dict["start_page"]) + 1)
        if ch_dict["parse_status"] != "parsed" or len(pages) < expected_pages:
            parsed = await self.parse_chapter_on_demand(chapter_id)
            return book_dict, ch_dict, parsed["content_md"]

        content_md = "\n\n".join(f"### 第 {p['page_no']} 页\n{p['markdown_content']}" for p in pages)
        return book_dict, ch_dict, content_md

    async def parse_all_units(self, textbook_id: str) -> dict[str, Any]:
        """一键解析整本教材的所有章与小节（先解析章缓存页码，小节自动秒命中页缓存）。"""
        book = self.get_textbook(textbook_id)
        chapters = book["chapters"]
        top_units = [c for c in chapters if c["level"] == "unit"]
        sections = [c for c in chapters if c["level"] != "unit"]
        parsed_count = 0
        for u in [*top_units, *sections]:
            await self.parse_chapter_on_demand(u["id"])
            parsed_count += 1
        return {"textbook_id": textbook_id, "parsed_units": parsed_count}
