"""JSON 容错修复（SVG 未转义双引号 + 截断挽救 + 自动重试）、教材更新知识点增删差异同步与组卷一键补跑回归测试。"""

from __future__ import annotations

import asyncio
import io
from pathlib import Path
from typing import Any

import pymupdf
from fastapi.testclient import TestClient

from app.api.container import AppContainer
from app.core.json_repair import parse_structured_json
from app.main import create_app


def _make_cfg(tmp_path: Path) -> Path:
    cfg = tmp_path / "settings.yaml"
    cfg.write_text(
        f"""
paths:
  data_dir: "{tmp_path / 'data'}"
  db_path: "{tmp_path / 'data' / 'diff.db'}"
  secrets_path: "{tmp_path / 'data' / 'secrets.json'}"
  uploads_dir: "{tmp_path / 'data' / 'uploads'}"
  exports_dir: "{tmp_path / 'data' / 'exports'}"
  katex_dir: "./backend/app/infra/katex"
""",
        encoding="utf-8",
    )
    return cfg


def _make_book_pdf(pages: list[str], toc: list[list[Any]]) -> bytes:
    doc = pymupdf.open()
    for text in pages:
        p = doc.new_page(width=595, height=842)
        p.insert_textbox(pymupdf.Rect(40, 40, 555, 800), text, fontsize=11)
    doc.set_toc(toc)
    buf = io.BytesIO()
    doc.save(buf)
    doc.close()
    return buf.getvalue()


def test_json_repair_unescaped_svg_quotes_and_truncated_salvage(tmp_path: Path) -> None:
    # 1) SVG 内含未转义 ASCII 双引号 -> 二次引号修复应成功解析
    broken_svg_json = (
        '{\n'
        '  "title": "物理九年级综合测验",\n'
        '  "duration_minutes": 60,\n'
        '  "questions": [\n'
        '    {\n'
        '      "question_no": 1,\n'
        '      "stem_md": "某同学说"串联电路电流处处相等"，是否正确？",\n'
        '      "svg_content": "<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 320 200"><line x1="10" y1="10" x2="100" y2="10"/></svg>"\n'
        '    }\n'
        '  ]\n'
        '}'
    )
    parsed = parse_structured_json(broken_svg_json)
    assert isinstance(parsed, dict)
    assert parsed["title"] == "物理九年级综合测验"
    assert "<svg" in parsed["questions"][0]["svg_content"]

    # 2) 超长输出在第 2 题中途截断 -> allow_truncated=True 应精准挽救第 1 道完整题目
    truncated = (
        '{\n'
        '  "title": "物理综合卷",\n'
        '  "duration_minutes": 60,\n'
        '  "questions": [\n'
        '    {"question_no": 1, "stem_md": "比热容公式是什么？", "answer_md": "Q=cmΔt"},\n'
        '    {"question_no": 2, "stem_md": "欧姆定律的表达式为'
    )
    salvaged = parse_structured_json(truncated, allow_truncated=True)
    assert isinstance(salvaged, dict)
    assert len(salvaged["questions"]) == 1
    assert salvaged["questions"][0]["question_no"] == 1

    # 3) complete_json 首次返回截断 JSON 时自动重试 1 次并成功
    cfg = _make_cfg(tmp_path)
    c = AppContainer.from_config(cfg)
    c.startup()
    calls = {"n": 0}

    async def flaky_complete(messages: list[dict[str, Any]], **kwargs: Any) -> str:
        calls["n"] += 1
        if calls["n"] == 1:
            return truncated
        return '{"title": "完整卷", "questions": [{"question_no": 1}, {"question_no": 2}]}'

    c.ai.complete = flaky_complete  # type: ignore[method-assign]
    out = asyncio.run(c.ai.complete_json("sys", "user", role="strong"))
    assert calls["n"] == 2
    assert len(out["questions"]) == 2


def test_textbook_update_diff_sync_adds_new_and_deletes_removed_kps(tmp_path: Path) -> None:
    cfg = _make_cfg(tmp_path)
    c = AppContainer.from_config(cfg)
    c.pipeline._pace_seconds = 0.0
    c.startup()
    stu = c.students.ensure_default_student()

    # 初版教材：第 1 章（保持不变） + 第 2 章（后续将更新：删掉旧知识点、新增新知识点）
    pdf_v1 = _make_book_pdf(
        [
            "Chapter 1 Heat and Temperature: Basic concepts of heat transfer and specific heat capacity. " * 4,
            "Chapter 2 Old Circuit Topic: Old removed concept alpha and kept concept beta for physics study. " * 4,
        ],
        [[1, "第一章 内能", 1], [1, "第二章 电路基础", 2]],
    )
    book = asyncio.run(c.textbooks.ingest_pdf_bytes(pdf_v1, title="九年级物理", grade="九年级", subject="物理"))
    ch1, ch2 = book["chapters"][0], book["chapters"][1]

    ai_log: list[tuple[str, str]] = []

    async def fake_complete_json(system_prompt: str, user_prompt: str, **kwargs: Any) -> dict[str, Any]:
        if "修订更新" in system_prompt and "remove_concept_keys" in system_prompt:
            ai_log.append(("kg_diff", user_prompt[:40]))
            return {
                "has_changes": True,
                "summary_md": "新版电路总览",
                "remove_concept_keys": ["kp_old_removed"],
                "add_concepts": [
                    {"key": "kp_new_1", "title": "新增知识点：串并联电压规律", "detail_md": "新内容", "importance": "core"}
                ],
                "remove_formula_names": ["旧公式"],
                "add_formulas": [{"name": "新欧姆公式", "formula_md": "$I=U/R$", "usage_md": "计算电流"}],
                "remove_pitfall_titles": [],
                "add_pitfalls": [],
                "add_examples": [],
            }
        if "修订更新" in system_prompt and "remove_model_titles" in system_prompt:
            ai_log.append(("bt_diff", user_prompt[:40]))
            return {
                "has_changes": True,
                "remove_model_titles": ["旧模型"],
                "add_models": [{"title": "新电路故障模型", "difficulty": "hard", "knowledge_point": "电路", "pattern_md": "p", "key_idea_md": "k"}],
                "remove_trap_titles": [],
                "add_traps": [],
                "remove_practice_ids": [],
                "add_practices": [],
            }
        if "知识点梳理" in system_prompt:
            ai_log.append(("kg_gen", user_prompt[:40]))
            return {
                "summary_md": "初版总览",
                "concepts": [
                    {"key": "kp_keep", "title": "保留知识点", "detail_md": "保留"},
                    {"key": "kp_old_removed", "title": "旧知识点待删", "detail_md": "旧"},
                ],
                "formulas": [{"name": "旧公式", "formula_md": "$A=B$", "usage_md": "旧"}],
                "mindmap_mermaid": "",
                "pitfalls": [],
                "examples": [],
            }
        ai_log.append(("bt_gen", user_prompt[:40]))
        return {
            "models": [{"title": "旧模型", "difficulty": "medium", "knowledge_point": "电路", "pattern_md": "p", "key_idea_md": "k"}],
            "methods": [],
            "traps": [],
            "multi_solutions": [],
            "practices": [],
        }

    c.ai.complete_json = fake_complete_json  # type: ignore[method-assign]

    # 首次生成 ch1 与 ch2
    for ch in (ch1, ch2):
        asyncio.run(c.knowledge.generate_guide(student_id=stu["id"], chapter_id=ch["id"]))
        asyncio.run(c.breakthrough.generate_guide(student_id=stu["id"], chapter_id=ch["id"]))

    # 学生已掌握 kp_keep，也标了待删的 kp_old_removed
    kg2_before = c.knowledge.get_guide(stu["id"], ch2["id"])
    assert kg2_before is not None
    c.knowledge.update_concept_mastery(kg2_before["id"], "kp_keep", "mastered")
    c.knowledge.update_concept_mastery(kg2_before["id"], "kp_old_removed", "familiar")
    ai_log.clear()

    # 上传新版教材 PDF：第 1 页完全未变，第 2 页内容更新
    pdf_v2 = _make_book_pdf(
        [
            "Chapter 1 Heat and Temperature: Basic concepts of heat transfer and specific heat capacity. " * 4,
            "Chapter 2 Updated Circuit Topic: New series and parallel voltage law added; old alpha removed. " * 4,
        ],
        [[1, "第一章 内能", 1], [1, "第二章 电路基础", 2]],
    )
    updated = asyncio.run(c.textbooks.update_textbook_pdf(book["id"], pdf_v2))
    assert updated["book_updated"] is True
    assert updated["changed_pages"] == 1

    # 对 ch1 执行差异同步 -> 原文指纹一致，0 AI 调用！
    asyncio.run(c.knowledge.sync_guide_diff(student_id=stu["id"], chapter_id=ch1["id"]))
    asyncio.run(c.breakthrough.sync_guide_diff(student_id=stu["id"], chapter_id=ch1["id"]))
    assert ai_log == []

    # 对 ch2 执行差异同步 -> 增补新增知识点、删除旧知识点、保留原掌握度！
    kg2_after = asyncio.run(c.knowledge.sync_guide_diff(student_id=stu["id"], chapter_id=ch2["id"]))
    bt2_after = asyncio.run(c.breakthrough.sync_guide_diff(student_id=stu["id"], chapter_id=ch2["id"]))
    assert [x[0] for x in ai_log] == ["kg_diff", "bt_diff"]

    kp_keys = [x["key"] for x in kg2_after["concepts"]]
    assert "kp_keep" in kp_keys
    assert "kp_old_removed" not in kp_keys
    assert "kp_new_1" in kp_keys
    assert kg2_after["mastery_map"].get("kp_keep") == "mastered"
    assert "kp_old_removed" not in kg2_after["mastery_map"]
    assert [f["name"] for f in kg2_after["formulas"]] == ["新欧姆公式"]
    assert [m["title"] for m in bt2_after["models"]] == ["新电路故障模型"]


def test_exam_backfill_only_generates_missing_units(tmp_path: Path) -> None:
    cfg = _make_cfg(tmp_path)
    c = AppContainer.from_config(cfg)
    app = create_app(container=c)
    client = TestClient(app)

    pdf = _make_book_pdf(
        ["Unit 1 physics energy content for exam test. " * 8, "Unit 2 physics electricity content for exam test. " * 8],
        [[1, "第十三章 内能", 1], [1, "第十四章 内能的利用", 2]],
    )
    book = asyncio.run(c.textbooks.ingest_pdf_bytes(pdf, title="物理九年级", grade="九年级", subject="物理"))
    u1, u2 = book["chapters"][0], book["chapters"][1]
    stu = c.students.ensure_default_student()

    gen_calls: list[str] = []

    async def fake_exam_ai(system_prompt: str, user_prompt: str, **kwargs: Any) -> dict[str, Any]:
        gen_calls.append(user_prompt[:50])
        return {
            "title": "自动单元卷",
            "duration_minutes": 45,
            "questions": [
                {
                    "section_title": "一、选择题",
                    "question_no": 1,
                    "question_type": "single_choice",
                    "score": 100,
                    "difficulty": "medium",
                    "knowledge_point": "内能",
                    "stem_md": "测试题",
                    "options": ["A. 1", "B. 2"],
                    "answer_md": "A",
                    "analysis_md": "解析",
                }
            ],
        }

    c.ai.complete_json = fake_exam_ai  # type: ignore[method-assign]

    # 先手动出第 1 单元卷
    r1 = client.post(
        "/api/exams/generate",
        json={"student_id": stu["id"], "textbook_id": book["id"], "chapter_ids": [u1["id"]]},
    )
    assert r1.status_code == 200
    assert len(gen_calls) == 1

    # 点「一键补跑未出卷单元」 -> 只补跑第 2 单元，跳过第 1 单元！
    r2 = client.post(
        "/api/exams/backfill",
        json={"student_id": stu["id"], "textbook_id": book["id"], "question_count": 6},
    )
    assert r2.status_code == 200
    body = r2.json()
    assert body["total_units"] == 2
    assert body["existing_count"] == 1
    assert body["created_count"] == 1
    assert body["failed_count"] == 0
    assert len(gen_calls) == 2

    # 再次点一键补跑 -> 全部已有，0 消耗跳过
    r3 = client.post(
        "/api/exams/backfill",
        json={"student_id": stu["id"], "textbook_id": book["id"]},
    )
    assert r3.status_code == 200
    assert r3.json()["created_count"] == 0
    assert len(gen_calls) == 2
