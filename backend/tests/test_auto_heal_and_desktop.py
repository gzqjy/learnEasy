"""第一阶段测试：后台任务异常自动修复（书本/组卷/插图 + 指数退避上限护栏）与跨平台桌面数据目录解析。"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pymupdf as fitz

from app.api.container import AppContainer
from app.core.config import ConfigLoader, resolve_config_relative_path


def _make_pdf(pages: list[str], toc: list[list[Any]]) -> bytes:
    doc = fitz.open()
    for text in pages:
        page = doc.new_page()
        page.insert_text((72, 72), text, fontsize=11)
    if toc:
        doc.set_toc(toc)
    raw = doc.tobytes()
    doc.close()
    return raw


def test_desktop_user_data_dir_redirection(tmp_path: Path, monkeypatch: Any) -> None:
    user_dir = tmp_path / "app_data_learneasy"
    monkeypatch.setenv("LEARNEASY_DATA_DIR", str(user_dir))
    db_p = resolve_config_relative_path("./data/learneasy_v2.db")
    uploads_p = resolve_config_relative_path("data/uploads")
    assert db_p == (user_dir / "learneasy_v2.db").resolve()
    assert uploads_p == (user_dir / "uploads").resolve()


def test_auto_heal_recovers_books_exams_figures_and_enforces_max_retries(tmp_path: Path) -> None:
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
    stu = c.students.ensure_default_student()
    pdf = _make_pdf(["第一章 欧姆定律 " * 15], toc=[[1, "第一章 欧姆定律", 1]])
    book = asyncio.run(c.textbooks.ingest_pdf_bytes(pdf, title="物理九年级", grade="九年级", subject="物理"))
    ch_id = book["chapters"][0]["id"]

    # 1. 预置：1 本失败的书本任务 + 1 份中断的试卷生成任务 + 1 份含异常插图的已生成试卷
    bad_svg = "<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 200 100'><rect x='10' y='10' width='180' height='80' fill='none' stroke='#333'/></svg>"
    good_svg = (
        "<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 360 200'>"
        "<rect x='0' y='0' width='360' height='200' fill='#ffffff'/>"
        "<rect x='40' y='40' width='280' height='120' fill='none' stroke='#1e293b' stroke-width='2'/>"
        "<line x1='170' y1='148' x2='170' y2='172' stroke='#1e293b' stroke-width='2'/>"
        "<line x1='182' y1='154' x2='182' y2='166' stroke='#1e293b' stroke-width='4'/>"
        "<rect x='110' y='28' width='50' height='24' fill='#ffffff' stroke='#1e293b' stroke-width='2'/>"
        "<text x='135' y='44' text-anchor='middle' font-size='12'>R1</text>"
        "<text x='164' y='188' font-size='12'>+</text>"
        "</svg>"
    )

    with c.db.connect() as conn:
        conn.execute(
            """
            INSERT INTO textbook_pipeline_jobs (id, textbook_id, student_id, status, mode, total_units, completed_units, failed_units, current_step, error_message)
            VALUES ('pj_fail_1', ?, ?, 'failed', 'incremental', 1, 0, 1, '超时', 'timeout')
            """,
            (book["id"], stu["id"]),
        )
        conn.execute(
            """
            INSERT INTO task_runs (id, category, entity_type, entity_id, entity_title, textbook_id, student_id, trigger_reason, status, summary, error_message, payload_json, report_json)
            VALUES ('tr_ex_fail', 'exam_generate', 'exam', 'ex_lost', '中断物理卷', ?, ?, 'manual', 'interrupted', '重启中断', '中断', ?, '{}')
            """,
            (book["id"], stu["id"], f'{{"student_id":"{stu["id"]}","textbook_id":"{book["id"]}","chapter_ids":["{ch_id}"],"question_count":4}}'),
        )
        conn.execute(
            """
            INSERT INTO exams (id, student_id, textbook_id, title, exam_type, chapter_ids_json, total_score, duration_minutes, qr_mode, share_token)
            VALUES ('ex_fig_bad', ?, ?, '异常图试卷', 'unit', ?, 100, 45, 'lan_web', 'tok_bad')
            """,
            (stu["id"], book["id"], f'["{ch_id}"]'),
        )
        conn.execute(
            """
            INSERT INTO exam_questions (id, exam_id, section_title, question_no, question_type, score, difficulty, knowledge_point, stem_md, options_json, answer_md, analysis_md, svg_content, image_path, sort_order)
            VALUES ('q_bad_1', 'ex_fig_bad', '一、选择题', 1, 'single_choice', 100, 'easy', '欧姆定律', '如图所示电路中电源电压为 6V', '[]', 'A', '解析', ?, '', 1)
            """,
            (bad_svg,),
        )

    c.tasks.ensure_baseline_tasks_for_existing_exams()

    # Mock 流水线入队（防止测试起真实后台任务）、试卷生成与插图修复
    enqueued_books: list[tuple[str, str, str]] = []
    retried_exams: list[str] = []
    repaired_figs: list[str] = []

    def _fake_enqueue(tb_id: str, **kwargs: Any) -> dict[str, Any]:
        enqueued_books.append((tb_id, str(kwargs.get("mode")), str(kwargs.get("trigger_reason"))))
        return {"id": "pj_healed", "status": "queued"}

    async def _fake_gen_exam(**kwargs: Any) -> dict[str, Any]:
        eid = str(kwargs.get("reuse_entity_id") or "ex_new")
        retried_exams.append(eid)
        return {"id": eid, "title": "中断物理卷"}

    async def _fake_repair_exam(exam_id: str, **kwargs: Any) -> dict[str, Any]:
        repaired_figs.append(exam_id)
        with c.db.connect() as conn:
            conn.execute("UPDATE exam_questions SET svg_content = ? WHERE exam_id = ?", (good_svg, exam_id))
        rep = {"checked_count": 1, "passed_count": 1, "repaired_count": 1, "filled_count": 0, "fixed_count": 1, "remaining_issue_count": 0, "items": []}
        c.tasks.record_completed_run(
            category="figure_repair",
            entity_type="exam",
            entity_id=exam_id,
            entity_title="异常图试卷",
            textbook_id=book["id"],
            student_id=stu["id"],
            trigger_reason="auto_heal",
            summary="已修复",
            report=rep,
        )
        return {"repaired_count": 1, "report": rep}

    c.pipeline.enqueue = _fake_enqueue  # type: ignore[method-assign]
    c.exams.generate_exam = _fake_gen_exam  # type: ignore[method-assign]
    c.exams.repair_missing_figures = _fake_repair_exam  # type: ignore[method-assign]

    c.auto_heal.update_config(enabled=True, max_retries=2, interval_seconds=60)
    res1 = asyncio.run(c.auto_heal.run_once(force=False))
    assert res1["books_triggered"] == 1
    assert res1["exams_retried"] == 1
    assert res1["figures_repaired"] == 1
    assert enqueued_books == [(book["id"], "retry_failed", "auto_heal")]
    assert retried_exams == ["ex_lost"]
    assert repaired_figs == ["ex_fig_bad"]

    # 2. 退避窗口内再次非强制巡检 -> 书本仍在 failed 时应跳过（退避保护防死循环）
    res2 = asyncio.run(c.auto_heal.run_once(force=False))
    assert res2["books_triggered"] == 0
    assert res2["skipped_backoff"] >= 1

    # 3. 强制重试至达到 max_retries=2 上限 -> 标记 exhausted 转人工待处理
    res3 = asyncio.run(c.auto_heal.run_once(force=True))
    assert res3["books_triggered"] == 1
    assert c.auto_heal.get_status()["exhausted_count"] == 1

    res4 = asyncio.run(c.auto_heal.run_once(force=True, reset_exhausted=False))
    assert res4["books_triggered"] == 0
    assert res4["skipped_exhausted"] >= 1


def test_desktop_launcher_skips_pywebview_without_gui_bindings(monkeypatch: pytest.MonkeyPatch) -> None:
    import importlib.util
    import sys

    launcher_path = Path(__file__).resolve().parents[2] / "desktop" / "launcher.py"
    spec = importlib.util.spec_from_file_location("learneasy_desktop_launcher", launcher_path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    # Linux 缺少 gi/qtpy 时必须返回 False，不触发 pywebview GTK/QT 报错栈
    monkeypatch.setattr(mod.sys, "platform", "linux")
    monkeypatch.setenv("DISPLAY", ":0")
    monkeypatch.delenv("LEARNEASY_NO_WEBVIEW", raising=False)
    monkeypatch.setattr(
        mod.importlib.util,
        "find_spec",
        lambda name: object() if name == "webview" else None,
    )
    assert mod._can_use_pywebview() is False

    # 无桌面环境的 Linux 服务器应跳过浏览器拉起
    monkeypatch.delenv("DISPLAY", raising=False)
    monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
    assert mod._has_desktop_display() is False
    assert mod._open_fallback_ui("http://127.0.0.1:8765") is False
    assert sys.platform is not None
