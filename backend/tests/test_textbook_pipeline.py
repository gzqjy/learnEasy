"""教材全自动后台流水线（目录识别 -> 逐单元解析 -> 知识点梳理 -> 难点提高）与多学生复用回归测试。"""

from __future__ import annotations

import asyncio
import io
from pathlib import Path
from typing import Any

import pymupdf
import pytest

from app.api.container import AppContainer
from app.core.config import ConfigLoader


def _make_pdf_bytes(*, with_bookmarks: bool = True) -> bytes:
    doc = pymupdf.open()
    for idx in range(1, 5):
        page = doc.new_page()
        page.insert_text(
            (72, 72),
            f"Unit {idx}: Numbers and Equations. Core rule on page {idx}: verify every step carefully. "
            f"Example {idx}: 3 + 4 = 7 and 2x = 8 gives x = 4.",
            fontsize=11,
        )
    if with_bookmarks:
        doc.set_toc(
            [
                [1, "第一单元 数的认识", 1],
                [2, "1.1 认识 1-5", 1],
                [1, "第二单元 加减法", 3],
            ]
        )
    buf = io.BytesIO()
    doc.save(buf)
    doc.close()
    return buf.getvalue()


def _build_container(tmp_path: Path) -> AppContainer:
    cfg_file = tmp_path / "settings.yaml"
    cfg_file.write_text(
        f"""
paths:
  data_dir: "{tmp_path / 'data'}"
  db_path: "{tmp_path / 'data' / 'pipe_test.db'}"
  secrets_path: "{tmp_path / 'data' / 'secrets.json'}"
  uploads_dir: "{tmp_path / 'data' / 'uploads'}"
  exports_dir: "{tmp_path / 'data' / 'exports'}"
""",
        encoding="utf-8",
    )
    container = AppContainer(ConfigLoader(config_path=cfg_file))
    container.pipeline._pace_seconds = 0.0
    container.startup()
    return container


async def _wait_for_job(container: AppContainer, job_id: str, timeout: float = 5.0) -> dict[str, Any]:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while loop.time() < deadline:
        job = container.pipeline.get_job(job_id)
        if job["status"] not in ("queued", "running"):
            return job
        await asyncio.sleep(0.02)
    raise TimeoutError(f"job {job_id} did not finish in {timeout}s")


@pytest.mark.asyncio
async def test_auto_pipeline_full_flow_and_multistudent_clone(tmp_path: Path) -> None:
    c = _build_container(tmp_path)
    ai_calls: list[str] = []

    async def fake_complete_json(system_prompt: str, user_prompt: str, **kwargs: Any) -> dict[str, Any]:
        if "目录" in system_prompt or "目录" in user_prompt:
            ai_calls.append("toc")
            return {
                "chapters": [
                    {"title": "第一单元 认识数字", "start_page": 1, "end_page": 2, "sections": []},
                    {"title": "第二单元 简单运算", "start_page": 3, "end_page": 4, "sections": []},
                ]
            }
        if "知识点梳理" in system_prompt:
            ai_calls.append("knowledge")
            return {
                "summary_md": "单元核心总览",
                "concepts": [{"key": "kp_1", "title": "核心概念", "detail_md": "掌握基本定义"}],
                "formulas": [],
                "mindmap_mermaid": "flowchart TD\nA[单元] --> B[核心]",
                "pitfalls": [],
                "examples": [],
            }
        ai_calls.append("breakthrough")
        return {
            "models": [{"title": "高频模型", "difficulty": "medium", "knowledge_point": "核心概念", "pattern_md": "模式", "key_idea_md": "思路"}],
            "methods": [],
            "traps": [],
            "multi_solutions": [],
            "practices": [],
        }

    c.ai.complete_json = fake_complete_json  # type: ignore[method-assign]

    stu_a = c.students.ensure_default_student()["id"]
    stu_b = c.students.create_student(name="二宝", stage="primary", grade="一年级")["id"]

    # 1. 无书签 PDF 入库 -> 自动 AI 识别目录 -> 逐单元解析 + 知识点 + 难点
    book = await c.textbooks.ingest_pdf_bytes(_make_pdf_bytes(with_bookmarks=False), title="一年级数学上册", stage="primary", grade="一年级")
    assert book["toc_status"] == "pending"

    job = c.pipeline.enqueue(book["id"], student_id=stu_a, trigger_reason="upload", respect_auto_setting=True)
    assert job is not None
    done = await _wait_for_job(c, job["id"])
    assert done["status"] == "completed"
    assert done["total_units"] == 2
    assert done["completed_units"] == 2
    assert done["failed_units"] == 0
    assert ai_calls[0] == "toc"
    assert sorted(ai_calls[1:]) == ["breakthrough", "breakthrough", "knowledge", "knowledge"]

    fresh_book = c.textbooks.get_textbook(book["id"])
    u1_id = fresh_book["chapters"][0]["id"]
    u2_id = fresh_book["chapters"][1]["id"]

    # 2. 学生 A 标记掌握度 -> 增量补跑应跳过已存在单元且保留掌握度
    kg_a = c.knowledge.get_guide(stu_a, u1_id)
    assert kg_a is not None
    c.knowledge.update_concept_mastery(kg_a["id"], "kp_1", "mastered")

    ai_calls.clear()
    job_inc = c.pipeline.enqueue(book["id"], student_id=stu_a, trigger_reason="manual", mode="incremental")
    assert job_inc is not None
    done_inc = await _wait_for_job(c, job_inc["id"])
    assert done_inc["status"] == "completed"
    assert ai_calls == []  # 全部命中缓存跳过
    assert c.knowledge.get_guide(stu_a, u1_id)["mastery_map"]["kp_1"] == "mastered"

    # 3. 多学生基线自动克隆：学生 B 打开同一本书无需再调 AI，且掌握度完全独立
    kg_b = c.knowledge.get_guide(stu_b, u1_id)
    bt_b = c.breakthrough.get_guide(stu_b, u1_id)
    assert kg_b is not None and kg_b["student_id"] == stu_b
    assert kg_b["mastery_map"] == {}  # 独立掌握度
    assert bt_b is not None and bt_b["student_id"] == stu_b and bt_b["targeted_weak_points"] is False
    assert ai_calls == []

    # 4. 手动修改目录：第一单元未变，第二单元改名 -> 第一单元保留原 ID 与掌握度，仅第二单元重算
    c.textbooks.save_manual_chapters(
        book["id"],
        [
            {"title": "第一单元 认识数字", "start_page": 1, "end_page": 2, "sections": []},
            {"title": "第二单元 加法进阶", "start_page": 3, "end_page": 4, "sections": []},
        ],
    )
    after_edit = c.textbooks.get_textbook(book["id"])
    assert after_edit["chapters"][0]["id"] == u1_id
    assert after_edit["chapters"][1]["id"] != u2_id
    assert c.knowledge.get_guide(stu_a, u1_id)["mastery_map"]["kp_1"] == "mastered"

    job_edit = c.pipeline.enqueue(book["id"], student_id=stu_a, trigger_reason="toc_manual", mode="incremental")
    assert job_edit is not None
    done_edit = await _wait_for_job(c, job_edit["id"])
    assert done_edit["status"] == "completed"
    assert ai_calls == ["knowledge", "breakthrough"]  # 仅第二单元重算

    # 5. 全局总开关关闭时自动触发返回 None
    c.pipeline.set_auto_pipeline_enabled(False)
    assert c.pipeline.enqueue(book["id"], student_id=stu_a, trigger_reason="upload", respect_auto_setting=True) is None
    await c.pipeline.shutdown()


@pytest.mark.asyncio
async def test_pipeline_partial_failure_retry_and_restart_interrupted(tmp_path: Path) -> None:
    c = _build_container(tmp_path)
    fail_first_unit = {"enabled": True}

    async def flaky_complete_json(system_prompt: str, user_prompt: str, **kwargs: Any) -> dict[str, Any]:
        if fail_first_unit["enabled"] and "第一单元" in user_prompt:
            raise RuntimeError("模拟第一单元临时限流 429")
        if "知识点梳理" in system_prompt:
            return {"summary_md": "ok", "concepts": [{"key": "k1", "title": "t1", "detail_md": "d1"}], "formulas": [], "mindmap_mermaid": "", "pitfalls": [], "examples": []}
        return {"models": [], "methods": [], "traps": [], "multi_solutions": [], "practices": []}

    c.ai.complete_json = flaky_complete_json  # type: ignore[method-assign]
    stu_a = c.students.ensure_default_student()["id"]
    book = await c.textbooks.ingest_pdf_bytes(_make_pdf_bytes(with_bookmarks=True), title="测试书", stage="primary", grade="一年级")

    # 第一单元失败时跳过并继续完成小节 1.1 与第二单元 -> partial_failed（全书共 3 项：2 章 + 1 节）
    job = c.pipeline.enqueue(book["id"], student_id=stu_a, trigger_reason="upload")
    assert job is not None
    res = await _wait_for_job(c, job["id"])
    assert res["status"] == "partial_failed"
    assert res["completed_units"] == 2
    assert res["failed_units"] == 1

    # 恢复后点「重试失败项」 -> 仅补跑第一单元并全部完成（章与节均已生成知识点与难点）
    fail_first_unit["enabled"] = False
    retry_job = c.pipeline.enqueue(book["id"], student_id=stu_a, trigger_reason="manual", mode="retry_failed")
    assert retry_job is not None
    res2 = await _wait_for_job(c, retry_job["id"])
    assert res2["status"] == "completed"
    assert res2["completed_units"] == 3
    assert res2["failed_units"] == 0
    sec_ch = next(ch for ch in book["chapters"] if ch["level"] == "section")
    assert c.knowledge.get_guide(stu_a, sec_ch["id"]) is not None
    assert c.breakthrough.get_guide(stu_a, sec_ch["id"]) is not None

    # 模拟服务重启：遗留的 running 任务应被标为 interrupted
    with c.db.connect() as conn:
        conn.execute(
            """
            INSERT INTO textbook_pipeline_jobs (id, textbook_id, student_id, status, stage)
            VALUES ('pj_stale', ?, ?, 'running', 'unit_pipeline')
            """,
            (book["id"], stu_a),
        )
    changed = c.pipeline.mark_stale_jobs_interrupted()
    assert changed == 1
    assert c.pipeline.get_job("pj_stale")["status"] == "interrupted"

    # 教材预览能力：单页 JPEG 渲染、页内文本元信息与越界页码拦截
    img_bytes = c.textbooks.render_page_image(book["id"], 1, dpi=120)
    assert img_bytes.startswith(b"\xff\xd8")
    assert len(img_bytes) < 550_000

    page_info = c.textbooks.get_page_preview_info(book["id"], 1)
    assert page_info["page_no"] == 1
    assert page_info["page_count"] == 4
    assert "Unit 1" in page_info["raw_text"]

    pdf_path, pdf_name = c.textbooks.get_textbook_file_path(book["id"])
    assert pdf_path.is_file() and pdf_name.endswith(".pdf")

    with pytest.raises(ValueError):
        c.textbooks.render_page_image(book["id"], 999)

    await c.pipeline.shutdown()


@pytest.mark.asyncio
async def test_pipeline_concurrent_units_and_guides_speedup(tmp_path: Path) -> None:
    import time

    c = _build_container(tmp_path)
    c.pipeline.set_pipeline_config(auto_pipeline_enabled=True, concurrency=4)

    doc = pymupdf.open()
    for idx in range(1, 5):
        p = doc.new_page()
        p.insert_text((72, 72), f"Chapter {idx}: detailed textbook lesson content for concurrent test. " * 4, fontsize=11)
    doc.set_toc([[1, f"第 {i} 单元", i] for i in range(1, 5)])
    buf = io.BytesIO()
    doc.save(buf)
    doc.close()

    in_flight = 0
    peak_in_flight = 0

    async def slow_ai(system_prompt: str, user_prompt: str, **kwargs: Any) -> dict[str, Any]:
        nonlocal in_flight, peak_in_flight
        in_flight += 1
        peak_in_flight = max(peak_in_flight, in_flight)
        try:
            await asyncio.sleep(0.15)
        finally:
            in_flight -= 1
        if "知识点梳理" in system_prompt:
            return {"summary_md": "ok", "concepts": [{"key": "k1", "title": "c1", "detail_md": "d1"}], "formulas": [], "mindmap_mermaid": "", "pitfalls": [], "examples": []}
        return {"models": [], "methods": [], "traps": [], "multi_solutions": [], "practices": []}

    c.ai.complete_json = slow_ai  # type: ignore[method-assign]
    stu_id = c.students.ensure_default_student()["id"]
    book = await c.textbooks.ingest_pdf_bytes(buf.getvalue(), title="四单元并发测试教材", stage="junior", grade="八年级")

    t0 = time.monotonic()
    job = c.pipeline.enqueue(book["id"], student_id=stu_id, trigger_reason="manual")
    assert job is not None
    done = await _wait_for_job(c, job["id"], timeout=5.0)
    elapsed = time.monotonic() - t0

    assert done["status"] == "completed"
    assert done["completed_units"] == 4
    # 4 单元 × 2 份讲义（每份 0.15s），串行需 >= 1.20s；并发执行应明显提速且峰值并行数 >= 4
    assert peak_in_flight >= 4, f"Expected parallel AI calls >= 4, got {peak_in_flight}"
    assert elapsed < 0.75, f"Expected concurrent speedup < 0.75s, took {elapsed:.2f}s"
    await c.pipeline.shutdown()
