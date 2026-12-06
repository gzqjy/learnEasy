"""全闭环单元测试：智慧平台最新教材优先排序、单/多单元自由组卷、试卷拍照对照答案、错题多方法精讲与 FSRS 掌握闭环。"""

from __future__ import annotations

import io
from pathlib import Path
from typing import Any

import pymupdf
from fastapi.testclient import TestClient
from PIL import Image

from app.api.container import AppContainer
from app.core.config import ConfigLoader
from app.main import create_app


def _make_tiny_jpeg() -> bytes:
    img = Image.new("RGB", (240, 120), color=(255, 255, 255))
    buf = io.BytesIO()
    img.save(buf, format="JPEG")
    return buf.getvalue()


def _make_three_unit_pdf() -> bytes:
    doc = pymupdf.open()
    for idx in range(1, 4):
        p = doc.new_page()
        p.insert_text((72, 72), f"Unit {idx}: Grade 1 Math content with examples and exercises. " * 6, fontsize=11)
    doc.set_toc(
        [
            [1, "第一单元 5以内数的认识和加减法", 1],
            [1, "第二单元 6-10的认识和加减法", 2],
            [1, "第三单元 认识立体图形", 3],
        ]
    )
    buf = io.BytesIO()
    doc.save(buf)
    doc.close()
    return buf.getvalue()


def test_full_exam_photo_check_multimethod_and_fsrs_loop(tmp_path: Path) -> None:
    cfg = tmp_path / "settings.yaml"
    cfg.write_text(
        f"""
paths:
  data_dir: "{tmp_path / 'data'}"
  db_path: "{tmp_path / 'data' / 'loop.db'}"
  secrets_path: "{tmp_path / 'data' / 'secrets.json'}"
  uploads_dir: "{tmp_path / 'data' / 'uploads'}"
  exports_dir: "{tmp_path / 'data' / 'exports'}"
  katex_dir: "{Path(__file__).resolve().parents[1] / 'app' / 'infra' / 'katex'}"
""",
        encoding="utf-8",
    )
    container = AppContainer(ConfigLoader(config_path=cfg))

    async def fake_complete_json(system_prompt: str, user_prompt: str, **kwargs: Any) -> dict[str, Any]:
        if "命题与审校" in system_prompt:
            return {
                "title": "",
                "duration_minutes": 45,
                "questions": [
                    {
                        "section_title": "一、选择题",
                        "question_no": 1,
                        "question_type": "single_choice",
                        "score": 50,
                        "difficulty": "easy",
                        "knowledge_point": "5以内加法",
                        "stem_md": "$2 + 3 = ?$",
                        "options": ["A. 4", "B. 5", "C. 6", "D. 3"],
                        "answer_md": "B",
                        "analysis_md": "$2+3=5$",
                        "svg_content": "",
                    },
                    {
                        "section_title": "二、填空题",
                        "question_no": 2,
                        "question_type": "short_answer",
                        "score": 50,
                        "difficulty": "medium",
                        "knowledge_point": "排队计数",
                        "stem_md": "从左数第 2，从右数第 4，一共有几只小鸟？",
                        "options": [],
                        "answer_md": "5",
                        "analysis_md": "$2 + 4 - 1 = 5$",
                        "svg_content": "",
                    },
                ],
            }
        if "阅卷与错因诊断" in system_prompt:
            return {
                "summary": "共核对 2 题，答对 1 题，答错 1 题（第 2 题重复计数）。",
                "checked_count": 2,
                "correct_count": 1,
                "wrong_count": 1,
                "items": [
                    {"question_no": 1, "matched_status": "checked", "student_answer_md": "B", "is_correct": True, "error_reason": "", "comment_md": "正确"},
                    {"question_no": 2, "matched_status": "checked", "student_answer_md": "6", "is_correct": False, "error_reason": "概念不清", "comment_md": "多算了重复的小鸟本身，应减 1 得 5"},
                ],
            }
        if "一对一辅导" in system_prompt:
            return {
                "recognized_stem_md": "从左数第 2，从右数第 4，一共有几只小鸟？",
                "student_mistake_md": "直接算了 2+4=6，把主角数了两次。",
                "subject": "数学",
                "knowledge_point": "排队计数",
                "difficulty": "medium",
                "hints": ["先画出小黄鸟的位置", "看看小黄鸟是不是被左右各数了一遍？"],
                "answer_md": "5 只",
                "analysis_md": "因为小黄鸟被重复数了两次，所以总数是 $2 + 4 - 1 = 5$。",
                "methods": [
                    {"method_name": "方法一：画图直观法", "suitable_for": "低年级最易理解", "steps_md": "画圈：○ ● ○ ○ ○，数一数共 5 只。"},
                    {"method_name": "方法二：去重列式法", "suitable_for": "快速心算通用", "steps_md": "左数 2 + 右数 4 - 重复 1 = 5（只）。"},
                ],
                "key_takeaway_md": "两头都数到自己，记得减 1 去重复！",
            }
        if "防“背答案”变式" in system_prompt:
            return {
                "knowledge_point": "排队计数",
                "variation_note": "更换左右序数检验去重思维",
                "stem_md": "小朋友排队，从前往后数小明排第 3，从后往前数排第 4，一共有几个小朋友？",
                "options": ["A. 5", "B. 6", "C. 7", "D. 8"],
                "answer_md": "B",
                "analysis_md": "$3 + 4 - 1 = 6$",
                "svg_content": "",
            }
        return {}

    container.ai.complete_json = fake_complete_json  # type: ignore[method-assign]
    client = TestClient(create_app(container=container))
    client.put("/api/textbooks/pipeline/config", json={"auto_pipeline_enabled": False})

    # 1) 验证智慧教育平台最新修订版教材优先排序
    with container.db.connect() as conn:
        conn.executemany(
            """
            INSERT INTO platform_catalog_cache (content_id, title, stage, grade, term, subject, publisher, tag_paths_json, preview_url, download_meta_json)
            VALUES (?, ?, 'primary', '一年级', '上册', '数学', '人教版', '["小学","数学","人教版"]', '', '{}')
            """,
            [
                ("old_01", "义务教育教科书·数学一年级上册"),
                ("new_01", "（根据2022年版课程标准修订）义务教育教科书·数学一年级上册"),
            ],
        )
    sres = client.get("/api/textbooks/zxx/search?grade=一年级&subject=数学&publisher=人教版").json()
    assert sres["items"][0]["content_id"] == "new_01"

    # 2) 上传教材并测试「单单元组卷」与「多单元合并组卷」
    tb = client.post(
        "/api/textbooks/upload",
        files={"file": ("g1.pdf", _make_three_unit_pdf(), "application/pdf")},
        data={"title": "数学一年级上册", "stage": "primary", "grade": "一年级", "subject": "数学"},
    ).json()
    unit_ids = [c["id"] for c in tb["chapters"] if c["level"] == "unit"]
    assert len(unit_ids) == 3

    stu_id = client.get("/api/students").json()["items"][0]["id"]
    single_exam = client.post(
        "/api/exams/generate",
        json={"student_id": stu_id, "textbook_id": tb["id"], "chapter_ids": [unit_ids[0]], "question_count": 6},
    ).json()["exam"]
    assert "第一单元" in single_exam["title"]

    multi_exam = client.post(
        "/api/exams/generate",
        json={"student_id": stu_id, "textbook_id": tb["id"], "chapter_ids": [unit_ids[0], unit_ids[1]], "question_count": 8},
    ).json()["exam"]
    assert "2 个单元" in multi_exam["title"] or len(multi_exam["chapter_ids"]) == 2
    assert len(multi_exam["questions"]) == 2

    # 3) 测试「组卷试题拍照对照答案」并一键同步标错入错题本
    chk = client.post(
        f"/api/exams/{multi_exam['id']}/photo-check",
        files={"file": ("paper.jpg", _make_tiny_jpeg(), "image/jpeg")},
        data={"auto_mark_wrong": "false"},
    )
    assert chk.status_code == 200
    chk_body = chk.json()
    assert chk_body["checked_count"] == 2
    assert chk_body["correct_count"] == 1
    assert chk_body["wrong_count"] == 1

    wrong_item = [x for x in chk_body["items"] if not x["is_correct"]][0]
    bw = client.post(
        f"/api/exams/{multi_exam['id']}/batch-wrong",
        json={"items": [{"question_id": wrong_item["question_id"], "student_answer_md": "6", "error_reason": "概念不清"}]},
    ).json()
    assert bw["marked_count"] == 1
    assert any(q["is_marked_wrong"] for q in bw["exam"]["questions"])

    # 4) 测试「错题拍照多方法详细讲解」与收录保留多方法
    ph = client.post("/api/photo/sessions", json={"student_id": stu_id, "textbook_id": tb["id"], "mode": "single"}).json()["session"]
    client.post(f"/api/photo/sessions/{ph['id']}/upload", files={"file": ("q.jpg", _make_tiny_jpeg(), "image/jpeg")})
    analyzed = client.post(f"/api/photo/sessions/{ph['id']}/analyze", json={"mode": "single", "explain_style": "direct"}).json()["session"]
    assert len(analyzed["result"]["methods"]) == 2
    saved = client.post(f"/api/photo/sessions/{ph['id']}/to-mistakes", json={"error_reason": "概念不清"}).json()
    assert saved["count"] == 1
    assert "方法一：画图直观法" in saved["mistakes"][0]["analysis_md"]
    assert "方法二：去重列式法" in saved["mistakes"][0]["analysis_md"]

    # 5) 测试错题 FSRS 算法复习 -> 变式验证 -> 晋升已掌握
    mid = saved["mistakes"][0]["id"]
    r1 = client.post(f"/api/mistakes/{mid}/review", json={"rating": 4, "review_mode": "original"}).json()["mistake"]
    r2 = client.post(f"/api/mistakes/{mid}/review", json={"rating": 4, "review_mode": "original"}).json()["mistake"]
    assert r2["state"] == "variant_check"
    var = client.post(f"/api/mistakes/{mid}/variant", json={"force": False}).json()["variant"]
    assert var["answer_md"] == "B"
    r3 = client.post(f"/api/mistakes/{mid}/review", json={"rating": 4, "review_mode": "variant"}).json()["mistake"]
    assert r3["state"] == "mastered"
