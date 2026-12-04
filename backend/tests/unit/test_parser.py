"""Task 6 单元测试：PDF 目录切分、页码偏移与越界校验、混合按需解析与逐页缓存。"""

from __future__ import annotations

import base64
import json
import os
from pathlib import Path
from typing import Any

import pymupdf
import pytest
import yaml
from pytest_httpx import HTTPXMock

from app.config.loader import ConfigLoader
from app.config.secrets_store import SecretsStore
from app.db.connection import DatabaseManager
from app.llm import LLMRouter, TokenUsage
from app.parser import (
    BasePageImageParser,
    HybridUnitParser,
    ParsedPageResult,
    TocExtractor,
    TocNode,
    VlmPageImageParser,
)
from app.sources import LocalPdfSource
from app.tasks import TaskContext, TaskManager


def _clear_env_vars(monkeypatch: pytest.MonkeyPatch) -> None:
    """清理测试环境中的 LEARNEASY_* 与系统代理变量，避免宿主机配置干扰单测。"""
    proxy_vars = {
        "HTTP_PROXY",
        "HTTPS_PROXY",
        "ALL_PROXY",
        "NO_PROXY",
        "http_proxy",
        "https_proxy",
        "all_proxy",
        "no_proxy",
    }
    for key in list(os.environ.keys()):
        if key.startswith("LEARNEASY_") or key in proxy_vars:
            monkeypatch.delenv(key, raising=False)


def _create_raster_png_bytes(width: int = 300, height: int = 420) -> bytes:
    """使用 PyMuPDF 生成纯内存光栅 PNG 图像，模拟扫描版 PDF 页面。"""
    pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, width, height), 0)
    pix.set_rect(pix.irect, (230, 235, 240))
    return pix.tobytes("png")


def _build_pdf_with_bookmarks(page_count: int = 12) -> bytes:
    """构造带两级书签（2 单元 × 2 课节）的测试 PDF。"""
    doc = pymupdf.open()
    try:
        for idx in range(1, page_count + 1):
            page = doc.new_page(width=595, height=842)
            page.insert_text(
                (72, 90),
                f"Page {idx}: LearnEasy mathematics textbook lesson content for unit testing. "
                * 3,
                fontsize=12,
            )
        toc = [
            [1, "第一单元 数与式", 1],
            [2, "第1课 实数", 1],
            [2, "第2课 整式与因式分解", 4],
            [1, "第二单元 方程与函数", 7],
            [2, "第3课 一元一次方程", 7],
            [2, "第4课 二次函数初步", 10],
        ]
        doc.set_toc(toc)
        return doc.tobytes()
    finally:
        doc.close()


def _build_mixed_pdf(page_modes: list[str]) -> bytes:
    """按指定每页类型列表（'text' / 'scan' / 'pua'）程序化构造混合 PDF。"""
    doc = pymupdf.open()
    raster_bytes = _create_raster_png_bytes(400, 560)
    try:
        for idx, kind in enumerate(page_modes, start=1):
            page = doc.new_page(width=595, height=842)
            if kind == "text":
                text = (
                    f"第 {idx} 页 教材核心概念讲解：在直角三角形中，两条直角边的平方和等于斜边的平方。"
                    f"勾股定理公式为 a^2 + b^2 = c^2。课后例题与详细推导如下，请认真思考并完成练习。"
                )
                page.insert_text((60, 80), text, fontname="china-s", fontsize=12)
                page.insert_text(
                    (60, 140),
                    f"Unit page {idx}: Detailed textbook derivation and classroom exercises with clear typography. "
                    * 2,
                    fontsize=11,
                )
            elif kind == "scan":
                # 全页铺满光栅图像，模拟扫描版 PDF 页面
                page.insert_image(page.rect, stream=raster_bytes, keep_proportion=False)
            elif kind == "pua":
                # 包含足够多普通文本，同时用独立字体 Times-Roman + ToUnicode CMap 构造真实私用区乱码 \uf001
                page.insert_text(
                    (60, 80),
                    f"Page {idx} mathematical formula section with sufficient characters to pass length check. "
                    * 2,
                    fontsize=11,
                )
                page.insert_text((60, 150), "QQQ", fontname="tiro", fontsize=12)
                tiro_fonts = [f for f in page.get_fonts() if "Times" in str(f[3])]
                if tiro_fonts:
                    font_xref = tiro_fonts[0][0]
                    cmap_stream = (
                        "/CIDInit /ProcSet findresource begin\n"
                        "12 dict begin\n"
                        "begincmap\n"
                        "/CMapType 2 def\n"
                        "1 begincodespacerange\n<00> <FF>\nendcodespacerange\n"
                        "1 beginbfchar\n<51> <F001>\nendbfchar\n"
                        "endcmap\n"
                        "CMapName currentdict /CMap defineresource pop\n"
                        "end\nend\n"
                    )
                    cmap_xref = doc.get_new_xref()
                    doc.update_object(cmap_xref, "<<>>")
                    doc.update_stream(cmap_xref, cmap_stream.encode("ascii"))
                    doc.xref_set_key(font_xref, "ToUnicode", f"{cmap_xref} 0 R")
            else:
                raise ValueError(f"未知测试页面类型: {kind}")
        return doc.tobytes()
    finally:
        doc.close()


def _build_test_env(
    tmp_path: Path,
    *,
    parser_cfg: dict[str, Any] | None = None,
    llm_cfg: dict[str, Any] | None = None,
) -> tuple[ConfigLoader, DatabaseManager, LLMRouter]:
    """构建测试专用的 ConfigLoader、已迁移 DatabaseManager 与 LLMRouter。"""
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    db_path = data_dir / "learneasy_parser_test.db"
    secrets_path = data_dir / "secrets.json"

    db = DatabaseManager(db_path)
    db.run_migrations()
    secrets = SecretsStore(secrets_path)

    effective_parser = (
        parser_cfg
        if parser_cfg is not None
        else {
            "toc_scan_pages": 6,
            "render_dpi": 144,
            "min_text_chars_per_page": 80,
            "max_image_coverage_ratio": 0.55,
        }
    )
    effective_llm = llm_cfg or {
        "default": {
            "base_url": "https://mock-llm.invalid/v1",
            "api_key": "test-vision-key",
            "model": "mock-vision-model",
            "timeout_seconds": 15.0,
            "max_retries": 0,
            "temperature": 0.1,
            "max_concurrency": 2,
        }
    }

    yaml_path = tmp_path / "settings.yaml"
    yaml_payload: dict[str, Any] = {
        "paths": {
            "data_dir": str(data_dir),
            "db_path": str(db_path),
            "secrets_path": str(secrets_path),
            "local_import_dir": str(data_dir / "local_imports"),
            "export_dir": str(data_dir / "exports"),
        },
        "llm": effective_llm,
    }
    if effective_parser:
        yaml_payload["parser"] = effective_parser

    yaml_path.write_text(
        yaml.safe_dump(yaml_payload, allow_unicode=True),
        encoding="utf-8",
    )
    loader = ConfigLoader(yaml_path, db, secrets)
    router = LLMRouter(loader)
    return loader, db, router


def _import_pdf(
    loader: ConfigLoader,
    db: DatabaseManager,
    filename: str,
    pdf_bytes: bytes,
    title: str = "测试教材",
) -> dict[str, Any]:
    """通过 LocalPdfSource 将测试 PDF 合法入库 textbooks 表。"""
    source = LocalPdfSource(loader, db)
    return source.import_uploaded_pdf(
        filename=filename,
        content=pdf_bytes,
        metadata={
            "title": title,
            "stage": "junior",
            "grade": "7",
            "term": "上册",
            "subject": "数学",
        },
    )


class _CountingFakeImageParser(BasePageImageParser):
    """用于精确计数与验证缓存命中的可控图像解析器测试桩。"""

    parser_type = "vlm"

    def __init__(self, *, tag: str = "VLM") -> None:
        self.call_count: int = 0
        self.called_pages: list[int] = []
        self.tag = tag

    async def parse_page_image(
        self,
        image_bytes: bytes,
        page_no: int,
        context: dict[str, Any],
    ) -> ParsedPageResult:
        assert image_bytes.startswith(b"\x89PNG")
        self.call_count += 1
        self.called_pages.append(page_no)
        return ParsedPageResult(
            markdown_content=f"## {self.tag} 第 {page_no} 页\n\n已知 $a^2 + b^2 = c^2$（调用第 {self.call_count} 次）。",
            has_figures=True,
            quality_flag="ok",
            usage=TokenUsage(prompt_tokens=100, completion_tokens=50, total_tokens=150),
        )


class _CustomOcrPluginParser(BasePageImageParser):
    """验证二期本地 OCR 插件协议可无缝替换 VlmPageImageParser。"""

    parser_type = "ocr"

    async def parse_page_image(
        self,
        image_bytes: bytes,
        page_no: int,
        context: dict[str, Any],
    ) -> ParsedPageResult:
        assert len(image_bytes) > 0
        return ParsedPageResult(
            markdown_content=f"OCR 解析第 {page_no} 页公式：$$E = mc^2$$",
            has_figures=False,
            quality_flag="ok",
            usage=TokenUsage(prompt_tokens=0, completion_tokens=0, total_tokens=0),
        )


def test_toc_bookmark_extraction_and_page_range_calculation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """测试 1：PyMuPDF 构造带两级书签（2 单元 × 2 课节）的 12 页 PDF，验证准确切出各单元与课节起止物理页码并落库。"""
    _clear_env_vars(monkeypatch)
    loader, db, router = _build_test_env(tmp_path)
    textbook = _import_pdf(loader, db, "book_toc.pdf", _build_pdf_with_bookmarks(12))
    extractor = TocExtractor(loader, db, router)

    nodes = extractor.extract_from_bookmarks(textbook["id"])
    assert len(nodes) == 6

    units = [n for n in nodes if n.level == "unit"]
    lessons = [n for n in nodes if n.level == "lesson"]
    assert len(units) == 2
    assert len(lessons) == 4

    assert (units[0].title, units[0].start_page, units[0].end_page) == ("第一单元 数与式", 1, 6)
    assert (units[1].title, units[1].start_page, units[1].end_page) == ("第二单元 方程与函数", 7, 12)

    assert (lessons[0].title, lessons[0].start_page, lessons[0].end_page, lessons[0].parent_id) == (
        "第1课 实数",
        1,
        3,
        units[0].id,
    )
    assert (lessons[1].title, lessons[1].start_page, lessons[1].end_page, lessons[1].parent_id) == (
        "第2课 整式与因式分解",
        4,
        6,
        units[0].id,
    )
    assert (lessons[2].title, lessons[2].start_page, lessons[2].end_page, lessons[2].parent_id) == (
        "第3课 一元一次方程",
        7,
        9,
        units[1].id,
    )
    assert (lessons[3].title, lessons[3].start_page, lessons[3].end_page, lessons[3].parent_id) == (
        "第4课 二次函数初步",
        10,
        12,
        units[1].id,
    )

    # 验证持久化落库与 textbooks.toc_status 更新
    persisted = extractor.list_units(textbook["id"])
    assert len(persisted) == 6
    assert [row["title"] for row in persisted] == [n.title for n in nodes]
    with db.connect() as conn:
        tb_row = conn.execute(
            "SELECT toc_status FROM textbooks WHERE id = ?",
            (textbook["id"],),
        ).fetchone()
        assert tb_row is not None
        assert tb_row["toc_status"] == "ready"

    # 验证无书签 PDF 返回空列表且保持 pending
    no_toc_tb = _import_pdf(loader, db, "no_toc.pdf", _build_mixed_pdf(["text", "text"]), title="无书签教材")
    assert extractor.extract_from_bookmarks(no_toc_tb["id"]) == []
    assert extractor.list_units(no_toc_tb["id"]) == []


async def test_toc_page_offset_and_bounds_validation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    httpx_mock: HTTPXMock,
) -> None:
    """测试 2（Review Focus #1）：VLM 印刷页码叠加 page_offset 换算物理页码，且 save_units 严格拒绝越界与无效 parent_id。"""
    _clear_env_vars(monkeypatch)
    loader, db, router = _build_test_env(tmp_path)
    pdf_bytes = _build_mixed_pdf(["scan"] * 12)
    textbook = _import_pdf(loader, db, "scan_book.pdf", pdf_bytes)
    textbook_id = textbook["id"]
    extractor = TocExtractor(loader, db, router)

    # ① Mock VLM 返回印刷页码 1..5，配合 page_offset=4 换算物理页码 5..9
    httpx_mock.add_response(
        url="https://mock-llm.invalid/v1/chat/completions",
        method="POST",
        status_code=200,
        json={
            "model": "mock-vision-model",
            "choices": [
                {
                    "message": {
                        "content": json.dumps(
                            {
                                "units": [
                                    {
                                        "title": "第一单元 机械运动",
                                        "start_page": 1,
                                        "end_page": 5,
                                        "lessons": [
                                            {"title": "第1节 长度和时间的测量", "start_page": 1, "end_page": 2},
                                            {"title": "第2节 运动的描述", "start_page": 3, "end_page": 5},
                                        ],
                                    }
                                ]
                            },
                            ensure_ascii=False,
                        )
                    }
                }
            ],
            "usage": {"prompt_tokens": 120, "completion_tokens": 60, "total_tokens": 180},
        },
    )

    extracted = await extractor.extract_from_toc_pages(
        textbook_id,
        page_nos=[2],
        page_offset=4,
    )
    assert len(extracted) == 3
    unit_node = next(n for n in extracted if n.level == "unit")
    lesson_nodes = [n for n in extracted if n.level == "lesson"]
    assert (unit_node.start_page, unit_node.end_page) == (5, 9)
    assert (lesson_nodes[0].start_page, lesson_nodes[0].end_page) == (5, 6)
    assert (lesson_nodes[1].start_page, lesson_nodes[1].end_page) == (7, 9)
    assert all(l.parent_id == unit_node.id for l in lesson_nodes)

    baseline_units = extractor.list_units(textbook_id)
    assert len(baseline_units) == 3

    # ② 叠加偏移导致物理页码越界（end_page = 5 + 10 = 15 > 12），必须抛出 ValueError 且不破坏原有落库数据
    httpx_mock.add_response(
        url="https://mock-llm.invalid/v1/chat/completions",
        method="POST",
        status_code=200,
        json={
            "model": "mock-vision-model",
            "choices": [
                {
                    "message": {
                        "content": json.dumps(
                            {
                                "units": [
                                    {"title": "越界单元", "start_page": 1, "end_page": 5}
                                ]
                            },
                            ensure_ascii=False,
                        )
                    }
                }
            ],
        },
    )
    with pytest.raises(ValueError, match="超出教材总页数|页码"):
        await extractor.extract_from_toc_pages(textbook_id, page_nos=[2], page_offset=10)
    assert extractor.list_units(textbook_id) == baseline_units

    # ③ save_units() 对各种越界与非法 parent_id 均抛出 ValueError，且原有数据完好无损
    invalid_cases = [
        [TocNode(level="unit", title="起止倒挂", start_page=6, end_page=4)],
        [TocNode(level="unit", title="起始页小于1", start_page=0, end_page=3)],
        [TocNode(level="unit", title="结束页越界", start_page=10, end_page=13)],
        [TocNode(level="lesson", title="引用不存在的父节点", parent_id="non-existent-id", start_page=1, end_page=3)],
        [TocNode(id="u1", level="unit", title="单元禁止挂父节点", parent_id="u1", start_page=1, end_page=3)],
        [
            TocNode(id="l1", level="lesson", title="课节1", start_page=1, end_page=2),
            TocNode(id="l2", level="lesson", title="课节不能挂课节下", parent_id="l1", start_page=2, end_page=3),
        ],
    ]
    for bad_nodes in invalid_cases:
        with pytest.raises(ValueError):
            extractor.save_units(textbook_id, bad_nodes)
        assert extractor.list_units(textbook_id) == baseline_units


async def test_hybrid_parser_splits_text_vs_vlm_and_uses_cache(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """测试 3：4 页混合 PDF 仅对扫描页调 VLM，全页逐页缓存，二次解析 100% 命中，单页重解与人工校对有效。"""
    _clear_env_vars(monkeypatch)
    loader, db, router = _build_test_env(tmp_path)
    pdf_bytes = _build_mixed_pdf(["text", "text", "scan", "scan"])
    textbook = _import_pdf(loader, db, "hybrid_4p.pdf", pdf_bytes)
    textbook_id = textbook["id"]

    extractor = TocExtractor(loader, db, router)
    saved_units = extractor.save_units(
        textbook_id,
        [TocNode(level="unit", title="第一单元 混合解析验证", start_page=1, end_page=4)],
    )
    unit_id = saved_units[0]["id"]

    fake_vlm = _CountingFakeImageParser(tag="VLM")
    parser = HybridUnitParser(loader, db, fake_vlm)

    # 验证分流检测
    pdf_path = Path(textbook["file_path"])
    assert parser.inspect_page_mode(pdf_path, 1) == "text"
    assert parser.inspect_page_mode(pdf_path, 2) == "text"
    assert parser.inspect_page_mode(pdf_path, 3) == "vlm"
    assert parser.inspect_page_mode(pdf_path, 4) == "vlm"

    # 首次解析：仅第 3、4 页调用 image_parser，共 2 次，4 页全部写入 parsed_pages
    first_res = await parser.parse_unit(unit_id)
    assert fake_vlm.call_count == 2
    assert fake_vlm.called_pages == [3, 4]
    assert first_res["text_pages_parsed"] == 2
    assert first_res["image_pages_parsed"] == 2
    assert first_res["cache_hits"] == 0

    pages_after_first = parser.get_unit_parsed_pages(unit_id)
    assert [p["page_no"] for p in pages_after_first] == [1, 2, 3, 4]
    assert [p["parser_type"] for p in pages_after_first] == ["text", "text", "vlm", "vlm"]
    assert extractor.list_units(textbook_id)[0]["parse_status"] == "parsed"

    # 第二次解析：100% 命中缓存，调用次数仍为 2
    second_res = await parser.parse_unit(unit_id)
    assert fake_vlm.call_count == 2
    assert second_res["cache_hits"] == 4
    assert second_res["text_pages_parsed"] == 0
    assert second_res["image_pages_parsed"] == 0

    # reparse_single_page(page_no=3) 仅重解第 3 页
    page3_before = pages_after_first[2]["markdown_content"]
    page4_before = pages_after_first[3]["markdown_content"]
    reparsed = await parser.reparse_single_page(textbook_id, 3, mode="vlm")
    assert fake_vlm.call_count == 3
    assert reparsed["page_no"] == 3
    assert reparsed["markdown_content"] != page3_before
    pages_after_reparse = parser.get_unit_parsed_pages(unit_id)
    assert pages_after_reparse[3]["markdown_content"] == page4_before

    # update_parsed_page() 人工校对修订生效且标 quality_flag="ok"
    edited = parser.update_parsed_page(
        textbook_id,
        3,
        "# 人工校对修订第 3 页\n\n修正公式：$\\sin^2\\alpha + \\cos^2\\alpha = 1$",
    )
    assert edited["quality_flag"] == "ok"
    assert edited["parser_type"] == "vlm"
    assert "修正公式" in edited["markdown_content"]
    assert parser.get_unit_parsed_pages(unit_id)[2]["markdown_content"] == edited["markdown_content"]

    # render_page_png() 返回合法 PNG 图像字节
    png_bytes = parser.render_page_png(textbook_id, 3)
    assert png_bytes.startswith(b"\x89PNG")


async def test_estimate_units_parse_work_counts_missing_scan_pages(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """测试 4：解析前准确统计缺失文本页与扫描 VLM 页，解析后归零，且同页跨单元重叠不重复计费。"""
    _clear_env_vars(monkeypatch)
    loader, db, router = _build_test_env(tmp_path)
    # 6 页混合：p1/p2/p5 为文本，p3/p4/p6 为扫描
    pdf_bytes = _build_mixed_pdf(["text", "text", "scan", "scan", "text", "scan"])
    textbook = _import_pdf(loader, db, "overlap_6p.pdf", pdf_bytes)
    textbook_id = textbook["id"]

    extractor = TocExtractor(loader, db, router)
    units = extractor.save_units(
        textbook_id,
        [
            TocNode(level="unit", title="单元甲", start_page=1, end_page=4),
            TocNode(level="unit", title="单元乙", start_page=3, end_page=6),
        ],
    )
    unit_a_id = units[0]["id"]
    unit_b_id = units[1]["id"]

    fake_vlm = _CountingFakeImageParser()
    parser = HybridUnitParser(loader, db, fake_vlm)

    # 解析前盘点：单元甲(1-4) 与 单元乙(3-6) 重叠第 3-4 页，去重后总页数为 6（3 文本 + 3 VLM）
    before = parser.estimate_units_parse_work([unit_a_id, unit_b_id])
    assert before["total_pages"] == 6
    assert before["cached_pages"] == 0
    assert before["missing_text_pages"] == 3
    assert before["missing_vlm_pages"] == 3
    assert len(before["unit_breakdown"]) == 2
    assert before["unit_breakdown"][0]["missing_vlm_pages"] == 2
    assert before["unit_breakdown"][1]["missing_vlm_pages"] == 3

    # 解析单元甲（1-4）后再次盘点：p1-p4 已入缓存，仅剩 p5(text) 与 p6(vlm)
    await parser.parse_unit(unit_a_id)
    mid = parser.estimate_units_parse_work([unit_a_id, unit_b_id])
    assert mid["total_pages"] == 6
    assert mid["cached_pages"] == 4
    assert mid["missing_text_pages"] == 1
    assert mid["missing_vlm_pages"] == 1

    # 解析单元乙（3-6）后再次盘点：缺失全部归零，且共享页 p3-p4 未重复调用 VLM（总共仅调 3 次：p3, p4, p6）
    await parser.parse_unit(unit_b_id)
    assert fake_vlm.call_count == 3
    assert fake_vlm.called_pages == [3, 4, 6]
    after = parser.estimate_units_parse_work([unit_a_id, unit_b_id])
    assert after["total_pages"] == 6
    assert after["cached_pages"] == 6
    assert after["missing_text_pages"] == 0
    assert after["missing_vlm_pages"] == 0


def test_render_toc_candidates_and_no_hardcoded_thresholds(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """验证目录候选缩略图仅渲染前 toc_scan_pages 页，且缺失 parser 配置项时严禁硬编码兜底。"""
    _clear_env_vars(monkeypatch)
    loader, db, router = _build_test_env(
        tmp_path,
        parser_cfg={
            "toc_scan_pages": 3,
            "render_dpi": 96,
            "min_text_chars_per_page": 80,
            "max_image_coverage_ratio": 0.55,
        },
    )
    textbook = _import_pdf(loader, db, "candidates.pdf", _build_mixed_pdf(["text"] * 8))
    extractor = TocExtractor(loader, db, router)

    candidates = extractor.render_toc_candidates(textbook["id"])
    assert [item["page_no"] for item in candidates] == [1, 2, 3]
    for item in candidates:
        assert item["width"] > 0
        assert item["height"] > 0
        raw_png = base64.b64decode(item["image_base64"])
        assert raw_png.startswith(b"\x89PNG")

    # 构造完全缺失 parser 配置的 Loader，验证绝无硬编码兜底
    empty_dir = tmp_path / "empty_cfg"
    empty_loader, empty_db, empty_router = _build_test_env(empty_dir, parser_cfg={})
    tb2 = _import_pdf(empty_loader, empty_db, "no_cfg.pdf", _build_mixed_pdf(["text"] * 4))
    empty_extractor = TocExtractor(empty_loader, empty_db, empty_router)
    empty_parser = HybridUnitParser(empty_loader, empty_db, _CountingFakeImageParser())

    with pytest.raises(ValueError, match="toc_scan_pages"):
        empty_extractor.render_toc_candidates(tb2["id"])
    with pytest.raises(ValueError, match="render_dpi"):
        empty_parser.render_page_png(tb2["id"], 1)
    with pytest.raises(ValueError, match="min_text_chars_per_page"):
        empty_parser.inspect_page_mode(Path(tb2["file_path"]), 1)

    # 通过环境变量动态注入后立即生效
    monkeypatch.setenv("LEARNEASY_PARSER__TOC_SCAN_PAGES", "2")
    monkeypatch.setenv("LEARNEASY_PARSER__RENDER_DPI", "72")
    env_candidates = empty_extractor.render_toc_candidates(tb2["id"])
    assert [item["page_no"] for item in env_candidates] == [1, 2]


async def test_pua_garbled_detection_ocr_plugin_and_task_context_progress(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """验证私用区乱码自动回落 VLM/OCR、自定义 OCR 插件替换以及 TaskManager 逐页检查点与 Token 累加。"""
    _clear_env_vars(monkeypatch)
    loader, db, router = _build_test_env(tmp_path)
    pdf_bytes = _build_mixed_pdf(["text", "pua", "scan"])
    textbook = _import_pdf(loader, db, "pua_ocr.pdf", pdf_bytes)
    textbook_id = textbook["id"]

    extractor = TocExtractor(loader, db, router)
    units = extractor.save_units(
        textbook_id,
        [TocNode(level="unit", title="第一单元 乱码与插件测试", start_page=1, end_page=3)],
    )
    unit_id = units[0]["id"]

    ocr_parser = _CustomOcrPluginParser()
    parser = HybridUnitParser(loader, db, ocr_parser)

    pdf_path = Path(textbook["file_path"])
    assert parser.inspect_page_mode(pdf_path, 1) == "text"
    # 第 2 页含私用区字符 \uf001，尽管普通文本字符超过 80，仍须回落图像解析
    assert parser.inspect_page_mode(pdf_path, 2) == "vlm"
    assert parser.inspect_page_mode(pdf_path, 3) == "vlm"

    task_manager = TaskManager(db)

    async def _parse_handler(ctx: TaskContext, payload: dict[str, Any]) -> dict[str, Any]:
        return await parser.parse_unit(payload["unit_id"], task_ctx=ctx)

    task_manager.register_handler("parse_unit", _parse_handler)
    task_id = task_manager.submit_task(
        "parse_unit",
        unit_id,
        {"unit_id": unit_id},
        stage_name="parse_unit",
    )
    record = await task_manager.wait_for_task(task_id, timeout=10.0)
    assert record.status == "completed"
    assert record.completed_steps == 3
    assert record.total_steps == 3
    assert record.checkpoint["last_completed_page"] == 3

    pages = parser.get_unit_parsed_pages(unit_id)
    assert [p["parser_type"] for p in pages] == ["text", "ocr", "ocr"]
    assert "E = mc^2" in pages[1]["markdown_content"]


async def test_vlm_page_image_parser_calls_llm_router_and_parses_latex(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    httpx_mock: HTTPXMock,
) -> None:
    """验证 VlmPageImageParser 通过 LLMRouter.vision_extract 调用多模态端点并兼容 JSON 与纯 Markdown 响应。"""
    _clear_env_vars(monkeypatch)
    loader, db, router = _build_test_env(tmp_path)
    vlm_parser = VlmPageImageParser(router)
    png_bytes = _create_raster_png_bytes(200, 280)

    # 1. JSON 响应格式
    httpx_mock.add_response(
        url="https://mock-llm.invalid/v1/chat/completions",
        method="POST",
        status_code=200,
        json={
            "model": "mock-vision-model",
            "choices": [
                {
                    "message": {
                        "content": json.dumps(
                            {
                                "markdown_content": "## 二次函数\n\n顶点公式：$y = a(x-h)^2 + k$",
                                "has_figures": True,
                                "quality_flag": "ok",
                            },
                            ensure_ascii=False,
                        )
                    }
                }
            ],
            "usage": {"prompt_tokens": 200, "completion_tokens": 80, "total_tokens": 280},
        },
    )
    res1 = await vlm_parser.parse_page_image(
        png_bytes,
        1,
        {"textbook_title": "九年级数学", "subject": "数学"},
    )
    assert res1.has_figures is True
    assert res1.quality_flag == "ok"
    assert "$y = a(x-h)^2 + k$" in res1.markdown_content
    assert res1.usage is not None and res1.usage.total_tokens == 280

    # 2. 纯 Markdown 响应兼容
    httpx_mock.add_response(
        url="https://mock-llm.invalid/v1/chat/completions",
        method="POST",
        status_code=200,
        json={
            "model": "mock-vision-model",
            "choices": [
                {
                    "message": {
                        "content": "### 牛顿第一定律\n\n一切物体总保持匀速直线运动状态或静止状态。\n\n$$F_{\\text{合}} = 0$$"
                    }
                }
            ],
            "usage": {"prompt_tokens": 150, "completion_tokens": 40, "total_tokens": 190},
        },
    )
    res2 = await vlm_parser.parse_page_image(png_bytes, 2, {"subject": "物理"})
    assert res2.quality_flag == "ok"
    assert res2.has_figures is False
    assert "牛顿第一定律" in res2.markdown_content
    assert res2.usage is not None and res2.usage.total_tokens == 190


class _FailOnceOnPageParser(BasePageImageParser):
    """在首次解析指定页码时抛出异常，用于验证逐页提交缓存与 TaskManager 断点续跑。"""

    parser_type = "vlm"

    def __init__(self, fail_page: int) -> None:
        self._fail_page = fail_page
        self._failed_once = False
        self.called_pages: list[int] = []

    async def parse_page_image(
        self,
        image_bytes: bytes,
        page_no: int,
        context: dict[str, Any],
    ) -> ParsedPageResult:
        self.called_pages.append(page_no)
        if page_no == self._fail_page and not self._failed_once:
            self._failed_once = True
            raise RuntimeError(f"模拟第 {page_no} 页视觉模型临时超时")
        return ParsedPageResult(
            markdown_content=f"断点恢复后第 {page_no} 页正文",
            has_figures=False,
            quality_flag="ok",
            usage=TokenUsage(prompt_tokens=60, completion_tokens=30, total_tokens=90),
        )


async def test_per_page_persistence_on_failure_and_resume_with_repo_settings(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """验证中途第 4 页失败时不丢失第 1–3 页缓存，续跑时前 3 页零重复调用且兼容仓库真实 settings.yaml。"""
    _clear_env_vars(monkeypatch)
    repo_settings = Path(__file__).resolve().parents[3] / "configs" / "settings.yaml"
    data_dir = tmp_path / "repo_cfg_data"
    data_dir.mkdir(parents=True, exist_ok=True)
    db = DatabaseManager(data_dir / "resume_test.db")
    db.run_migrations()
    secrets = SecretsStore(data_dir / "secrets.json")

    monkeypatch.setenv("LEARNEASY_PATHS__DATA_DIR", str(data_dir))
    loader = ConfigLoader(repo_settings, db, secrets)
    router = LLMRouter(loader)

    pdf_bytes = _build_mixed_pdf(["text", "text", "scan", "scan"])
    textbook = _import_pdf(loader, db, "resume_4p.pdf", pdf_bytes)
    extractor = TocExtractor(loader, db, router)
    units = extractor.save_units(
        textbook["id"],
        [TocNode(level="unit", title="第一单元 断点续跑验证", start_page=1, end_page=4)],
    )
    unit_id = units[0]["id"]

    fail_once_parser = _FailOnceOnPageParser(fail_page=4)
    parser = HybridUnitParser(loader, db, fail_once_parser)
    task_manager = TaskManager(db)

    async def _handler(ctx: TaskContext, payload: dict[str, Any]) -> dict[str, Any]:
        return await parser.parse_unit(payload["unit_id"], task_ctx=ctx)

    task_manager.register_handler("parse_unit", _handler)
    task_id = task_manager.submit_task("parse_unit", unit_id, {"unit_id": unit_id})
    failed_record = await task_manager.wait_for_task(task_id, timeout=10.0)
    assert failed_record.status == "failed"
    assert failed_record.checkpoint["last_completed_page"] == 3
    assert fail_once_parser.called_pages == [3, 4]

    # 关键断言：第 1、2、3 页已在失败前逐页提交落库，第 4 页尚未入库
    partial_pages = parser.get_unit_parsed_pages(unit_id)
    assert [p["page_no"] for p in partial_pages] == [1, 2, 3]
    assert extractor.list_units(textbook["id"])[0]["parse_status"] == "pending"

    # 从检查点恢复执行：第 1–3 页直接命中缓存，仅对第 4 页调用图像解析
    task_manager.resume_task(task_id)
    resumed_record = await task_manager.wait_for_task(task_id, timeout=10.0)
    assert resumed_record.status == "completed"
    assert resumed_record.checkpoint["last_completed_page"] == 4
    assert fail_once_parser.called_pages == [3, 4, 4]
    assert resumed_record.token_usage["total_tokens"] == 180
    assert len(parser.get_unit_parsed_pages(unit_id)) == 4
    assert extractor.list_units(textbook["id"])[0]["parse_status"] == "parsed"


def test_save_units_rejects_lesson_outside_parent_range(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Fix Round 1：校验子课节起止页码必须包含在所属父单元区间内，且不破坏原有数据并支持同级单元共享边界页。"""
    _clear_env_vars(monkeypatch)
    loader, db, router = _build_test_env(tmp_path)
    textbook = _import_pdf(loader, db, "parent_child_bounds.pdf", _build_mixed_pdf(["text"] * 10))
    textbook_id = textbook["id"]
    extractor = TocExtractor(loader, db, router)

    baseline = extractor.save_units(
        textbook_id,
        [
            TocNode(id="u1", level="unit", title="第一单元", start_page=3, end_page=8),
            TocNode(id="l1", parent_id="u1", level="lesson", title="第1课", start_page=3, end_page=5),
        ],
    )
    assert len(baseline) == 2

    # 子课节起始页早于父单元起始页（2 < 3）
    with pytest.raises(ValueError, match="越出所属父单元"):
        extractor.save_units(
            textbook_id,
            [
                TocNode(id="u1", level="unit", title="第一单元", start_page=3, end_page=8),
                TocNode(id="l1", parent_id="u1", level="lesson", title="提前越界课节", start_page=2, end_page=5),
            ],
        )
    assert extractor.list_units(textbook_id) == baseline

    # 子课节结束页超出父单元结束页（9 > 8）
    with pytest.raises(ValueError, match="越出所属父单元"):
        extractor.save_units(
            textbook_id,
            [
                TocNode(id="u1", level="unit", title="第一单元", start_page=3, end_page=8),
                TocNode(id="l1", parent_id="u1", level="lesson", title="延后越界课节", start_page=6, end_page=9),
            ],
        )
    assert extractor.list_units(textbook_id) == baseline

    # 验证同级不同单元仍允许共享边界页（1..5 与 5..10）
    shared_boundary = extractor.save_units(
        textbook_id,
        [
            TocNode(id="u1", level="unit", title="单元甲", start_page=1, end_page=5),
            TocNode(id="l1", parent_id="u1", level="lesson", title="甲下课节", start_page=1, end_page=5),
            TocNode(id="u2", level="unit", title="单元乙", start_page=5, end_page=10),
            TocNode(id="l2", parent_id="u2", level="lesson", title="乙下课节", start_page=5, end_page=10),
        ],
    )
    assert len(shared_boundary) == 4


async def test_toc_pages_out_of_order_and_mixed_continuation_json(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    httpx_mock: HTTPXMock,
) -> None:
    """Fix Round 1：验证乱序多目录页 [3, 2] 按升序扫描，且续页混合顶层 lessons + units 时两者均保留并正确挂接。"""
    _clear_env_vars(monkeypatch)
    loader, db, router = _build_test_env(tmp_path)
    textbook = _import_pdf(loader, db, "mixed_toc_15p.pdf", _build_mixed_pdf(["scan"] * 15))
    textbook_id = textbook["id"]
    extractor = TocExtractor(loader, db, router)

    # 第 1 次 VLM 调用必须是物理第 2 页（即便调用传入了乱序 [3, 2]）
    httpx_mock.add_response(
        url="https://mock-llm.invalid/v1/chat/completions",
        method="POST",
        status_code=200,
        json={
            "model": "mock-vision-model",
            "choices": [
                {
                    "message": {
                        "content": json.dumps(
                            {
                                "units": [
                                    {
                                        "title": "第一单元 几何基础",
                                        "start_page": 1,
                                        "lessons": [
                                            {"title": "第1课 直线与射线", "start_page": 1, "end_page": 2},
                                        ],
                                    }
                                ]
                            },
                            ensure_ascii=False,
                        )
                    }
                }
            ],
        },
    )

    # 第 2 次 VLM 调用必须是物理第 3 页：同时返回顶层续接 lessons（属于第一单元）和新开 units（第二单元）
    httpx_mock.add_response(
        url="https://mock-llm.invalid/v1/chat/completions",
        method="POST",
        status_code=200,
        json={
            "model": "mock-vision-model",
            "choices": [
                {
                    "message": {
                        "content": json.dumps(
                            {
                                "lessons": [
                                    {"title": "第2课 角与角平分线", "start_page": 3, "end_page": 5},
                                ],
                                "units": [
                                    {
                                        "title": "第二单元 相交线与平行线",
                                        "start_page": 6,
                                        "end_page": 10,
                                        "lessons": [
                                            {"title": "第3课 平行线判定", "start_page": 6},
                                        ],
                                    }
                                ],
                            },
                            ensure_ascii=False,
                        )
                    }
                }
            ],
        },
    )

    extracted = await extractor.extract_from_toc_pages(
        textbook_id,
        page_nos=[3, 2, 3],
        page_offset=4,
    )

    # 验证请求严格按第 2 页 -> 第 3 页顺序发送，且第 3 页提示了续接单元「第一单元 几何基础」
    requests = httpx_mock.get_requests()
    assert len(requests) == 2
    first_prompt = json.loads(requests[0].content)["messages"][0]["content"][0]["text"]
    second_prompt = json.loads(requests[1].content)["messages"][0]["content"][0]["text"]
    assert "PDF 第 2 页" in first_prompt
    assert "PDF 第 3 页" in second_prompt
    assert "第一单元 几何基础" in second_prompt

    # 验证两单元 + 三课节全部保留，且「第2课」正确挂载于「第一单元」下
    assert len(extracted) == 5
    unit1 = next(n for n in extracted if n.title == "第一单元 几何基础")
    unit2 = next(n for n in extracted if n.title == "第二单元 相交线与平行线")
    lesson1 = next(n for n in extracted if n.title == "第1课 直线与射线")
    lesson2 = next(n for n in extracted if n.title == "第2课 角与角平分线")
    lesson3 = next(n for n in extracted if n.title == "第3课 平行线判定")

    assert (unit1.start_page, unit1.end_page) == (5, 9)
    assert (lesson1.parent_id, lesson1.start_page, lesson1.end_page) == (unit1.id, 5, 6)
    assert (lesson2.parent_id, lesson2.start_page, lesson2.end_page) == (unit1.id, 7, 9)
    assert (unit2.start_page, unit2.end_page) == (10, 14)
    assert (lesson3.parent_id, lesson3.start_page, lesson3.end_page) == (unit2.id, 10, 14)
