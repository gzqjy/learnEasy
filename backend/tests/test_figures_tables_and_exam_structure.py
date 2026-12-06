"""测试插图防丢失/物理坏图质检/防裁切 viewBox、Markdown 表格渲染与组卷分类/分值/排序规范化。"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pymupdf as fitz

from app.ai.figure_helper import backfill_missing_svgs
from app.api.container import AppContainer
from app.core.config import ConfigLoader
from app.infra.latex_renderer import render_markdown_for_html
from app.infra.svg_sanitizer import audit_svg_quality, render_svg_to_png_bytes, safe_sanitize_svg
from app.services.exam_service import normalize_and_classify_exam_questions


def _make_pdf(pages: list[str], toc: list[list[Any]]) -> bytes:
    doc = fitz.open()
    for text in pages:
        p = doc.new_page()
        p.insert_text((48, 72), text, fontsize=11)
    doc.set_toc(toc)
    data = doc.tobytes()
    doc.close()
    return data


def test_svg_viewbox_anti_clip_xml_repair_and_physics_audit() -> None:
    # 1. 修复裸 & 和 <text> 内裸 <，并自动外扩出界文字 viewBox（如 x=295 的“中性线”）
    raw = (
        "<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 320 180'>"
        "<line x1='30' y1='30' x2='290' y2='30' stroke='#ef4444' stroke-width='2'/>"
        "<text x='295' y='35' font-size='12'>中性线 & 保护线</text>"
        "<text x='50' y='80' font-size='12'>R1 < R2</text>"
        "</svg>"
    )
    cleaned = safe_sanitize_svg(raw)
    assert "<svg" in cleaned
    assert "&amp;" in cleaned
    assert "&lt;" in cleaned
    # viewBox 宽度应从 320 自动外扩以完整容纳右侧文字
    assert 'viewBox="0 0 320 180"' not in cleaned

    # 2. 物理坏图自动质检：残缺电路（缺电源/开关/灯泡）与波浪线螺线管必须被检出
    broken_circuit = (
        "<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 320 160'>"
        "<rect x='30' y='30' width='260' height='100' fill='none' stroke='#333' stroke-width='2'/>"
        "<circle cx='80' cy='30' r='14' fill='#fff' stroke='#333'/>"
        "<text x='74' y='35'>甲</text>"
        "<line x1='160' y1='30' x2='160' y2='130' stroke='#333'/>"
        "</svg>"
    )
    issues_c = audit_svg_quality(broken_circuit, "在如图所示的电路中，闭合开关后，两灯均能发光，关于电表甲和乙...")
    assert issues_c

    broken_solenoid = (
        "<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 320 160'>"
        "<rect x='70' y='60' width='180' height='40' fill='#e0e0e0'/>"
        "<path d='M85,55 Q95,40 105,60 Q115,80 125,55' fill='none' stroke='#333'/>"
        "</svg>"
    )
    issues_s = audit_svg_quality(broken_solenoid, "如图所示的通电螺线管，电流从右端流入、左端流出...")
    assert issues_s

    # 3. 合格的物理温度计对比图应通过质检
    good_thermo = (
        "<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 320 200'>"
        "<rect width='320' height='200' fill='#f8fafc'/>"
        "<rect x='60' y='30' width='16' height='130' fill='#e2e8f0' stroke='#334155'/>"
        "<circle cx='68' cy='165' r='14' fill='#ef4444'/>"
        "<line x1='68' y1='160' x2='68' y2='60' stroke='#ef4444' stroke-width='4'/>"
        "<rect x='220' y='30' width='16' height='130' fill='#e2e8f0' stroke='#334155'/>"
        "<circle cx='228' cy='165' r='14' fill='#94a3b8'/>"
        "<line x1='228' y1='138' x2='228' y2='75' stroke='#94a3b8' stroke-width='4'/>"
        "</svg>"
    )
    assert audit_svg_quality(good_thermo, "如图是实验室温度计和医用体温计的结构对比示意图。") == []

    # 4. <style> 安全规则内联 + <radialGradient> 大小写保留 + translate 偏移感知 viewBox
    styled_svg = (
        "<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 400 240'>"
        "<defs><radialGradient id='g1'><stop offset='0%' stop-color='#fff'/></radialGradient></defs>"
        "<style>.wire { stroke: #111; stroke-width: 2; } .box { fill: none; stroke: #222; }</style>"
        "<line class='wire' x1='40' y1='40' x2='200' y2='40'/>"
        "<rect class='box' x='60' y='80' width='80' height='40'/>"
        "<g transform='translate(180, 50)'><text x='0' y='-20' font-size='12'>U=12V</text></g>"
        "</svg>"
    )
    cleaned_styled = safe_sanitize_svg(styled_svg)
    assert "<style" not in cleaned_styled
    assert "radialGradient" in cleaned_styled
    assert "stroke:#111" in cleaned_styled
    assert 'viewBox="0 0 400 240"' in cleaned_styled

    # 5. 缺 stroke 的隐身 class 导线与缺 V1/V2、穿心导线均应被 audit_svg_quality 检出
    invisible_wire_svg = (
        "<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 400 240'>"
        "<line class='wire' x1='40' y1='40' x2='300' y2='40'/>"
        "<line class='wire' x1='300' y1='40' x2='300' y2='180'/>"
        "<circle cx='120' cy='40' r='15' fill='none' stroke='#000'/>"
        "</svg>"
    )
    inv_issues = audit_svg_quality(invisible_wire_svg, "如图所示的电路中，电源电压不变，电压表 V1 与 V2 示数...")
    assert any("stroke" in i for i in inv_issues)
    assert any("V₁" in i or "V1" in i for i in inv_issues)
    assert any("穿过了" in i for i in inv_issues)


def test_markdown_table_rendering_with_latex_and_no_blank_line() -> None:
    md = (
        "根据下表数据判断：\n"
        "| 介质 | 声速 ($\\text{m/s}$) | 绝对值示例 |\n"
        "| :--- | :---: | ---: |\n"
        "| 空气 ($15^\\circ\\text{C}$) | 340 | $|x|=1$ |\n"
        "| 铁 | 5200 | $|-2|=2$ |"
    )
    html_out = render_markdown_for_html(md)
    assert '<table class="md-table">' in html_out
    assert "<thead>" in html_out and "<tbody>" in html_out
    assert "$|x|=1$" in html_out
    assert "5200" in html_out


def test_exam_classification_sorting_and_exact_score_normalization() -> None:
    # 故意打乱题型顺序、题号乱序且总分 = 98（少 2 分）
    messy = [
        {"section_title": "三、计算题", "question_no": 10, "question_type": "calculation", "score": 28, "stem_md": "求功率"},
        {"section_title": "二、填空题", "question_no": 6, "question_type": "fill_in_the_blank", "score": 10, "stem_md": "第二道填空"},
        {"section_title": "一、单项选择题（共2题，共20分）", "question_no": 2, "question_type": "hard", "score": 15, "options": ["A.1", "B.2", "C.3", "D.4"], "stem_md": "选择2"},
        {"section_title": "一、单项选择题（共2题，共20分）", "question_no": 1, "question_type": "single_choice", "score": 15, "options": ["A.1", "B.2", "C.3", "D.4"], "stem_md": "选择1"},
        {"section_title": "二、填空题", "question_no": 5, "question_type": "fill_in_the_blank", "score": 10, "stem_md": "第一道填空"},
        {"section_title": "三、实验探究题", "question_no": 8, "question_type": "experiment", "score": 20, "stem_md": "探究实验"},
    ]
    norm, total = normalize_and_classify_exam_questions(messy, fallback_kp="电功率", target_total=100.0)
    assert total == 100.0
    assert [q["question_no"] for q in norm] == [1, 2, 3, 4, 5, 6]
    # 严格按：一、选择题 -> 二、填空题 -> 三、实验探究题 -> 四、计算题 排序，且类内按原题号升序
    assert [q["stem_md"] for q in norm] == ["选择1", "选择2", "第一道填空", "第二道填空", "探究实验", "求功率"]
    assert norm[0]["section_title"].startswith("一、选择题（共 2 题，每题 15 分，共 30 分）")
    assert norm[2]["section_title"].startswith("二、填空题（共 2 题，每题 10 分，共 20 分）")
    assert norm[4]["section_title"].startswith("三、实验探究题（共 1 题，每题 20 分，共 20 分）")
    assert norm[5]["section_title"].startswith("四、计算题（共 1 题，每题 30 分，共 30 分）")


def test_exam_auto_backfills_missing_and_defective_svgs_and_guides_keep_svgs(tmp_path: Path) -> None:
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
    pdf = _make_pdf(["第一章 电路与欧姆定律 正文内容 " * 15], toc=[[1, "第一章 电路", 1]])
    book = asyncio.run(c.textbooks.ingest_pdf_bytes(pdf, title="物理九年级", grade="九年级", subject="物理"))
    ch_id = book["chapters"][0]["id"]

    calls: list[str] = []

    async def _fake_complete_json(system_prompt: str, user_prompt: str, **kwargs: Any) -> dict[str, Any]:
        calls.append(system_prompt[:20])
        if "补绘" in system_prompt or "重绘" in system_prompt or "矢量配图绘制专家" in system_prompt:
            import json as _json
            # 从 user_prompt 中提取待补绘 id
            idx_json = user_prompt.find("[")
            arr = _json.loads(user_prompt[idx_json:])
            fixed_svg = (
                "<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 400 240'>"
                "<rect x='40' y='40' width='320' height='160' fill='none' stroke='#1e293b' stroke-width='2'/>"
                "<line x1='180' y1='200' x2='180' y2='180' stroke='#1e293b' stroke-width='2'/>"
                "<line x1='190' y1='200' x2='190' y2='186' stroke='#1e293b' stroke-width='4'/>"
                "<circle cx='120' cy='40' r='16' fill='#fff' stroke='#1e293b' stroke-width='2'/>"
                "<line x1='109' y1='29' x2='131' y2='51' stroke='#1e293b' stroke-width='1.5'/>"
                "<line x1='131' y1='29' x2='109' y2='51' stroke='#1e293b' stroke-width='1.5'/>"
                "<circle cx='260' cy='40' r='16' fill='#fff' stroke='#1e293b' stroke-width='2'/>"
                "<line x1='249' y1='29' x2='271' y2='51' stroke='#1e293b' stroke-width='1.5'/>"
                "<line x1='271' y1='29' x2='249' y2='51' stroke='#1e293b' stroke-width='1.5'/>"
                "<text x='120' y='72' text-anchor='middle' font-size='12'>L1</text>"
                "<text x='260' y='72' text-anchor='middle' font-size='12'>L2</text>"
                "</svg>"
            )
            return {"figures": [{"id": x["id"], "svg_content": fixed_svg} for x in arr]}
        if "知识点梳理" in system_prompt:
            return {
                "summary_md": "总览",
                "concepts": [
                    {
                        "key": "kp_1",
                        "title": "串联电路",
                        "detail_md": "电流处处相等",
                        "svg_content": "<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 360 180'><rect x='20' y='20' width='320' height='140' fill='none' stroke='#2563eb'/><circle cx='120' cy='20' r='14' fill='#fff' stroke='#2563eb'/><text x='120' y='24' text-anchor='middle'>L1</text></svg>",
                    }
                ],
                "formulas": [],
                "mindmap_mermaid": "",
                "pitfalls": [],
                "examples": [],
            }
        # 组卷：Q1 提到“如图所示”但故意留空 svg_content；Q2 故意给残缺电路 SVG
        return {
            "title": "物理电路测验",
            "duration_minutes": 45,
            "questions": [
                {
                    "section_title": "一、选择题",
                    "question_no": 1,
                    "question_type": "single_choice",
                    "score": 50,
                    "knowledge_point": "电路识别",
                    "stem_md": "如图所示的电路中，闭合开关后两灯均发光，下列说法正确的是（　　）",
                    "options": ["A. 串联", "B. 并联", "C. 短路", "D. 断路"],
                    "answer_md": "A",
                    "analysis_md": "串联电路",
                    "svg_content": "",
                },
                {
                    "section_title": "二、解答题",
                    "question_no": 2,
                    "question_type": "free_response",
                    "score": 50,
                    "knowledge_point": "串联电路",
                    "stem_md": "在如图所示电路中，求两灯 L1、L2 电流关系。",
                    "options": [],
                    "answer_md": "相等",
                    "analysis_md": "串联电流处处相等",
                    "svg_content": "<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 320 160'><rect x='20' y='20' width='280' height='120' fill='none' stroke='#333'/></svg>",
                },
            ],
        }

    c.ai.complete_json = _fake_complete_json  # type: ignore[method-assign]

    # 1. 知识点梳理保留概念插图
    kg = asyncio.run(c.knowledge.generate_guide(student_id=stu["id"], chapter_id=ch_id, force=True))
    assert "<svg" in kg["concepts"][0]["svg_content"]

    # 2. 组卷自动补绘缺失图 + 自动重绘残缺物理电路图 -> 最终 0 缺失、0 缺陷、分组有序
    exam = asyncio.run(
        c.exams.generate_exam(student_id=stu["id"], textbook_id=book["id"], chapter_ids=[ch_id], question_count=4)
    )
    assert exam["missing_figure_count"] == 0
    assert len(exam["sections"]) == 2
    assert all("<svg" in q["svg_content"] for q in exam["questions"])
    assert all(len(q["figure_issues"]) == 0 for q in exam["questions"])


def test_render_svg_to_png_and_visual_audit_redraw_closed_loop() -> None:
    # 1. 验证 render_svg_to_png_bytes 对渐变 fill='url(#...)' 不渲染为纯黑，并正常产出 PNG
    grad_svg = (
        "<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 200 120'>"
        "<defs>"
        "<radialGradient id='g1'><stop offset='0%' stop-color='#fde68a'/><stop offset='100%' stop-color='#f59e0b'/></radialGradient>"
        "<marker id='arr' markerWidth='8' markerHeight='8' refX='6' refY='4' orient='auto'>"
        "<path d='M0,0 L8,4 L0,8 Z' fill='#dc2626'/></marker>"
        "</defs>"
        "<circle cx='100' cy='60' r='40' fill='url(#g1)' stroke='#d97706' stroke-width='2'/>"
        "<line x1='20' y1='60' x2='60' y2='60' stroke='#dc2626' stroke-width='2' marker-end='url(#arr)'/>"
        "<text x='100' y='112' text-anchor='middle' font-size='12'>图甲</text>"
        "</svg>"
    )
    png_bytes = render_svg_to_png_bytes(grad_svg, dpi=120)
    assert png_bytes is not None and png_bytes.startswith(b"\x89PNG")
    # 校验圆心像素不是纯黑（展平渐变起效）
    from io import BytesIO
    from PIL import Image

    im = Image.open(BytesIO(png_bytes)).convert("RGB")
    cx_rgb = im.getpixel((im.width // 2, im.height // 2))
    assert cx_rgb[0] > 180 and cx_rgb[1] > 150  # 浅黄 #fde68a 而非黑色 (0,0,0)

    # 2. 验证 backfill_missing_svgs 视觉闭环：现有 SVG 通过静态规则，但视觉审查返回 ok=false 时自动触发定向重绘
    init_svg = (
        "<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 360 200'>"
        "<rect x='0' y='0' width='360' height='200' fill='#ffffff'/>"
        "<rect x='40' y='40' width='280' height='120' fill='none' stroke='#1e293b' stroke-width='2'/>"
        "<line x1='170' y1='148' x2='170' y2='172' stroke='#1e293b' stroke-width='2'/>"
        "<line x1='182' y1='154' x2='182' y2='166' stroke='#1e293b' stroke-width='4'/>"
        "<circle cx='120' cy='40' r='14' fill='#ffffff' stroke='#1e293b' stroke-width='2'/>"
        "<line x1='110' y1='30' x2='130' y2='50' stroke='#1e293b' stroke-width='1.5'/>"
        "<line x1='130' y1='30' x2='110' y2='50' stroke='#1e293b' stroke-width='1.5'/>"
        "<text x='120' y='68' text-anchor='middle' font-size='12'>L1</text>"
        "<rect x='215' y='28' width='50' height='24' fill='#ffffff' stroke='#1e293b' stroke-width='2'/>"
        "<text x='240' y='44' text-anchor='middle' font-size='12'>L2</text>"
        "<text x='164' y='188' font-size='12'>+</text>"
        "</svg>"
    )
    fixed_svg = init_svg.replace("L2</text>", "R2</text>")

    class _MockVisionAI:
        def __init__(self) -> None:
            self.audit_calls = 0
            self.redraw_prompts: list[str] = []

        async def complete_json(self, system_prompt: str, user_prompt: str, **kwargs: Any) -> dict[str, Any]:
            if kwargs.get("images"):
                self.audit_calls += 1
                assert kwargs.get("role") == "strong_vision"
                assert kwargs["images"][0][0].startswith(b"\x89PNG")
                return {"ok": False, "issues": "图中标成了 L2，但题干要求为电阻 R2，请重绘"}
            self.redraw_prompts.append(user_prompt)
            return {"figures": [{"id": "q_vis_1", "svg_content": fixed_svg}]}

    mock_ai = _MockVisionAI()
    items = [
        {
            "id": "q_vis_1",
            "stem_md": "如图所示电路由灯泡 L1 与电阻 R2 组成。",
            "options": [],
            "answer_md": "R2",
            "analysis_md": "串联电路",
            "svg_content": init_svg,
        }
    ]
    repaired = asyncio.run(
        backfill_missing_svgs(
            mock_ai,  # type: ignore[arg-type]
            items,
            subject="物理",
            grade="九年级",
            visual_audit=True,
            audit_existing=True,
            max_visual_rounds=1,
        )
    )
    assert repaired == 1
    assert mock_ai.audit_calls == 1
    assert len(mock_ai.redraw_prompts) == 1
    assert "视觉审查" in mock_ai.redraw_prompts[0] and "未通过" in mock_ai.redraw_prompts[0]
    assert "R2" in items[0]["svg_content"]


def test_superseded_failed_pipeline_jobs_auto_archive_on_startup_and_retry(tmp_path: Path) -> None:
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
    pdf = _make_pdf(["第一单元 内容 " * 15], toc=[[1, "第一单元", 1]])
    book = asyncio.run(c.textbooks.ingest_pdf_bytes(pdf, title="物理九年级", grade="九年级", subject="物理"))
    tb_id = book["id"]

    # 1. 插入一条旧 interrupted + 一条更新的 completed（模拟之前点击继续补跑已跑完）
    with c.db.connect() as conn:
        conn.execute(
            """
            INSERT INTO textbook_pipeline_jobs (
                id, textbook_id, student_id, status, mode, total_units, completed_units, failed_units,
                current_step, error_message, created_at, updated_at
            ) VALUES
                ('pj_old_int', ?, ?, 'interrupted', 'incremental', 5, 1, 0, '服务重启中断', '服务重启', '2026-12-06 04:14:00', '2026-12-06 04:15:00'),
                ('pj_new_ok', ?, ?, 'completed', 'incremental', 5, 5, 0, '全书解析完成', '', '2026-12-06 04:20:00', '2026-12-06 04:21:00')
            """,
            (tb_id, stu["id"], tb_id, stu["id"]),
        )

    # 启动清理应自动归档已被最新 completed 替代的陈旧 interrupted 记录
    c.pipeline.mark_stale_jobs_interrupted()
    overview = c.pipeline.list_jobs_overview(limit=20)
    assert overview["runtime"]["failed_count"] == 0
    old_job = next(j for j in overview["items"] if j["id"] == "pj_old_int")
    assert old_job["status"] == "cancelled"
    assert old_job["error_message"] == ""

    # 2. 若某教材最新记录仍是 failed，发起继续补跑（enqueue）时应立刻归档旧 failed，避免界面残留两份记录
    with c.db.connect() as conn:
        conn.execute(
            """
            INSERT INTO textbook_pipeline_jobs (
                id, textbook_id, student_id, status, mode, total_units, completed_units, failed_units,
                current_step, error_message, created_at, updated_at
            ) VALUES ('pj_recent_fail', ?, ?, 'failed', 'incremental', 5, 0, 5, '失败', '网络超时', '2026-12-06 05:00:00', '2026-12-06 05:01:00')
            """,
            (tb_id, stu["id"]),
        )
    assert c.pipeline.list_jobs_overview(limit=20)["runtime"]["failed_count"] == 1
    c.pipeline._ensure_worker_started = lambda: None  # type: ignore[method-assign]
    new_job = c.pipeline.enqueue(tb_id, student_id=stu["id"])
    assert new_job["status"] == "queued"
    ov2 = c.pipeline.list_jobs_overview(limit=20)
    assert ov2["runtime"]["failed_count"] == 0
    archived_fail = next(j for j in ov2["items"] if j["id"] == "pj_recent_fail")
    assert archived_fail["status"] == "cancelled"


def test_three_module_figure_repair_report_and_single_redraw_with_hint(tmp_path: Path) -> None:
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
    pdf = _make_pdf(["第一章 欧姆定律与电功率 " * 20], toc=[[1, "第一章 欧姆定律", 1]])
    book = asyncio.run(c.textbooks.ingest_pdf_bytes(pdf, title="物理九年级", grade="九年级", subject="物理"))
    ch_id = book["chapters"][0]["id"]

    svg_v1 = (
        "<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 360 200'>"
        "<rect x='0' y='0' width='360' height='200' fill='#ffffff'/>"
        "<rect x='40' y='40' width='280' height='120' fill='none' stroke='#1e293b' stroke-width='2'/>"
        "<line x1='170' y1='148' x2='170' y2='172' stroke='#1e293b' stroke-width='2'/>"
        "<line x1='182' y1='154' x2='182' y2='166' stroke='#1e293b' stroke-width='4'/>"
        "<rect x='110' y='28' width='50' height='24' fill='#ffffff' stroke='#1e293b' stroke-width='2'/>"
        "<text x='135' y='44' text-anchor='middle' font-size='12'>R1_OLD</text>"
        "<text x='164' y='188' font-size='12'>+</text>"
        "</svg>"
    )
    svg_v2 = svg_v1.replace("R1_OLD", "R1_FIXED")
    svg_v3 = svg_v1.replace("R1_OLD", "R1_HINTED")

    # 直接写入一份试卷、一份知识点梳理与一份难点提高，测试三模块的整页修复报告与单图重绘
    with c.db.connect() as conn:
        conn.execute(
            """
            INSERT INTO exams (id, student_id, textbook_id, title, exam_type, chapter_ids_json, total_score, duration_minutes, qr_mode, share_token)
            VALUES ('ex_t1', ?, ?, '物理测试卷', 'unit', ?, 100, 45, 'lan_web', 'tok_t1')
            """,
            (stu["id"], book["id"], f'["{ch_id}"]'),
        )
        conn.execute(
            """
            INSERT INTO exam_questions (id, exam_id, section_title, question_no, question_type, score, difficulty, knowledge_point, stem_md, options_json, answer_md, analysis_md, svg_content, image_path, sort_order)
            VALUES ('q_t1', 'ex_t1', '一、选择题', 1, 'single_choice', 100, 'easy', '欧姆定律', '如图所示串联电路', '[]', 'A', '解析', ?, '', 1)
            """,
            (svg_v1,),
        )
        conn.execute(
            """
            INSERT INTO knowledge_guides (id, student_id, textbook_id, chapter_id, title, summary_md, concepts_json, formulas_json, mindmap_mermaid, pitfalls_json, examples_json, mastery_map_json, source_hash)
            VALUES ('kg_t1', ?, ?, ?, '第一章 知识点', '总览', ?, '[]', '', '[]', '[]', '{}', 'h1')
            """,
            (stu["id"], book["id"], ch_id, f'[{{"key":"kp1","title":"串联电阻","detail_md":"电路如图","svg_content":"{svg_v1}"}}]'),
        )
        conn.execute(
            """
            INSERT INTO breakthrough_guides (id, student_id, textbook_id, chapter_id, title, targeted_weak_points, models_json, methods_json, traps_json, multi_solutions_json, practices_json, source_hash)
            VALUES ('bg_t1', ?, ?, ?, '第一章 难点', 0, '[]', '[]', '[]', '[]', ?, 'h1')
            """,
            (stu["id"], book["id"], ch_id, f'[{{"id":"bp1","difficulty":"medium","knowledge_point":"串联","stem_md":"如图电路","options":[],"answer_md":"A","analysis_md":"解","svg_content":"{svg_v1}"}}]'),
        )

    captured_prompts: list[str] = []
    vision_calls = {"n": 0}

    async def _mock_ai(system_prompt: str, user_prompt: str, **kwargs: Any) -> dict[str, Any]:
        if kwargs.get("images"):
            vision_calls["n"] += 1
            # 奇数次视觉审查报错、偶数次复核通过（模拟 2 轮闭环）
            if "R1_OLD" in user_prompt or vision_calls["n"] % 2 == 1:
                return {"ok": False, "issues": "标签仍为旧版 R1_OLD，需更新"}
            return {"ok": True, "issues": ""}
        captured_prompts.append(user_prompt)
        import json as _json

        arr = _json.loads(user_prompt[user_prompt.find("[") :])
        out_svg = svg_v3 if "指针应指向2.4V" in user_prompt else svg_v2
        return {"figures": [{"id": x["id"], "svg_content": out_svg} for x in arr]}

    c.ai.complete_json = _mock_ai  # type: ignore[method-assign]

    # 1. 组卷整卷修复报告 + 单题带提示重绘
    ex_rep = asyncio.run(c.exams.repair_missing_figures("ex_t1"))
    assert ex_rep["repaired_count"] == 1
    assert ex_rep["report"]["checked_count"] == 1
    assert ex_rep["report"]["fixed_count"] == 1
    assert ex_rep["report"]["items"][0]["label"] == "第 1 题"
    assert "R1_FIXED" in ex_rep["exam"]["questions"][0]["svg_content"]

    ex_single = asyncio.run(c.exams.redraw_question_figure("ex_t1", "q_t1", user_hint="指针应指向2.4V"))
    assert ex_single["report"]["changed"] is True
    assert "指针应指向2.4V" in ex_single["report"]["issues"]
    assert "R1_HINTED" in ex_single["exam"]["questions"][0]["svg_content"]

    # 2. 知识点梳理整页修复 + 单概念重绘
    kg_rep = asyncio.run(c.knowledge.repair_figures("kg_t1"))
    assert kg_rep["report"]["checked_count"] == 1
    assert "R1_FIXED" in kg_rep["guide"]["concepts"][0]["svg_content"]
    kg_single = asyncio.run(c.knowledge.redraw_figure("kg_t1", section="concepts", item_index=0, user_hint="指针应指向2.4V"))
    assert kg_single["report"]["changed"] is True
    assert "R1_HINTED" in kg_single["guide"]["concepts"][0]["svg_content"]

    # 3. 难点提高整页修复 + 单变式题重绘
    bg_rep = asyncio.run(c.breakthrough.repair_figures("bg_t1"))
    assert bg_rep["report"]["checked_count"] == 1
    assert "R1_FIXED" in bg_rep["guide"]["practices"][0]["svg_content"]
    bg_single = asyncio.run(c.breakthrough.redraw_figure("bg_t1", section="practices", item_index=0, user_hint="指针应指向2.4V"))
    assert bg_single["report"]["changed"] is True
    assert "R1_HINTED" in bg_single["guide"]["practices"][0]["svg_content"]


def test_three_dimension_task_center_grouping_history_and_baseline_backfill(tmp_path: Path) -> None:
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
    pdf = _make_pdf(["第一章 欧姆定律 " * 20], toc=[[1, "第一章 欧姆定律", 1]])
    book = asyncio.run(c.textbooks.ingest_pdf_bytes(pdf, title="物理九年级", grade="九年级", subject="物理"))
    ch_id = book["chapters"][0]["id"]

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

    # 1. 预置 1 份历史试卷 + 2 条同一本书的流水线任务
    with c.db.connect() as conn:
        conn.execute(
            """
            INSERT INTO textbook_pipeline_jobs (id, textbook_id, student_id, status, mode, total_units, completed_units, failed_units, current_step, created_at, updated_at)
            VALUES
                ('pj_1', ?, ?, 'cancelled', 'incremental', 1, 0, 0, '旧任务', '2026-12-06 01:00:00', '2026-12-06 01:01:00'),
                ('pj_2', ?, ?, 'completed', 'incremental', 1, 1, 0, '最新完成', '2026-12-06 02:00:00', '2026-12-06 02:01:00')
            """,
            (book["id"], stu["id"], book["id"], stu["id"]),
        )
        conn.execute(
            """
            INSERT INTO exams (id, student_id, textbook_id, title, exam_type, chapter_ids_json, total_score, duration_minutes, qr_mode, share_token, created_at)
            VALUES ('ex_hist_1', ?, ?, '历史物理卷', 'unit', ?, 100, 45, 'lan_web', 'tok_h1', '2026-12-06 03:00:00')
            """,
            (stu["id"], book["id"], f'["{ch_id}"]'),
        )
        conn.execute(
            """
            INSERT INTO exam_questions (id, exam_id, section_title, question_no, question_type, score, difficulty, knowledge_point, stem_md, options_json, answer_md, analysis_md, svg_content, image_path, sort_order)
            VALUES ('q_h1', 'ex_hist_1', '一、选择题', 1, 'single_choice', 100, 'easy', '串联', '如图电路', '[]', 'A', '解析', ?, '', 1)
            """,
            (good_svg,),
        )
        conn.execute(
            """
            INSERT INTO knowledge_guides (id, student_id, textbook_id, chapter_id, title, summary_md, concepts_json, formulas_json, mindmap_mermaid, pitfalls_json, examples_json, mastery_map_json, source_hash)
            VALUES ('kg_h1', ?, ?, ?, '第一章 知识点', '总览', ?, '[]', '', '[]', '[]', '{}', 'h1')
            """,
            (stu["id"], book["id"], ch_id, f'[{{"key":"kp1","title":"串联电阻","detail_md":"电路如图","svg_content":"{good_svg}"}}]'),
        )

    # 2. 试卷与知识点/难点基线自动回填（且幂等）
    bf1 = c.tasks.ensure_baseline_tasks_for_existing_exams()
    assert bf1 == {"exam_backfilled": 1, "figure_backfilled": 1}
    assert c.tasks.ensure_baseline_tasks_for_existing_exams() == {"exam_backfilled": 0, "figure_backfilled": 0}
    bgf1 = c.tasks.ensure_baseline_tasks_for_existing_guides()
    assert bgf1 == {"knowledge_backfilled": 1, "breakthrough_backfilled": 0}
    assert c.tasks.ensure_baseline_tasks_for_existing_guides() == {"knowledge_backfilled": 0, "breakthrough_backfilled": 0}

    # 3. 试卷与讲义详情均自动携带持久化的 latest_figure_report
    ex_detail = c.exams.get_exam("ex_hist_1")
    assert ex_detail["latest_figure_report"] is not None
    assert ex_detail["latest_figure_report"]["checked_count"] == 1
    assert ex_detail["latest_figure_report"]["passed_count"] == 1
    kg_detail = c.knowledge.get_guide_by_id("kg_h1")
    assert kg_detail["latest_figure_report"] is not None
    assert kg_detail["latest_figure_report"]["checked_count"] == 1

    # 4. 追加一条新插图修复记录 + 一条运行中记录测试中断标注与历史分组
    c.tasks.record_completed_run(
        category="figure_repair",
        entity_type="exam",
        entity_id="ex_hist_1",
        entity_title="历史物理卷",
        textbook_id=book["id"],
        student_id=stu["id"],
        trigger_reason="manual_repair",
        summary="二次检测完成",
        report={"checked_count": 1, "passed_count": 1, "repaired_count": 0, "filled_count": 0, "fixed_count": 0, "remaining_issue_count": 0, "items": []},
    )
    stale_id = c.tasks.start_run(
        category="exam_generate",
        entity_type="exam",
        entity_id="ex_stale",
        entity_title="中断中的试卷",
        textbook_id=book["id"],
        student_id=stu["id"],
    )
    assert c.tasks.mark_stale_runs_interrupted() == 1
    assert c.tasks.get_run(stale_id)["status"] == "interrupted"

    # 5. 双维度聚合：书本 1 本（含最新 pj_2 + 历史 pj_1 + 融入本书的知识点插图报告）；试卷 2 份（含 1 份中断 + ex_hist_1 融入插图最新与 1 条只读历史）
    ov = c.tasks.get_two_dimension_overview()
    assert len(ov["bookshelf_groups"]) == 1
    bk_g = ov["bookshelf_groups"][0]
    assert bk_g["latest"]["id"] == "pj_2"
    assert bk_g["history_count"] == 1
    assert bk_g["figure_summary"]["knowledge_figures"] == 1
    assert len(bk_g["figure_guides"]) == 1
    assert bk_g["figure_guides"][0]["entity_id"] == "kg_h1"

    assert len(ov["exam_groups"]) == 2
    assert ov["runtime"]["exams_problem"] == 1
    ex_g = next(g for g in ov["exam_groups"] if g["entity_id"] == "ex_hist_1")
    assert ex_g["figure_latest"]["summary"] == "二次检测完成"
    assert ex_g["figure_history_count"] == 1

    # 6. 清理只读历史：始终保留每个实体的最新一条
    cleared = c.tasks.clear_history_runs(category="all")
    assert cleared["deleted_pipeline_jobs"] == 1
    assert cleared["deleted_task_runs"] == 1
    ov_after = c.tasks.get_two_dimension_overview()
    assert len(ov_after["bookshelf_groups"]) == 1 and ov_after["bookshelf_groups"][0]["history_count"] == 0
    ex_g2 = next(g for g in ov_after["exam_groups"] if g["entity_id"] == "ex_hist_1")
    assert ex_g2["figure_history_count"] == 0 and ex_g2["figure_latest"] is not None


def test_regenerate_diff_only_strict_svg_counts_and_grade_filter(tmp_path: Path) -> None:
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
    stu_g9 = c.students.create_student(name="九年级同学", grade="九年级")
    stu_g1 = c.students.create_student(name="一年级同学", grade="一年级")

    pdf9 = _make_pdf(["第十七章 欧姆定律 电流与电压电阻的关系 " * 15], toc=[[1, "第十七章 欧姆定律", 1]])
    book9 = asyncio.run(c.textbooks.ingest_pdf_bytes(pdf9, title="物理九年级全一册", grade="九年级", subject="物理"))
    ch9 = book9["chapters"][0]["id"]

    pdf1 = _make_pdf(["第一单元 5以内数的认识和加减法 " * 15], toc=[[1, "第一单元 5以内数", 1]])
    book1 = asyncio.run(c.textbooks.ingest_pdf_bytes(pdf1, title="数学一年级上册", grade="一年级", subject="数学"))
    ch1 = book1["chapters"][0]["id"]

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

    # 1. 预置知识点梳理与难点提高：包含 1 条有图项 + 1 条纯文字含「如图所示」但无图项 + 1 条正文误嵌 <svg>
    import json as _json

    with c.db.connect() as conn:
        conn.execute(
            """
            INSERT INTO knowledge_guides (id, student_id, textbook_id, chapter_id, title, summary_md, concepts_json, formulas_json, mindmap_mermaid, pitfalls_json, examples_json, mastery_map_json, source_hash)
            VALUES ('kg_diff', ?, ?, ?, '欧姆定律 · 知识点梳理', '旧总览', ?, '[]', 'graph TD;A-->B', '[]', ?, ?, 'same_hash')
            """,
            (
                stu_g9["id"],
                book9["id"],
                ch9,
                _json.dumps(
                    [
                        {"key": "kp_keep", "title": "欧姆定律内容", "detail_md": "如图所示串联电路", "svg_content": good_svg},
                        {"key": "kp_drop", "title": "旧冗余概念", "detail_md": "如图所示但没有配图", "svg_content": ""},
                    ],
                    ensure_ascii=False,
                ),
                _json.dumps(
                    [{"title": "例1", "problem_md": "看图回答问题（无图）", "solution_md": "略", "svg_content": ""}],
                    ensure_ascii=False,
                ),
                _json.dumps({"kp_keep": "mastered", "kp_drop": "familiar"}, ensure_ascii=False),
            ),
        )
        conn.execute(
            """
            INSERT INTO breakthrough_guides (id, student_id, textbook_id, chapter_id, title, targeted_weak_points, models_json, methods_json, traps_json, multi_solutions_json, practices_json, source_hash)
            VALUES ('bg_diff', ?, ?, ?, '欧姆定律 · 难点提高', 0, ?, ?, '[]', ?, ?, 'same_hash')
            """,
            (
                stu_g9["id"],
                book9["id"],
                ch9,
                _json.dumps(
                    [
                        {"title": "模型保留", "knowledge_point": "欧姆定律", "pattern_md": "如图所示", "key_idea_md": "核心", "svg_content": ""},
                        {"title": "模型待删", "knowledge_point": "冗余", "pattern_md": "冗余", "key_idea_md": "冗余", "svg_content": ""},
                    ],
                    ensure_ascii=False,
                ),
                _json.dumps([{"title": "通法1", "steps_md": "步骤"}], ensure_ascii=False),
                _json.dumps(
                    [{"title": "母题1", "problem_md": f"看图求解 {good_svg}", "solutions": [], "svg_content": ""}],
                    ensure_ascii=False,
                ),
                _json.dumps(
                    [
                        {"id": "bp_keep", "difficulty": "medium", "knowledge_point": "欧姆定律", "stem_md": "如图电路", "options": [], "answer_md": "A", "analysis_md": "解", "svg_content": good_svg},
                        {"id": "bp_text_only", "difficulty": "easy", "knowledge_point": "欧姆定律", "stem_md": "如图所示某同学测电阻（无SVG）", "options": [], "answer_md": "B", "analysis_md": "解", "svg_content": ""},
                    ],
                    ensure_ascii=False,
                ),
            ),
        )
        # 写入一条旧版带「尚未配图」杂项的 baseline_audit 记录 + 两个年级的试卷与书本任务
        conn.execute(
            """
            INSERT INTO task_runs (id, category, entity_type, entity_id, entity_title, textbook_id, student_id, trigger_reason, status, summary, error_message, payload_json, report_json)
            VALUES ('tr_legacy_bg', 'figure_repair', 'breakthrough_guide', 'bg_diff', '欧姆定律 · 难点提高', ?, ?, 'baseline_audit', 'completed', '旧基线', '', '{}', ?)
            """,
            (
                book9["id"],
                stu_g9["id"],
                _json.dumps(
                    {
                        "checked_count": 4,
                        "passed_count": 1,
                        "remaining_issue_count": 3,
                        "items": [
                            {"id": "m1", "section": "models", "index": 0, "label": "重难点模型 1", "status": "needs_attention", "issues": "正文引用了插图但尚未配图"},
                            {"id": "bp_keep", "section": "practices", "index": 0, "label": "变式题 1", "status": "passed", "issues": "正常"},
                        ],
                    },
                    ensure_ascii=False,
                ),
            ),
        )
        conn.execute(
            """
            INSERT INTO textbook_pipeline_jobs (id, textbook_id, student_id, status, mode, total_units, completed_units, failed_units, current_step)
            VALUES
                ('pj_g9', ?, ?, 'completed', 'incremental', 1, 1, 0, '完成'),
                ('pj_g1', ?, ?, 'completed', 'incremental', 1, 1, 0, '完成')
            """,
            (book9["id"], stu_g9["id"], book1["id"], stu_g1["id"]),
        )
        conn.execute(
            """
            INSERT INTO exams (id, student_id, textbook_id, title, exam_type, chapter_ids_json, total_score, duration_minutes, qr_mode, share_token)
            VALUES
                ('ex_g9', ?, ?, '九年级物理卷', 'unit', ?, 100, 45, 'lan_web', 'tok_g9'),
                ('ex_g1', ?, ?, '一年级数学卷', 'unit', ?, 100, 45, 'lan_web', 'tok_g1')
            """,
            (stu_g9["id"], book9["id"], f'["{ch9}"]', stu_g1["id"], book1["id"], f'["{ch1}"]'),
        )
        conn.execute(
            """
            INSERT INTO exam_questions (id, exam_id, section_title, question_no, question_type, score, difficulty, knowledge_point, stem_md, options_json, answer_md, analysis_md, svg_content, image_path, sort_order)
            VALUES
                ('q_g9_1', 'ex_g9', '一、选择题', 1, 'single_choice', 50, 'easy', '欧姆定律', '如图电路', '[]', 'A', '解', ?, '', 1),
                ('q_g9_2', 'ex_g9', '一、选择题', 2, 'single_choice', 50, 'easy', '欧姆定律', '如图所示（无SVG）', '[]', 'B', '解', '', '', 2),
                ('q_g1_1', 'ex_g1', '一、计算题', 1, 'fill_blank', 100, 'easy', '加法', '看图写数（无SVG）', '[]', '3', '解', '', '', 1)
            """,
            (good_svg,),
        )

    # 2. 清理正文误嵌 <svg> 并重算基线报告 -> 报告数严格等于实际 SVG 数（bg_diff: 母题1提取出1图 + bp_keep 1图 = 2图，不含任何无图文字项）
    norm = c.tasks.normalize_inline_svgs_and_resync_baselines()
    assert norm["cleaned_guides"] == 1
    assert norm["updated_baselines"] == 1
    bg_clean = c.breakthrough.get_guide_by_id("bg_diff")
    assert "<svg" not in bg_clean["multi_solutions"][0]["problem_md"].lower()
    assert "<svg" in bg_clean["multi_solutions"][0]["svg_content"].lower()
    assert bg_clean["latest_figure_report"]["checked_count"] == 2
    assert bg_clean["latest_figure_report"]["remaining_issue_count"] == 0

    # 试卷详情：仅含 1 张真实 SVG，无图的「如图所示」不再误报 missing_figure
    ex9 = c.exams.get_exam("ex_g9")
    assert ex9["missing_figure_count"] == 0

    # 3. 验证「重新生成」只做增量增删（不重写未改动条目、不丢失原有 SVG 与 mastery_map）
    async def _fake_diff_ai(system_prompt: str, user_prompt: str, **kwargs: Any) -> dict[str, Any]:
        if "remove_concept_keys" in system_prompt:
            return {
                "has_changes": True,
                "summary_md": "",
                "remove_concept_keys": ["kp_drop"],
                "add_concepts": [{"key": "kp_added", "title": "串联分压规律", "detail_md": "新增讲解", "importance": "core", "svg_content": ""}],
                "remove_formula_names": [],
                "add_formulas": [],
                "remove_pitfall_titles": [],
                "add_pitfalls": [],
                "remove_example_titles": [],
                "add_examples": [],
            }
        if "remove_model_titles" in system_prompt:
            return {
                "has_changes": True,
                "remove_model_titles": ["模型待删"],
                "add_models": [{"title": "动态电路分析模型", "knowledge_point": "欧姆定律", "difficulty": "hard", "pattern_md": "识别", "key_idea_md": "思路", "svg_content": ""}],
                "remove_method_titles": [],
                "add_methods": [],
                "remove_trap_titles": [],
                "add_traps": [],
                "remove_multi_titles": [],
                "add_multi_solutions": [],
                "remove_practice_ids": ["bp_text_only"],
                "add_practices": [{"id": "bp_new", "difficulty": "hard", "knowledge_point": "欧姆定律", "stem_md": "新变式题", "options": [], "answer_md": "C", "analysis_md": "解析", "svg_content": ""}],
            }
        raise AssertionError(f"意外调用了全量生成而非增量增删: {system_prompt[:40]}")

    c.ai.complete_json = _fake_diff_ai  # type: ignore[method-assign]

    kg_updated = asyncio.run(c.knowledge.generate_guide(student_id=stu_g9["id"], chapter_id=ch9, force=True))
    assert [x["key"] for x in kg_updated["concepts"]] == ["kp_keep", "kp_added"]
    assert kg_updated["concepts"][0]["svg_content"] == good_svg
    assert kg_updated["mastery_map"] == {"kp_keep": "mastered"}
    assert kg_updated["diff_summary"]["added_count"] == 1
    assert kg_updated["diff_summary"]["removed_count"] == 1

    bg_updated = asyncio.run(c.breakthrough.generate_guide(student_id=stu_g9["id"], chapter_id=ch9, force=True))
    assert [m["title"] for m in bg_updated["models"]] == ["模型保留", "动态电路分析模型"]
    assert [p["id"] for p in bg_updated["practices"]] == ["bp_keep", "bp_new"]
    assert bg_updated["practices"][0]["svg_content"] == good_svg
    assert bg_updated["diff_summary"]["added_count"] == 2
    assert bg_updated["diff_summary"]["removed_count"] == 2

    # 4. 验证任务中心严格按学生年级过滤书本、试卷与统计数字
    ov_g9 = c.tasks.get_two_dimension_overview(student_id=stu_g9["id"])
    assert ov_g9["runtime"]["filter_grade"] == "九年级"
    assert [b["entity_id"] for b in ov_g9["bookshelf_groups"]] == [book9["id"]]
    assert [e["entity_id"] for e in ov_g9["exam_groups"]] == ["ex_g9"]
    assert ov_g9["runtime"]["books_count"] == 1
    assert ov_g9["runtime"]["exams_count"] == 1

    ov_g1 = c.tasks.get_two_dimension_overview(student_id=stu_g1["id"])
    assert ov_g1["runtime"]["filter_grade"] == "一年级"
    assert [b["entity_id"] for b in ov_g1["bookshelf_groups"]] == [book1["id"]]
    assert [e["entity_id"] for e in ov_g1["exam_groups"]] == ["ex_g1"]
    assert ov_g1["runtime"]["books_count"] == 1
    assert ov_g1["runtime"]["exams_count"] == 1
