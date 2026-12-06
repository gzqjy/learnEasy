"""测试全自动目录质检、本地上传自动识别同书更新、智慧平台远程 MD5 巡检更新及自动差异同步开关协同。"""

from __future__ import annotations

import asyncio
import hashlib
from pathlib import Path
from typing import Any

import pymupdf as fitz

from app.api.container import AppContainer
from app.core.config import ConfigLoader
from app.services.textbook_service import evaluate_toc_needs_ai


def _make_pdf(pages: list[str], toc: list[list[Any]] | None = None) -> bytes:
    doc = fitz.open()
    for text in pages:
        page = doc.new_page()
        page.insert_text((48, 72), text, fontsize=11)
    if toc:
        doc.set_toc(toc)
    data = doc.tobytes()
    doc.close()
    return data


def _make_container(tmp_path: Path) -> AppContainer:
    cfg = tmp_path / "config.yaml"
    cfg.write_text(
        f"""
paths:
  data_dir: {tmp_path}/data
  db_path: {tmp_path}/data/test.db
  secrets_path: {tmp_path}/data/secrets.json
  books_dir: {tmp_path}/data/books
  uploads_dir: {tmp_path}/data/uploads
  exports_dir: {tmp_path}/data/exports
""",
        encoding="utf-8",
    )
    c = AppContainer(ConfigLoader(cfg))
    c.startup()
    return c


def test_auto_toc_quality_gate_detects_rough_and_sectionless_bookmarks() -> None:
    # 1. 印刷文件名粗糙书签（如外研版九上英语）-> 必须触发 AI 自动重识
    rough_chapters = [
        {"level": "unit", "title": "英语(新标准)九年级上册-学生用书-扉页"},
        {"level": "unit", "title": "英语(新标准)九年级上册-学生用书-前言"},
        {"level": "unit", "title": "英语(新标准)九年级上册-学生用书-内文U1(2-17)"},
        {"level": "unit", "title": "英语(新标准)九年级上册-学生用书-内文U2(18-33)"},
    ]
    needs, reason = evaluate_toc_needs_ai(
        {"toc_status": "ready", "toc_source": "bookmark", "page_count": 164},
        rough_chapters,
    )
    assert needs is True
    assert "印刷" in reason

    # 2. 大部头教材仅有大单元、缺少小节（如九上化学 199 页 8 单元 0 小节）-> 首次触发 AI 补全
    unit_only = [{"level": "unit", "title": f"第{i}单元 测试"} for i in range(1, 9)]
    needs_sec, _ = evaluate_toc_needs_ai(
        {"toc_status": "ready", "toc_source": "", "page_count": 199},
        unit_only,
    )
    assert needs_sec is True

    # 一旦经过 AI 识别确认（toc_source='ai'），即便真无小节也不会死循环重跑
    needs_after_ai, _ = evaluate_toc_needs_ai(
        {"toc_status": "ready", "toc_source": "ai", "page_count": 199},
        unit_only,
    )
    assert needs_after_ai is False

    # 3. 完整含章 + 节的原生书签 -> 零 Token 直接复用
    complete = [
        {"level": "unit", "title": "第十三章 三角形"},
        {"level": "section", "title": "13.1 三角形的概念"},
        {"level": "unit", "title": "第十四章 全等三角形"},
        {"level": "section", "title": "14.1 全等三角形"},
        {"level": "unit", "title": "第十五章 轴对称"},
        {"level": "section", "title": "15.1 轴对称"},
    ]
    needs_ok, _ = evaluate_toc_needs_ai(
        {"toc_status": "ready", "toc_source": "bookmark", "page_count": 180},
        complete,
    )
    assert needs_ok is False


def test_local_reupload_auto_updates_in_place_and_respects_auto_toggle(tmp_path: Path) -> None:
    c = _make_container(tmp_path)
    stu = c.students.ensure_default_student()

    pdf_v1 = _make_pdf(
        ["Unit 1 Old Text A " * 15, "Unit 2 Same Text B " * 15],
        toc=[[1, "第一单元", 1], [1, "第二单元", 2]],
    )
    pdf_v2 = _make_pdf(
        ["Unit 1 Revised Text NEW " * 15, "Unit 2 Same Text B " * 15],
        toc=[[1, "第一单元", 1], [1, "第二单元", 2]],
    )
    pdf_v3 = _make_pdf(
        ["Unit 1 Third Edition " * 15, "Unit 2 Same Text B " * 15],
        toc=[[1, "第一单元", 1], [1, "第二单元", 2]],
    )

    # 先入库 v1 并模拟已有讲义
    b1 = asyncio.run(
        c.textbooks.ingest_pdf_bytes(
            pdf_v1,
            title="九年级物理上册",
            grade="九年级",
            term="上册",
            subject="物理",
            publisher="人教版",
            source_type="local",
        )
    )
    ch1 = b1["chapters"][0]["id"]
    with c.db.connect() as conn:
        conn.execute(
            "INSERT INTO knowledge_guides (id, student_id, textbook_id, chapter_id, title, concepts_json) VALUES ('kg1', ?, ?, ?, '第一单元', '[]')",
            (stu["id"], b1["id"], ch1),
        )

    # 关闭自动生成开关
    c.pipeline.set_auto_pipeline_enabled(False)

    # 1) 同名（含符号/空格差异）上传新版 -> 自动覆盖更新同一本书，不新建重复书
    b2 = asyncio.run(
        c.textbooks.ingest_pdf_bytes(
            pdf_v2,
            title="九年级 物理·上册",
            grade="九年级",
            term="上册",
            subject="物理",
            publisher="人教版",
            source_type="local",
        )
    )
    assert b2["id"] == b1["id"]
    assert b2["book_updated"] is True
    assert b2["pending_diff_sync"] == 1
    assert len(c.textbooks.list_textbooks()) == 1

    # 关闭自动开关时，respect_auto_setting=True 绝不偷跑
    assert c.pipeline.enqueue(b2["id"], trigger_reason="book_update", mode="sync_diff", respect_auto_setting=True) is None

    # 覆盖度中暴露 pending_diff_sync=1，且手动点普通 incremental/整体生成时自动提升为 sync_diff
    cov = c.pipeline.get_coverage_map()
    assert cov[b2["id"]]["pending_diff_sync"] == 1
    job = c.pipeline.enqueue(b2["id"], student_id=stu["id"], mode="incremental", respect_auto_setting=False)
    assert job is not None
    assert job["trigger_reason"] == "book_update"
    assert job["stage"] == "sync_diff"

    # 2) 不同标题但同「年级+学科+册次+版本」上传 v3 -> 同样自动就地更新同一本书
    b3 = asyncio.run(
        c.textbooks.ingest_pdf_bytes(
            pdf_v3,
            title="全新文件名_物理修订版",
            grade="九年级",
            term="上册",
            subject="物理",
            publisher="人教版",
            source_type="local",
        )
    )
    assert b3["id"] == b1["id"]
    assert b3["book_updated"] is True
    assert len(c.textbooks.list_textbooks()) == 1


def test_zxx_auto_update_checks_remote_md5_and_updates_only_on_change(tmp_path: Path) -> None:
    c = _make_container(tmp_path)
    stu = c.students.ensure_default_student()

    pdf_v1 = _make_pdf(["Page 1 v1 " * 15, "Page 2 same " * 15], toc=[[1, "Unit 1", 1], [1, "Unit 2", 2]])
    pdf_v2 = _make_pdf(["Page 1 v2 updated " * 15, "Page 2 same " * 15], toc=[[1, "Unit 1", 1], [1, "Unit 2", 2]])
    md5_v1 = hashlib.md5(pdf_v1).hexdigest()
    md5_v2 = hashlib.md5(pdf_v2).hexdigest()

    book = asyncio.run(
        c.textbooks.ingest_pdf_bytes(
            pdf_v1,
            title="英语九年级上册",
            grade="九年级",
            term="上册",
            subject="英语",
            publisher="外研社版",
            source_type="zxx",
            zxx_content_id="cid-eng-9",
            remote_version=f"{md5_v1}|{len(pdf_v1)}|2026-01-01",
        )
    )
    with c.db.connect() as conn:
        conn.execute(
            "INSERT INTO knowledge_guides (id, student_id, textbook_id, chapter_id, title, concepts_json) VALUES ('kg2', ?, ?, ?, 'Unit 1', '[]')",
            (stu["id"], book["id"], book["chapters"][0]["id"]),
        )

    download_calls = 0
    current_remote = {"ti_md5": md5_v1, "ti_size": len(pdf_v1), "update_time": "2026-01-01", "version_fingerprint": f"{md5_v1}|{len(pdf_v1)}|2026-01-01", "title": "英语九年级上册"}

    async def _fake_fetch_ver(cid: str) -> dict[str, Any]:
        assert cid == "cid-eng-9"
        return dict(current_remote)

    async def _fake_download(cid: str) -> tuple[bytes, dict[str, Any]]:
        nonlocal download_calls
        download_calls += 1
        return pdf_v2, {"title": "英语九年级上册", "remote_version": current_remote["version_fingerprint"]}

    c.zxx_client.fetch_remote_version_info = _fake_fetch_ver  # type: ignore[method-assign]
    c.zxx_client.download_pdf_bytes = _fake_download  # type: ignore[method-assign]

    # 1) 远程 MD5 相同 -> 0 次下载、0 本更新
    res_same = asyncio.run(c.textbooks.check_and_auto_update_zxx_books())
    assert res_same["checked"] == 1
    assert res_same["updated_count"] == 0
    assert download_calls == 0

    # 2) 远程发布新版 MD5 -> 自动下载 1 次、就地更新并标记 pending_diff_sync=1
    current_remote = {"ti_md5": md5_v2, "ti_size": len(pdf_v2), "update_time": "2026-09-01", "version_fingerprint": f"{md5_v2}|{len(pdf_v2)}|2026-09-01", "title": "英语九年级上册"}
    res_changed = asyncio.run(c.textbooks.check_and_auto_update_zxx_books())
    assert res_changed["checked"] == 1
    assert res_changed["updated_count"] == 1
    assert download_calls == 1
    refreshed = c.textbooks.get_textbook(book["id"])
    assert refreshed["file_md5"] == md5_v2
    assert refreshed["pending_diff_sync"] == 1
