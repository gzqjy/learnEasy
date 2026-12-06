"""第二阶段测试：确定性参数化学科插图引擎（8 类全通过质量审查）、一键离线模式切换与教材 SFT/LoRA 微调包自动蒸馏导出。"""

from __future__ import annotations

import asyncio
import json
import zipfile
from pathlib import Path
from typing import Any

import pymupdf as fitz

from app.api.container import AppContainer
from app.core.config import ConfigLoader
from app.infra.parametric_diagrams import SUPPORTED_DIAGRAM_TYPES, render_parametric_diagram
from app.infra.svg_sanitizer import audit_svg_quality, render_svg_to_png_bytes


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


def test_parametric_diagram_engine_all_8_types_clean_and_renderable() -> None:
    specs: list[tuple[dict[str, Any], str]] = [
        ({"diagram_type": "meter_dial", "meter": "ammeter", "range": "0-0.6A", "reading": 0.24}, "电流表读数为 0.24A"),
        ({"diagram_type": "meter_dial", "meter": "voltmeter", "range": "0-3V", "reading": 2.4}, "电压表读数为 2.4V"),
        ({"diagram_type": "series_circuit", "components": [{"kind": "resistor", "label": "R1"}, {"kind": "rheostat", "label": "R2"}], "ammeter": True, "voltmeter_across": 0}, "串联电路"),
        ({"diagram_type": "parallel_circuit", "branch1": {"kind": "resistor", "label": "R1", "ammeter": "A1"}, "branch2": {"kind": "bulb", "label": "L2"}}, "并联电路"),
        ({"diagram_type": "household_circuit", "has_socket": True, "has_lamp": True, "has_fuse": True}, "家庭电路插座与开关"),
        ({"diagram_type": "force_diagram", "incline_deg": 25, "label": "m", "forces": ["G", "N", "f"]}, "斜面物体受力分析"),
        ({"diagram_type": "optics_lens", "lens": "convex", "object_u_f": 2.4}, "凸透镜成像光路"),
        ({"diagram_type": "coordinate_plot", "func": "quadratic", "a": 0.5, "b": 0, "c": -2, "label": "y=0.5x^2-2"}, "二次函数图像"),
        ({"diagram_type": "geometry_triangle", "labels": ["A", "B", "C"], "altitude": True}, "三角形 ABC 高线 AD"),
    ]
    seen_types = set()
    for spec, stem in specs:
        seen_types.add(spec["diagram_type"])
        svg = render_parametric_diagram(spec)
        assert svg.startswith("<svg") and svg.endswith("</svg>")
        assert audit_svg_quality(svg, stem) == []
        png = render_svg_to_png_bytes(svg, dpi=96)
        assert png is not None and png.startswith(b"\x89PNG")
    assert seen_types == set(SUPPORTED_DIAGRAM_TYPES)


def test_offline_mode_toggle_and_textbook_sft_distillation_bundle(tmp_path: Path) -> None:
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
    pdf = _make_pdf(["第十七章 欧姆定律：导体中的电流跟导体两端的电压成正比，跟导体的电阻成反比。 " * 12], toc=[[1, "第十七章 欧姆定律", 1]])
    book = asyncio.run(c.textbooks.ingest_pdf_bytes(pdf, title="物理九年级", grade="九年级", subject="物理"))
    ch_id = book["chapters"][0]["id"]
    # 触发离线文字层解析以生成 parsed_pages
    asyncio.run(c.textbooks.get_chapter_content_md(ch_id))

    svg_circuit = render_parametric_diagram({"diagram_type": "series_circuit", "components": [{"kind": "resistor", "label": "R1"}]})
    with c.db.connect() as conn:
        conn.execute(
            """
            INSERT INTO knowledge_guides (id, student_id, textbook_id, chapter_id, title, summary_md, concepts_json, formulas_json, mindmap_mermaid, pitfalls_json, examples_json, mastery_map_json, source_hash)
            VALUES ('kg_off1', ?, ?, ?, '欧姆定律 · 知识点', '总览', ?, '[]', '', '[]', '[]', '{}', 'h1')
            """,
            (stu["id"], book["id"], ch_id, json.dumps([{"key": "k1", "title": "欧姆定律", "detail_md": "I=U/R", "svg_content": svg_circuit}], ensure_ascii=False)),
        )
        conn.execute(
            """
            INSERT INTO breakthrough_guides (id, student_id, textbook_id, chapter_id, title, targeted_weak_points, models_json, methods_json, traps_json, multi_solutions_json, practices_json, source_hash)
            VALUES ('bg_off1', ?, ?, ?, '欧姆定律 · 难点', 0, '[]', '[]', '[]', '[]', ?, 'h1')
            """,
            (stu["id"], book["id"], ch_id, json.dumps([{"id": "p1", "difficulty": "medium", "knowledge_point": "欧姆定律", "stem_md": "求电流", "options": [], "answer_md": "0.5A", "analysis_md": "解", "svg_content": svg_circuit}], ensure_ascii=False)),
        )
        conn.execute(
            """
            INSERT INTO exams (id, student_id, textbook_id, title, exam_type, chapter_ids_json, total_score, duration_minutes, qr_mode, share_token)
            VALUES ('ex_off1', ?, ?, '欧姆定律测验', 'unit', ?, 100, 45, 'lan_web', 'tok_o1')
            """,
            (stu["id"], book["id"], json.dumps([ch_id])),
        )
        conn.execute(
            """
            INSERT INTO exam_questions (id, exam_id, section_title, question_no, question_type, score, difficulty, knowledge_point, stem_md, options_json, answer_md, analysis_md, svg_content, image_path, sort_order)
            VALUES ('q_off1', 'ex_off1', '一、计算题', 1, 'free_response', 100, 'medium', '欧姆定律', '如图所示电路求电流', '[]', '1A', 'I=U/R', ?, '', 1)
            """,
            (svg_circuit,),
        )

    # 1. 测试一键切换 100% 离线模式并切回云端模式（mock detect_ollama 避免测试依赖本机进程）
    async def _fake_detect(base_url: str = "http://127.0.0.1:11434") -> dict[str, Any]:
        return {"available": True, "models": ["learneasy-k12:latest", "qwen2.5vl:7b"], "message": "ok"}

    c.ai.detect_ollama = _fake_detect  # type: ignore[method-assign]
    before_provider = c.ai.get_config_state()["active_text_provider"]
    st_on = asyncio.run(c.offline.toggle_offline_mode(enabled=True))
    assert st_on["offline_mode_active"] is True
    assert st_on["ollama"]["text_model"] == "learneasy-k12:latest"
    assert st_on["ollama"]["vision_model"] == "qwen2.5vl:7b"

    st_off = asyncio.run(c.offline.toggle_offline_mode(enabled=False))
    assert st_off["offline_mode_active"] is False
    assert c.ai.get_config_state()["active_text_provider"] == before_provider

    # 2. 测试教材与已核验内容 SFT 语料自动蒸馏与 LoRA/GGUF 微调压缩包导出
    meta = c.offline.export_training_bundle(grade="九年级", base_model="Qwen/Qwen2.5-7B-Instruct", model_name="learneasy-k12")
    assert meta["total_samples"] == 6  # 1 kg + 1 bg + 1 exam + 3 svg
    assert meta["breakdown"] == {"knowledge": 1, "breakthrough": 1, "exam": 1, "figure": 3}
    zip_path = c.offline.get_latest_zip_path()
    assert zip_path.is_file()
    with zipfile.ZipFile(zip_path) as zf:
        names = set(zf.namelist())
        assert "data/train.jsonl" in names
        assert "data/valid.jsonl" in names
        assert "train_mlx_mac.sh" in names
        assert "train_unsloth_cuda.py" in names
        assert "LearnEasy_Colab_LoRA_Train.ipynb" in names
        assert "Modelfile" in names
        assert "README_OFFLINE_TRAIN.md" in names
        # 校验 Colab Notebook 与 train.jsonl 均为合法 JSON
        nb = json.loads(zf.read("LearnEasy_Colab_LoRA_Train.ipynb").decode("utf-8"))
        assert nb["nbformat"] == 4 and len(nb["cells"]) >= 3
        first_line = zf.read("data/train.jsonl").decode("utf-8").splitlines()[0]
        rec = json.loads(first_line)
        assert len(rec["messages"]) == 3
