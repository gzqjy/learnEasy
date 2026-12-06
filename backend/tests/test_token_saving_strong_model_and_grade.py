"""省 Token 引擎（thinkingConfig / 高文本页跳过 VLM / 上下文压缩 / 用量统计）、强推理模型分层路由与按学生年级筛书单元测试。"""

from __future__ import annotations

import asyncio
import copy
import io
from pathlib import Path
from typing import Any

import httpx
import pymupdf
from fastapi.testclient import TestClient

from app.ai.service import AIService
from app.api.container import AppContainer
from app.core.config import ConfigLoader
from app.main import create_app
from app.services.textbook_service import (
    _extract_chapter_pages_sync,
    compact_chapter_md,
    normalize_grade,
)


def _make_config(tmp_path: Path) -> Path:
    cfg = tmp_path / "settings.yaml"
    cfg.write_text(
        f"""
server:
  host: "127.0.0.1"
  port: 8765
paths:
  data_dir: "{tmp_path / 'data'}"
  db_path: "{tmp_path / 'data' / 'test.db'}"
  secrets_path: "{tmp_path / 'data' / 'secrets.json'}"
  uploads_dir: "{tmp_path / 'data' / 'uploads'}"
  exports_dir: "{tmp_path / 'data' / 'exports'}"
  katex_dir: "./backend/app/infra/katex"
parser:
  render_dpi: 115
  min_text_chars_per_page: 80
  max_image_coverage_ratio: 0.55
  sufficient_text_chars_override: 180
""",
        encoding="utf-8",
    )
    return cfg


def _make_pdf_bytes(pages: list[str], *, add_full_bg_image_on_page: int | None = None) -> bytes:
    doc = pymupdf.open()
    for idx, text in enumerate(pages):
        page = doc.new_page(width=595, height=842)
        if add_full_bg_image_on_page == idx:
            # 插入覆盖全页的装饰性背景图，模拟人教版英语/小学彩绘底图
            pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 200, 280), False)
            pix.set_rect(pix.irect, (235, 240, 250))
            page.insert_image(page.rect, stream=pix.tobytes("png"))
        page.insert_textbox(pymupdf.Rect(40, 40, 555, 800), text, fontsize=11)
    buf = io.BytesIO()
    doc.save(buf)
    doc.close()
    return buf.getvalue()


def test_thinking_config_retry_and_usage_metering(tmp_path: Path, monkeypatch: Any) -> None:
    cfg = _make_config(tmp_path)
    container = AppContainer.from_config(cfg)
    container.startup()
    container.ai.save_config(
        {
            "active_text_provider": "vertex_ai",
            "active_vision_provider": "vertex_ai",
            "active_strong_provider": "vertex_ai",
            "providers": [
                {
                    "id": "vertex_ai",
                    "text_model": "gemini-3.5-flash-lite",
                    "vision_model": "gemini-3.5-flash-lite",
                    "strong_model": "gemini-3.8-flash",
                    "api_key": "test-vertex-key-123456",
                    "enabled": True,
                }
            ],
        }
    )

    body = AIService._build_gemini_request_body(
        [{"role": "user", "content": "hi"}],
        temperature=0.2,
        json_mode=True,
        thinking_budget=512,
    )
    assert body["generationConfig"]["thinkingConfig"] == {"thinkingBudget": 512}
    assert body["generationConfig"]["responseMimeType"] == "application/json"

    # 模拟：首次携带 thinkingConfig 返回 HTTP 400 -> 自动剥离 thinkingConfig 无缝重试成功并记录 Token 用量
    captured_bodies: list[dict[str, Any]] = []

    class FakeClient:
        def __init__(self, **kwargs: Any) -> None:
            pass

        async def __aenter__(self) -> "FakeClient":
            return self

        async def __aexit__(self, *args: Any) -> None:
            pass

        async def post(self, url: str, headers: dict[str, str], json: dict[str, Any]) -> httpx.Response:
            captured_bodies.append(copy.deepcopy(json))
            if "thinkingConfig" in (json.get("generationConfig") or {}):
                return httpx.Response(400, text="thinkingConfig not supported for this model")
            return httpx.Response(
                200,
                json={
                    "candidates": [{"content": {"parts": [{"text": "OK_RETRY"}]}}],
                    "usageMetadata": {
                        "promptTokenCount": 120,
                        "candidatesTokenCount": 30,
                        "thoughtsTokenCount": 50,
                        "totalTokenCount": 200,
                    },
                },
            )

    monkeypatch.setattr(httpx, "AsyncClient", FakeClient)

    out = asyncio.run(
        container.ai.complete(
            [{"role": "user", "content": "test"}],
            role="strong",
            thinking_budget=1024,
        )
    )
    assert out == "OK_RETRY"
    assert len(captured_bodies) == 2
    assert captured_bodies[0]["generationConfig"]["thinkingConfig"] == {"thinkingBudget": 1024}
    assert "thinkingConfig" not in captured_bodies[1]["generationConfig"]

    usage = container.ai.get_usage_stats()
    assert usage["today"]["calls"] == 1
    assert usage["today"]["prompt_tokens"] == 120
    assert usage["today"]["output_tokens"] == 30
    assert usage["today"]["thought_tokens"] == 50
    assert usage["today"]["total_tokens"] == 200
    assert usage["by_model"][0]["key"] == "vertex_ai:gemini-3.8-flash"

    reset_res = container.ai.reset_usage_stats()
    assert reset_res["total"]["total_tokens"] == 0
    assert reset_res["today"]["calls"] == 0


def test_strong_model_tier_routing_and_service_roles(tmp_path: Path) -> None:
    cfg = _make_config(tmp_path)
    container = AppContainer.from_config(cfg)
    container.startup()
    container.ai.save_config(
        {
            "active_text_provider": "vertex_ai",
            "active_vision_provider": "vertex_ai",
            "active_strong_provider": "vertex_ai",
            "providers": [
                {
                    "id": "vertex_ai",
                    "text_model": "gemini-3.5-flash-lite",
                    "vision_model": "gemini-3.5-flash-lite",
                    "strong_model": "gemini-4-hydrogen",
                    "api_key": "test-vertex-key-999999",
                    "enabled": True,
                }
            ],
        }
    )

    assert container.ai._resolve_provider_runtime("vertex_ai", role="text")["model"] == "gemini-3.5-flash-lite"
    assert container.ai._resolve_provider_runtime("vertex_ai", role="vision")["model"] == "gemini-3.5-flash-lite"
    assert container.ai._resolve_provider_runtime("vertex_ai", role="strong")["model"] == "gemini-4-hydrogen"
    assert container.ai._resolve_provider_runtime("vertex_ai", role="strong_vision")["model"] == "gemini-4-hydrogen"

    # 验证 complete_json 在附带图片时仍保留 strong_vision 角色而非降级成 vision
    seen_calls: list[dict[str, Any]] = []

    async def fake_complete(messages: list[dict[str, Any]], **kwargs: Any) -> str:
        seen_calls.append(kwargs)
        return '{"ok": true}'

    container.ai.complete = fake_complete  # type: ignore[method-assign]
    asyncio.run(
        container.ai.complete_json(
            "sys",
            "user",
            role="strong_vision",
            images=[(b"\xff\xd8\xff\xe0test", "image/jpeg")],
            thinking_budget=1024,
        )
    )
    assert seen_calls[-1]["role"] == "strong_vision"
    assert seen_calls[-1]["thinking_budget"] == 1024

    # 验证各业务服务实际传入的角色与 thinking_budget
    service_calls: list[dict[str, Any]] = []

    async def fake_complete_json(system_prompt: str, user_prompt: str, **kwargs: Any) -> dict[str, Any]:
        service_calls.append({"len": len(user_prompt), **kwargs})
        if "practices" in system_prompt or "高频重难点模型" in system_prompt:
            return {"models": [], "methods": [], "traps": [], "multi_solutions": [], "practices": []}
        if "试卷" in system_prompt and "questions" in system_prompt:
            return {
                "title": "测试卷",
                "duration_minutes": 45,
                "questions": [
                    {
                        "section_title": "一、选择题",
                        "question_no": 1,
                        "question_type": "single_choice",
                        "score": 100,
                        "difficulty": "medium",
                        "knowledge_point": "一次函数",
                        "stem_md": "1+1=?",
                        "options": ["A. 1", "B. 2"],
                        "answer_md": "B",
                        "analysis_md": "1+1=2",
                    }
                ],
            }
        if "对照" in system_prompt or "核对" in system_prompt:
            return {"summary": "OK", "items": [{"question_no": 1, "student_answer_md": "B", "is_correct": True}]}
        if "variation_note" in system_prompt or "变式" in system_prompt:
            return {"knowledge_point": "一次函数", "variation_note": "换数", "stem_md": "2+2=?", "answer_md": "4", "analysis_md": "4"}
        if "methods" in system_prompt:
            return {"recognized_stem_md": "x+1=2", "knowledge_point": "方程", "answer_md": "1", "analysis_md": "x=1", "methods": []}
        return {"summary_md": "ok", "concepts": [], "formulas": [], "mindmap_mermaid": "", "pitfalls": [], "examples": []}

    container.ai.complete_json = fake_complete_json  # type: ignore[method-assign]
    stu = container.students.ensure_default_student()
    long_text = ("Unit 1 English Lesson Content with plenty of clean words. " * 400).strip()
    pdf_bytes = _make_pdf_bytes([long_text])
    book = asyncio.run(container.textbooks.ingest_pdf_bytes(pdf_bytes, title="测试教材", grade="八年级", subject="英语"))
    ch_id = book["chapters"][0]["id"]

    # 1) 知识点梳理 -> role="text", thinking_budget=512, 且上下文已被压缩 <= 9500 字符
    asyncio.run(container.knowledge.generate_guide(student_id=stu["id"], chapter_id=ch_id))
    assert service_calls[-1]["role"] == "text"
    assert service_calls[-1]["thinking_budget"] == 512
    assert service_calls[-1]["len"] < 9600

    # 2) 难点提高 -> role="strong", thinking_budget=1024
    asyncio.run(container.breakthrough.generate_guide(student_id=stu["id"], chapter_id=ch_id))
    assert service_calls[-1]["role"] == "strong"
    assert service_calls[-1]["thinking_budget"] == 1024

    # 3) 智能组卷 -> role="strong", thinking_budget=1024
    exam = asyncio.run(container.exams.generate_exam(student_id=stu["id"], textbook_id=book["id"], chapter_ids=[ch_id]))
    assert service_calls[-1]["role"] == "strong"
    assert service_calls[-1]["thinking_budget"] == 1024

    # 4) 试卷拍照核对 -> role="strong_vision", thinking_budget=1024
    asyncio.run(container.exams.photo_check_exam(exam["id"], b"\xff\xd8\xff\xe0fakeimg", "chk.jpg"))
    assert service_calls[-1]["role"] == "strong_vision"
    assert service_calls[-1]["thinking_budget"] == 1024

    # 5) 错题拍照解答 -> role="strong_vision", thinking_budget=1024
    sess = container.photo.create_session(student_id=stu["id"], mode="single")
    container.photo.attach_image(sess["id"], b"\xff\xd8\xff\xe0fakeimg", "q.jpg")
    asyncio.run(container.photo.analyze_session(sess["id"]))
    assert service_calls[-1]["role"] == "strong_vision"
    assert service_calls[-1]["thinking_budget"] == 1024

    # 6) 错题变式题 -> role="strong", thinking_budget=1024
    mis = container.mistakes.add_mistake(student_id=stu["id"], stem_md="x+1=2", correct_answer_md="1")
    asyncio.run(container.mistakes.generate_variant_for_mistake(mis["id"]))
    assert service_calls[-1]["role"] == "strong"
    assert service_calls[-1]["thinking_budget"] == 1024


def test_skip_vlm_on_sufficient_text_and_compact_md(tmp_path: Path) -> None:
    rich_text = "Section A Dialogue: Hello everyone! Today we learn about vacation plans and travel memories. " * 5
    sparse_text = "Fig 1"
    pdf_bytes = _make_pdf_bytes([rich_text, sparse_text], add_full_bg_image_on_page=0)
    pdf_path = tmp_path / "bg_test.pdf"
    pdf_path.write_bytes(pdf_bytes)

    # 第 1 页虽然有 100% 覆盖背景图，但文本层超过 180 字 -> 直接走零 Token 文本提取，跳过 VLM！
    # 第 2 页文本极少 -> 走 VLM
    text_pages, vlm_jobs = _extract_chapter_pages_sync(
        str(pdf_path),
        [1, 2],
        min_text_chars=80,
        max_image_ratio=0.55,
        render_dpi=115,
        sufficient_text_chars_override=180,
    )
    assert 1 in text_pages
    assert [j[0] for j in vlm_jobs] == [2]

    noisy = "仅供个人学习使用，未经授权不得另做他用\n\n\n  第一章   核心概念  \n\n\n12\n\n内容   说明\n" + ("A" * 500)
    compacted = compact_chapter_md(noisy, max_chars=60)
    assert "仅供个人学习使用" not in compacted
    assert "\n12\n" not in compacted
    assert "第一章 核心概念" in compacted
    assert compacted.endswith("...(后文已精简截断)")


def test_grade_normalization_and_grade_filtered_bookshelf(tmp_path: Path) -> None:
    assert normalize_grade("初一") == "七年级"
    assert normalize_grade("7年级") == "七年级"
    assert normalize_grade("初二") == "八年级"
    assert normalize_grade("八年级上册") == "八年级"
    assert normalize_grade("初三") == "九年级"
    assert normalize_grade("1年级") == "一年级"
    assert normalize_grade("小一") == "一年级"
    assert normalize_grade("高一年级") == "高一"

    cfg = _make_config(tmp_path)
    container = AppContainer.from_config(cfg)
    app = create_app(container=container)
    client = TestClient(app)

    pdf_g1 = _make_pdf_bytes(["一年级数学内容 " * 30])
    pdf_g8 = _make_pdf_bytes(["八年级物理内容 " * 30])
    b1 = asyncio.run(container.textbooks.ingest_pdf_bytes(pdf_g1, title="数学一年级上册", grade="一年级", subject="数学"))
    b8 = asyncio.run(container.textbooks.ingest_pdf_bytes(pdf_g8, title="物理八年级上册", grade="八年级", subject="物理"))

    # 不带 grade 返回全部
    all_res = client.get("/api/textbooks").json()["items"]
    assert {x["id"] for x in all_res} == {b1["id"], b8["id"]}

    # 带 grade（支持别名）精确只返回该年级教材
    g1_res = client.get("/api/textbooks", params={"grade": "1年级"}).json()["items"]
    assert [x["id"] for x in g1_res] == [b1["id"]]
    g8_res = client.get("/api/textbooks", params={"grade": "初二"}).json()["items"]
    assert [x["id"] for x in g8_res] == [b8["id"]]

    # 批量生成支持按 grade / textbook_ids 仅入队对应年级书
    batch_res = client.post("/api/textbooks/pipeline/run-all", json={"grade": "一年级"}).json()
    assert batch_res["total_books"] == 1
    assert batch_res["enqueued_count"] == 1
    assert batch_res["jobs"][0]["textbook_id"] == b1["id"]
    asyncio.run(container.pipeline.shutdown())
