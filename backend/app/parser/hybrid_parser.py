"""按单元按需混合解析引擎（文本层探测/提取 + VLM/OCR 图像插件分流 + 逐页持久化缓存）。"""

from __future__ import annotations

import re
import uuid
from pathlib import Path
from typing import Any, Literal

import pymupdf

from app.config.loader import ConfigLoader
from app.db.connection import DatabaseManager
from app.llm import TokenUsage
from app.parser.base import (
    BasePageImageParser,
    PageParserType,
    QualityFlag,
    fetch_textbook_record,
    render_pdf_page_png,
    require_max_image_coverage,
    require_min_text_chars,
    require_render_dpi,
    resolve_textbook_pdf_path,
    row_to_parsed_page_dict,
)
from app.tasks import TaskContext

_CID_FALLBACK_RE = re.compile(r"\(cid:\d+\)")
_MULTI_BLANK_LINES_RE = re.compile(r"\n{3,}")


def _compute_rect_union_area(rects: list[tuple[float, float, float, float]]) -> float:
    """使用垂直扫描线精确计算多个轴对齐矩形的并集面积，避免重叠图像重复计数。"""
    if not rects:
        return 0.0
    xs = sorted({x for x0, _, x1, _ in rects for x in (x0, x1)})
    if len(xs) < 2:
        return 0.0

    total_area = 0.0
    for idx in range(len(xs) - 1):
        seg_x0 = xs[idx]
        seg_x1 = xs[idx + 1]
        dx = seg_x1 - seg_x0
        if dx <= 0.0:
            continue

        y_intervals = sorted(
            (y0, y1)
            for x0, y0, x1, y1 in rects
            if x0 <= seg_x0 and x1 >= seg_x1 and y1 > y0
        )
        if not y_intervals:
            continue

        covered_y = 0.0
        cur_start, cur_end = y_intervals[0]
        for y0, y1 in y_intervals[1:]:
            if y0 <= cur_end:
                if y1 > cur_end:
                    cur_end = y1
            else:
                covered_y += cur_end - cur_start
                cur_start, cur_end = y0, y1
        covered_y += cur_end - cur_start
        total_area += dx * covered_y

    return total_area


def _compute_image_coverage_ratio(page: pymupdf.Page) -> float:
    """计算单页上所有嵌入/内联图像裁剪到页面边界后的并集面积占比（0.0~1.0）。"""
    page_rect = page.rect
    page_area = float(abs(page_rect.width * page_rect.height))
    if page_area <= 0.0:
        return 1.0

    px0, py0, px1, py1 = float(page_rect.x0), float(page_rect.y0), float(page_rect.x1), float(page_rect.y1)
    clipped_rects: list[tuple[float, float, float, float]] = []
    for info in page.get_image_info():
        bbox = info.get("bbox")
        if not bbox or len(bbox) != 4:
            continue
        x0 = max(px0, float(bbox[0]))
        y0 = max(py0, float(bbox[1]))
        x1 = min(px1, float(bbox[2]))
        y1 = min(py1, float(bbox[3]))
        if x1 > x0 and y1 > y0:
            clipped_rects.append((x0, y0, x1, y1))

    if not clipped_rects:
        return 0.0
    union_area = _compute_rect_union_area(clipped_rects)
    return min(1.0, max(0.0, union_area / page_area))


def _has_garbled_or_broken_text(raw_text: str) -> bool:
    """检测 PDF 文本层是否包含私用区乱码（\\ue000-\\uf8ff）、替换符（\\ufffd）、控制字符或残缺字形标记。"""
    for ch in raw_text:
        code = ord(ch)
        if 0xE000 <= code <= 0xF8FF or code == 0xFFFD:
            return True
        if (code < 0x20 and ch not in "\t\n\r") or code == 0x7F:
            return True
    if _CID_FALLBACK_RE.search(raw_text):
        return True
    return False


def _extract_clean_page_text(page: pymupdf.Page) -> str:
    """从 PDF 单页提取规范化纯文本内容。"""
    raw = (page.get_text("text") or "").replace("\r\n", "\n").replace("\r", "\n")
    lines = [line.rstrip() for line in raw.split("\n")]
    normalized = "\n".join(lines).strip()
    return _MULTI_BLANK_LINES_RE.sub("\n\n", normalized)


def _inspect_loaded_page_mode(
    page: pymupdf.Page,
    min_text_chars: int,
    max_image_ratio: float,
) -> Literal["text", "vlm"]:
    """对已加载的 PyMuPDF Page 执行纯文本 vs 视觉模型（VLM/OCR）分流判定。"""
    raw_text = page.get_text("text") or ""
    effective_chars = sum(1 for ch in raw_text if not ch.isspace())
    if effective_chars < min_text_chars:
        return "vlm"
    if _has_garbled_or_broken_text(raw_text):
        return "vlm"
    coverage = _compute_image_coverage_ratio(page)
    if coverage > max_image_ratio:
        return "vlm"
    return "text"


class HybridUnitParser:
    """按单元按需混合解析引擎：纯文本直提、扫描/公式页交由图像插件解析并逐页持久化缓存。"""

    def __init__(
        self,
        config_loader: ConfigLoader,
        db: DatabaseManager,
        image_parser: BasePageImageParser,
    ) -> None:
        self._config_loader = config_loader
        self._db = db
        self._image_parser = image_parser

    def inspect_page_mode(self, pdf_path: Path, page_no: int) -> Literal["text", "vlm"]:
        """综合配置阈值（有效字符数、图像覆盖率）与私用区乱码字符，判定单页解析模式。"""
        if page_no < 1:
            raise ValueError(f"页码必须大于等于 1，当前为: {page_no}")
        target_path = Path(pdf_path)
        if not target_path.is_file():
            raise FileNotFoundError(f"PDF 文件不存在: {target_path}")

        settings = self._config_loader.load()
        min_text_chars = require_min_text_chars(settings)
        max_image_ratio = require_max_image_coverage(settings)

        with pymupdf.open(str(target_path)) as doc:
            page_count = int(doc.page_count)
            if page_no > page_count:
                raise ValueError(f"请求页码 {page_no} 超出 PDF 总页数 ({page_count})")
            page = doc.load_page(page_no - 1)
            return _inspect_loaded_page_mode(page, min_text_chars, max_image_ratio)

    def render_page_png(
        self,
        textbook_id: str,
        page_no: int,
        dpi: int | None = None,
    ) -> bytes:
        """渲染教材指定物理页为 PNG 图像字节，供前端原页对照预览或单页解析使用。"""
        effective_dpi = dpi if dpi is not None else require_render_dpi(self._config_loader.load())
        textbook = fetch_textbook_record(self._db, textbook_id)
        pdf_path = resolve_textbook_pdf_path(textbook)
        png_bytes, _, _ = render_pdf_page_png(pdf_path, page_no, effective_dpi)
        return png_bytes

    def _fetch_unit_with_textbook(self, unit_id: str) -> dict[str, Any]:
        """联合查询单元及其所属教材元数据，不存在时抛出 ValueError。"""
        clean_id = (unit_id or "").strip()
        if not clean_id:
            raise ValueError("单元 ID 不能为空")
        with self._db.connect() as conn:
            row = conn.execute(
                """
                SELECT
                    u.id AS unit_id,
                    u.textbook_id AS textbook_id,
                    u.parent_id AS parent_id,
                    u.level AS level,
                    u.title AS unit_title,
                    u.sort_order AS sort_order,
                    u.start_page AS start_page,
                    u.end_page AS end_page,
                    u.parse_status AS parse_status,
                    t.title AS textbook_title,
                    t.stage AS stage,
                    t.grade AS grade,
                    t.subject AS subject,
                    t.file_path AS file_path,
                    t.page_count AS page_count
                FROM textbook_units u
                INNER JOIN textbooks t ON t.id = u.textbook_id
                WHERE u.id = ?
                """,
                (clean_id,),
            ).fetchone()
        if row is None:
            raise ValueError(f"教材单元不存在: {clean_id}")
        return dict(row)

    def _get_cached_page(self, textbook_id: str, page_no: int) -> dict[str, Any] | None:
        """从 parsed_pages 查询单页缓存，未命中返回 None。"""
        with self._db.connect() as conn:
            row = conn.execute(
                "SELECT * FROM parsed_pages WHERE textbook_id = ? AND page_no = ?",
                (textbook_id, page_no),
            ).fetchone()
        if row is None:
            return None
        return row_to_parsed_page_dict(row)

    def _upsert_parsed_page(
        self,
        *,
        textbook_id: str,
        page_no: int,
        parser_type: PageParserType,
        markdown_content: str,
        has_figures: bool,
        quality_flag: QualityFlag,
    ) -> dict[str, Any]:
        """立即将单页解析结果原子提交写入 parsed_pages 持久化缓存表。"""
        page_id = uuid.uuid4().hex
        with self._db.connect() as conn:
            conn.execute(
                """
                INSERT INTO parsed_pages (
                    id, textbook_id, page_no, parser_type,
                    markdown_content, has_figures, quality_flag, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, datetime('now'))
                ON CONFLICT(textbook_id, page_no) DO UPDATE SET
                    parser_type = excluded.parser_type,
                    markdown_content = excluded.markdown_content,
                    has_figures = excluded.has_figures,
                    quality_flag = excluded.quality_flag,
                    updated_at = datetime('now')
                """,
                (
                    page_id,
                    textbook_id,
                    int(page_no),
                    parser_type,
                    markdown_content,
                    1 if has_figures else 0,
                    quality_flag,
                ),
            )
            saved = conn.execute(
                "SELECT * FROM parsed_pages WHERE textbook_id = ? AND page_no = ?",
                (textbook_id, int(page_no)),
            ).fetchone()
        assert saved is not None
        return row_to_parsed_page_dict(saved)

    def _sync_completed_unit_statuses(self, textbook_id: str, completed_unit_id: str) -> None:
        """将目标单元以及同教材内所有页码均已落入缓存的单元/课节同步标为 parsed。"""
        with self._db.connect() as conn:
            cached_rows = conn.execute(
                "SELECT page_no FROM parsed_pages WHERE textbook_id = ?",
                (textbook_id,),
            ).fetchall()
            cached_set = {int(r["page_no"]) for r in cached_rows}

            unit_rows = conn.execute(
                "SELECT id, start_page, end_page, parse_status FROM textbook_units WHERE textbook_id = ?",
                (textbook_id,),
            ).fetchall()

            ids_to_mark: list[str] = []
            for u_row in unit_rows:
                uid = str(u_row["id"])
                u_start = int(u_row["start_page"])
                u_end = int(u_row["end_page"])
                if uid == completed_unit_id or all(
                    pno in cached_set for pno in range(u_start, u_end + 1)
                ):
                    if str(u_row["parse_status"]) != "parsed":
                        ids_to_mark.append(uid)

            for uid in ids_to_mark:
                conn.execute(
                    "UPDATE textbook_units SET parse_status = 'parsed' WHERE id = ?",
                    (uid,),
                )

    def _extract_text_layer_page(
        self,
        pdf_path: Path,
        page_no: int,
    ) -> tuple[str, bool]:
        """提取纯文本模式单页的 Markdown 文本及是否附带小幅插图标记。"""
        with pymupdf.open(str(pdf_path)) as doc:
            page_count = int(doc.page_count)
            if page_no < 1 or page_no > page_count:
                raise ValueError(f"请求页码 {page_no} 超出 PDF 总页数 ({page_count})")
            page = doc.load_page(page_no - 1)
            text = _extract_clean_page_text(page)
            has_figures = len(page.get_image_info()) > 0
        return text, has_figures

    async def _parse_uncached_page(
        self,
        *,
        pdf_path: Path,
        textbook_id: str,
        page_no: int,
        mode: Literal["text", "vlm"],
        render_dpi: int,
        context: dict[str, Any],
    ) -> tuple[dict[str, Any], TokenUsage | None]:
        """根据解析模式提取单页内容、立即提交入库并返回记录及 Token 用量。"""
        if mode == "text":
            markdown_content, has_figures = self._extract_text_layer_page(pdf_path, page_no)
            record = self._upsert_parsed_page(
                textbook_id=textbook_id,
                page_no=page_no,
                parser_type="text",
                markdown_content=markdown_content,
                has_figures=has_figures,
                quality_flag="ok",
            )
            return record, None

        image_bytes, _, _ = render_pdf_page_png(pdf_path, page_no, render_dpi)
        # 单页解析前先锁定当前活跃子解析器，避免协程挂起期间热切换导致内容与 parser_type 不一致
        active_parser = (
            self._image_parser.resolve_active_parser()
            if hasattr(self._image_parser, "resolve_active_parser")
            else self._image_parser
        )
        parsed_result = await active_parser.parse_page_image(
            image_bytes, page_no, context
        )
        record = self._upsert_parsed_page(
            textbook_id=textbook_id,
            page_no=page_no,
            parser_type=active_parser.parser_type,
            markdown_content=parsed_result.markdown_content,
            has_figures=parsed_result.has_figures,
            quality_flag=parsed_result.quality_flag,
        )
        return record, parsed_result.usage

    def estimate_units_parse_work(self, unit_ids: list[str]) -> dict[str, Any]:
        """统计多个单元待补齐的纯文本页数、扫描 VLM 页数与已命中缓存页数（按教材与页码严格去重）。"""
        unique_unit_ids = list(dict.fromkeys(uid.strip() for uid in unit_ids if uid and uid.strip()))
        if not unique_unit_ids:
            return {
                "total_pages": 0,
                "cached_pages": 0,
                "missing_text_pages": 0,
                "missing_vlm_pages": 0,
                "unit_breakdown": [],
            }

        settings = self._config_loader.load()
        min_text_chars = require_min_text_chars(settings)
        max_image_ratio = require_max_image_coverage(settings)

        unit_records = [self._fetch_unit_with_textbook(uid) for uid in unique_unit_ids]
        textbook_ids = list(dict.fromkeys(str(rec["textbook_id"]) for rec in unit_records))

        # 一次性加载相关教材已缓存页集合
        cached_by_book: dict[str, set[int]] = {tb_id: set() for tb_id in textbook_ids}
        placeholders = ",".join("?" for _ in textbook_ids)
        with self._db.connect() as conn:
            rows = conn.execute(
                f"SELECT textbook_id, page_no FROM parsed_pages WHERE textbook_id IN ({placeholders})",
                textbook_ids,
            ).fetchall()
        for row in rows:
            cached_by_book.setdefault(str(row["textbook_id"]), set()).add(int(row["page_no"]))

        # 打开每本涉及的教材一次，惰性缓存 (textbook_id, page_no) -> mode
        book_paths: dict[str, Path] = {}
        for rec in unit_records:
            tb_id = str(rec["textbook_id"])
            if tb_id not in book_paths:
                book_paths[tb_id] = resolve_textbook_pdf_path(rec)

        inspected_mode_cache: dict[tuple[str, int], Literal["text", "vlm"]] = {}
        open_docs: dict[str, pymupdf.Document] = {}
        try:
            for tb_id, pdf_path in book_paths.items():
                open_docs[tb_id] = pymupdf.open(str(pdf_path))

            def _get_page_mode(tb_id: str, pno: int) -> Literal["text", "vlm"]:
                key = (tb_id, pno)
                if key in inspected_mode_cache:
                    return inspected_mode_cache[key]
                doc = open_docs[tb_id]
                if pno < 1 or pno > int(doc.page_count):
                    raise ValueError(
                        f"单元引用的页码 {pno} 超出教材 {tb_id} 总页数 ({doc.page_count})"
                    )
                mode = _inspect_loaded_page_mode(
                    doc.load_page(pno - 1), min_text_chars, max_image_ratio
                )
                inspected_mode_cache[key] = mode
                return mode

            global_seen_pages: set[tuple[str, int]] = set()
            global_cached = 0
            global_missing_text = 0
            global_missing_vlm = 0
            unit_breakdown: list[dict[str, Any]] = []

            for rec in unit_records:
                tb_id = str(rec["textbook_id"])
                u_start = int(rec["start_page"])
                u_end = int(rec["end_page"])
                doc_pages = int(open_docs[tb_id].page_count)
                if u_start < 1 or u_end > doc_pages or u_start > u_end:
                    raise ValueError(
                        f"单元 '{rec['unit_title']}' 页码区间无效 ({u_start}..{u_end})，教材总页数 {doc_pages}"
                    )

                u_cached = 0
                u_missing_text = 0
                u_missing_vlm = 0
                cached_set = cached_by_book.get(tb_id, set())

                for pno in range(u_start, u_end + 1):
                    page_key = (tb_id, pno)
                    is_cached = pno in cached_set
                    if is_cached:
                        u_cached += 1
                        if page_key not in global_seen_pages:
                            global_seen_pages.add(page_key)
                            global_cached += 1
                    else:
                        mode = _get_page_mode(tb_id, pno)
                        if mode == "text":
                            u_missing_text += 1
                        else:
                            u_missing_vlm += 1
                        if page_key not in global_seen_pages:
                            global_seen_pages.add(page_key)
                            if mode == "text":
                                global_missing_text += 1
                            else:
                                global_missing_vlm += 1

                unit_breakdown.append(
                    {
                        "unit_id": str(rec["unit_id"]),
                        "textbook_id": tb_id,
                        "title": str(rec["unit_title"]),
                        "start_page": u_start,
                        "end_page": u_end,
                        "total_pages": u_end - u_start + 1,
                        "cached_pages": u_cached,
                        "missing_text_pages": u_missing_text,
                        "missing_vlm_pages": u_missing_vlm,
                    }
                )

            return {
                "total_pages": len(global_seen_pages),
                "cached_pages": global_cached,
                "missing_text_pages": global_missing_text,
                "missing_vlm_pages": global_missing_vlm,
                "unit_breakdown": unit_breakdown,
            }
        finally:
            for doc in open_docs.values():
                doc.close()

    async def parse_unit(
        self,
        unit_id: str,
        *,
        force_reparse: bool = False,
        task_ctx: TaskContext | None = None,
    ) -> dict[str, Any]:
        """按需解析单个单元页码区间：命中缓存跳过，未命中页逐页提取并提交入库、推进检查点。"""
        unit_info = self._fetch_unit_with_textbook(unit_id)
        textbook_id = str(unit_info["textbook_id"])
        unit_title = str(unit_info["unit_title"])
        start_page = int(unit_info["start_page"])
        end_page = int(unit_info["end_page"])
        page_count = int(unit_info["page_count"])
        pdf_path = resolve_textbook_pdf_path(unit_info)

        if start_page < 1 or end_page > page_count or start_page > end_page:
            raise ValueError(
                f"单元 '{unit_title}' 页码区间无效 ({start_page}..{end_page})，教材总页数 {page_count}"
            )

        settings = self._config_loader.load()
        render_dpi = require_render_dpi(settings)
        # 提前校验分流配置，避免进入循环后才发现配置缺失
        require_min_text_chars(settings)
        require_max_image_coverage(settings)

        page_numbers = list(range(start_page, end_page + 1))
        total_pages = len(page_numbers)

        if task_ctx is not None:
            task_ctx.raise_if_cancelled()
            task_ctx.update_progress(
                0,
                total_pages,
                f"准备解析单元「{unit_title}」（共 {total_pages} 页）",
                stage_name="parse_unit",
                checkpoint={
                    "unit_id": unit_id,
                    "textbook_id": textbook_id,
                    "total_pages": total_pages,
                },
            )

        cache_hits = 0
        text_pages_parsed = 0
        image_pages_parsed = 0
        total_usage = TokenUsage()

        base_context = {
            "textbook_id": textbook_id,
            "textbook_title": str(unit_info["textbook_title"]),
            "stage": str(unit_info["stage"]),
            "grade": str(unit_info["grade"]),
            "subject": str(unit_info["subject"]),
            "unit_id": unit_id,
            "unit_title": unit_title,
        }

        for step_idx, page_no in enumerate(page_numbers, start=1):
            if task_ctx is not None:
                task_ctx.raise_if_cancelled()

            cached = None if force_reparse else self._get_cached_page(textbook_id, page_no)
            if cached is not None:
                cache_hits += 1
                if task_ctx is not None:
                    task_ctx.update_progress(
                        step_idx,
                        total_pages,
                        f"第 {page_no} 页命中解析缓存（{step_idx}/{total_pages}）",
                        stage_name="parse_unit",
                        checkpoint={
                            "unit_id": unit_id,
                            "textbook_id": textbook_id,
                            "last_completed_page": page_no,
                        },
                    )
                continue

            mode = self.inspect_page_mode(pdf_path, page_no)
            page_context = {**base_context, "page_no": page_no, "mode": mode}
            saved_record, page_usage = await self._parse_uncached_page(
                pdf_path=pdf_path,
                textbook_id=textbook_id,
                page_no=page_no,
                mode=mode,
                render_dpi=render_dpi,
                context=page_context,
            )

            if mode == "text":
                text_pages_parsed += 1
            else:
                image_pages_parsed += 1

            token_delta: dict[str, int] | None = None
            if page_usage is not None:
                total_usage.add(page_usage)
                if (
                    page_usage.prompt_tokens > 0
                    or page_usage.completion_tokens > 0
                    or page_usage.total_tokens > 0
                ):
                    token_delta = {
                        "prompt_tokens": page_usage.prompt_tokens,
                        "completion_tokens": page_usage.completion_tokens,
                        "total_tokens": page_usage.total_tokens,
                    }

            if task_ctx is not None:
                task_ctx.update_progress(
                    step_idx,
                    total_pages,
                    f"已完成第 {page_no} 页解析（{saved_record['parser_type']}，{step_idx}/{total_pages}）",
                    stage_name="parse_unit",
                    checkpoint={
                        "unit_id": unit_id,
                        "textbook_id": textbook_id,
                        "last_completed_page": page_no,
                    },
                    token_delta=token_delta,
                )

        self._sync_completed_unit_statuses(textbook_id, unit_id)

        return {
            "unit_id": unit_id,
            "textbook_id": textbook_id,
            "unit_title": unit_title,
            "start_page": start_page,
            "end_page": end_page,
            "total_pages": total_pages,
            "cache_hits": cache_hits,
            "text_pages_parsed": text_pages_parsed,
            "image_pages_parsed": image_pages_parsed,
            "token_usage": total_usage.model_dump(),
            "pages": self.get_unit_parsed_pages(unit_id),
        }

    async def reparse_single_page(
        self,
        textbook_id: str,
        page_no: int,
        mode: Literal["auto", "text", "vlm"] = "vlm",
    ) -> dict[str, Any]:
        """对教材指定单页按指定模式强制重解并覆盖持久化缓存，不影响同册其余页面。"""
        if mode not in ("auto", "text", "vlm"):
            raise ValueError(f"不支持的单页重解模式: {mode}，仅允许 'auto'、'text' 或 'vlm'")

        textbook = fetch_textbook_record(self._db, textbook_id)
        page_count = int(textbook["page_count"])
        if page_no < 1 or page_no > page_count:
            raise ValueError(f"页码 {page_no} 超出教材有效范围（1..{page_count}）")

        pdf_path = resolve_textbook_pdf_path(textbook)
        settings = self._config_loader.load()
        render_dpi = require_render_dpi(settings)

        effective_mode: Literal["text", "vlm"]
        if mode == "auto":
            effective_mode = self.inspect_page_mode(pdf_path, page_no)
        else:
            effective_mode = mode

        context = {
            "textbook_id": textbook_id,
            "textbook_title": textbook["title"],
            "stage": textbook["stage"],
            "grade": textbook["grade"],
            "subject": textbook["subject"],
            "page_no": page_no,
            "mode": effective_mode,
        }
        record, _ = await self._parse_uncached_page(
            pdf_path=pdf_path,
            textbook_id=textbook_id,
            page_no=page_no,
            mode=effective_mode,
            render_dpi=render_dpi,
            context=context,
        )
        return record

    def update_parsed_page(
        self,
        textbook_id: str,
        page_no: int,
        markdown_content: str,
    ) -> dict[str, Any]:
        """保存人工对照校对后的单页 Markdown 修订内容，并置 quality_flag='ok'。"""
        if not isinstance(markdown_content, str):
            raise ValueError("markdown_content 必须为字符串类型")

        textbook = fetch_textbook_record(self._db, textbook_id)
        page_count = int(textbook["page_count"])
        if page_no < 1 or page_no > page_count:
            raise ValueError(f"页码 {page_no} 超出教材有效范围（1..{page_count}）")

        existing = self._get_cached_page(textbook_id, page_no)
        if existing is not None:
            with self._db.connect() as conn:
                conn.execute(
                    """
                    UPDATE parsed_pages
                    SET markdown_content = ?,
                        quality_flag = 'ok',
                        updated_at = datetime('now')
                    WHERE textbook_id = ? AND page_no = ?
                    """,
                    (markdown_content, textbook_id, int(page_no)),
                )
                updated = conn.execute(
                    "SELECT * FROM parsed_pages WHERE textbook_id = ? AND page_no = ?",
                    (textbook_id, int(page_no)),
                ).fetchone()
            assert updated is not None
            return row_to_parsed_page_dict(updated)

        return self._upsert_parsed_page(
            textbook_id=textbook_id,
            page_no=page_no,
            parser_type="text",
            markdown_content=markdown_content,
            has_figures=False,
            quality_flag="ok",
        )

    def get_unit_parsed_pages(self, unit_id: str) -> list[dict[str, Any]]:
        """按页码升序读取指定单元起止页区间内的全部已解析页面记录。"""
        unit_info = self._fetch_unit_with_textbook(unit_id)
        textbook_id = str(unit_info["textbook_id"])
        start_page = int(unit_info["start_page"])
        end_page = int(unit_info["end_page"])

        with self._db.connect() as conn:
            rows = conn.execute(
                """
                SELECT * FROM parsed_pages
                WHERE textbook_id = ? AND page_no BETWEEN ? AND ?
                ORDER BY page_no ASC
                """,
                (textbook_id, start_page, end_page),
            ).fetchall()
        return [row_to_parsed_page_dict(row) for row in rows]

    def get_textbook_parsed_pages(self, textbook_id: str) -> list[dict[str, Any]]:
        """按页码升序读取整本教材当前全部已缓存解析的页面记录。"""
        fetch_textbook_record(self._db, textbook_id)
        with self._db.connect() as conn:
            rows = conn.execute(
                """
                SELECT * FROM parsed_pages
                WHERE textbook_id = ?
                ORDER BY page_no ASC
                """,
                (textbook_id,),
            ).fetchall()
        return [row_to_parsed_page_dict(row) for row in rows]
