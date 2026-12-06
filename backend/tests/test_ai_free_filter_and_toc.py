"""免费 AI 模型过滤、教材视觉目录+页码偏移校准及书架整体批量生成单元测试。"""

from __future__ import annotations

import io
from pathlib import Path
from typing import Any

import pymupdf
from fastapi.testclient import TestClient

from app.ai.service import (
    _filter_models_for_provider,
    _parse_vertex_sa_json,
    _pick_preferred_model,
    _resolve_vertex_base_url,
    _sign_rs256_openssl,
    _strip_think_prefix,
)
from app.core.secrets import SecretsStore
from app.api.container import AppContainer
from app.core.config import ConfigLoader
from app.main import create_app
from app.services.textbook_service import _detect_toc_pages_and_offset, _normalize_ai_toc_chapters


def test_free_provider_model_filtering() -> None:
    # 1) 智谱免费档：必须过滤掉 /models 返回的 glm-4.5 / glm-5* 等付费模型，并区分文本与视觉免费模型
    z_text, z_vis = _filter_models_for_provider(
        "zhipu_free",
        "free",
        ["glm-4.5", "glm-4.6", "glm-4.7", "glm-5", "glm-5.3-flash", "glm-5.4"],
        supports_vision=True,
        protocol="openai",
    )
    assert "glm-4.5" not in z_text
    assert "glm-5" not in z_text
    assert "glm-5.3-flash" not in z_text
    assert "glm-4.5-flash" in z_text and "glm-4-flash" in z_text
    assert "glm-4.6v-flash" in z_vis and "glm-4v-flash" in z_vis
    assert "glm-4-flash" not in z_vis
    assert _pick_preferred_model(z_text, for_vision=False, provider_id="zhipu_free") == "glm-4.5-flash"
    assert _pick_preferred_model(z_vis, for_vision=True, provider_id="zhipu_free") == "glm-4.6v-flash"

    # 2) Gemini 免费层：过滤无免费额度的 pro / omni / gemini-4-* 与已下线 2.5-*，保留可用多模态免费模型
    raw_gemini = [
        "gemini-pro-latest",
        "gemini-3.1-pro-preview",
        "gemini-omni-1.2-flash",
        "gemini-4-carbon",
        "gemini-2.5-flash",
        "gemini-2.5-flash-lite",
        "gemini-3.6-flash",
        "gemini-3.5-flash-lite",
        "gemini-flash-lite-latest",
        "gemma-4-31b-it",
        "gemini-3.8-flash-tts",
    ]
    g_text, g_vis = _filter_models_for_provider("gemini_free", "free", raw_gemini, supports_vision=True, protocol="gemini")
    for banned in ("gemini-pro-latest", "gemini-3.1-pro-preview", "gemini-omni-1.2-flash", "gemini-4-carbon", "gemini-2.5-flash", "gemini-3.8-flash-tts"):
        assert banned not in g_text
        assert banned not in g_vis
    assert g_text[0] == "gemini-3.6-flash"
    assert "gemini-3.5-flash-lite" in g_vis
    assert "gemma-4-31b-it" in g_vis

    # 3) Gemini 付费旗舰：不过滤 Pro / 4.x
    gp_text, _ = _filter_models_for_provider("gemini_paid", "paid", raw_gemini, supports_vision=True, protocol="gemini")
    assert "gemini-pro-latest" in gp_text
    assert "gemini-4-carbon" in gp_text

    # 4) SiliconFlow 免费档：过滤 Pro/ 前缀收费模型并拆出视觉模型
    sf_text, sf_vis = _filter_models_for_provider(
        "siliconflow_free",
        "free",
        ["Pro/Qwen/Qwen2.5-72B-Instruct", "Qwen/Qwen2.5-7B-Instruct", "Qwen/Qwen2.5-VL-7B-Instruct"],
        supports_vision=True,
        protocol="openai",
    )
    assert all(not m.startswith("Pro/") for m in sf_text + sf_vis)
    assert "Qwen/Qwen2.5-7B-Instruct" in sf_text
    assert "Qwen/Qwen2.5-VL-7B-Instruct" in sf_vis

    # 5) 推理模型 <think> 标签清理
    assert _strip_think_prefix("<think>step 1</think>\n{\"ok\": true}") == '{"ok": true}'


def test_toc_detection_offset_and_normalization() -> None:
    # 构造带封面/版权/2页连续目录 + 正文页脚页码（offset = +5）的 20 页仿真教材 PDF
    doc = pymupdf.open()
    for p in range(1, 21):
        page = doc.new_page(width=595, height=842)
        if p == 1:
            page.insert_text((100, 120), "Grade 1 Math Textbook", fontsize=16)
        elif p in (2, 3):
            page.insert_text((80, 120), "Copyright Notice 2026", fontsize=11)
        elif p == 4:
            page.insert_text((80, 80), "CONTENTS\nUnit 1 Math Game ... 1\nUnit 2 Add within 5 ... 4\nUnit 3 Shapes ... 8", fontsize=12)
        elif p == 5:
            page.insert_text((80, 80), "Unit 4 Numbers 11 to 20 ... 11\nUnit 5 Review ... 14\nAppendix Table ... 16", fontsize=12)
        else:
            # PDF 页 p 对应书本印刷页 p - 5（如 P6 -> 1, P7 -> 2 ...）
            book_no = p - 5
            page.insert_text((80, 120), f"Body lesson content for book page {book_no}", fontsize=12)
            page.insert_text((290, 790), f"{book_no}", fontsize=11)

    toc_indices, offset, _ = _detect_toc_pages_and_offset(doc, 16)
    doc.close()

    assert toc_indices == [3, 4]  # PDF P4, P5
    assert offset == 5

    normalized = _normalize_ai_toc_chapters(
        [
            {"title": "数学游戏", "book_start_page": 1, "sections": []},
            {"title": "一、5以内数的认识", "book_start_page": 4, "sections": []},
            {"title": "二、认识立体图形", "book_start_page": 8, "sections": []},
            {"title": "三、11~20的认识", "book_start_page": 11, "sections": []},
            {"title": "识字表", "book_start_page": 15, "sections": []},
        ],
        total_pages=20,
        detected_offset=offset,
    )
    # 末尾纯附表「识字表」被过滤并用作最后一个教学单元的精准结束边界（15+5-1 = 19）
    assert len(normalized) == 4
    assert [(u["title"], u["start_page"], u["end_page"]) for u in normalized] == [
        ("数学游戏", 6, 8),
        ("一、5以内数的认识", 9, 12),
        ("二、认识立体图形", 13, 15),
        ("三、11~20的认识", 16, 19),
    ]


def test_batch_shelf_pipeline_enqueue_all_never_generates_exams(tmp_path: Path) -> None:
    cfg = tmp_path / "settings.yaml"
    cfg.write_text(
        f"""
paths:
  data_dir: "{tmp_path / 'data'}"
  db_path: "{tmp_path / 'data' / 'batch.db'}"
  secrets_path: "{tmp_path / 'data' / 'secrets.json'}"
  uploads_dir: "{tmp_path / 'data' / 'uploads'}"
  exports_dir: "{tmp_path / 'data' / 'exports'}"
  katex_dir: "{Path(__file__).resolve().parents[1] / 'app' / 'infra' / 'katex'}"
""",
        encoding="utf-8",
    )
    container = AppContainer(ConfigLoader(config_path=cfg))
    container.pipeline._pace_seconds = 0.0

    async def fake_complete_json(system_prompt: str, user_prompt: str, **kwargs: Any) -> dict[str, Any]:
        if "知识点梳理" in system_prompt:
            return {"summary_md": "ok", "concepts": [{"key": "k1", "title": "c1", "detail_md": "d1", "importance": "core"}], "formulas": [], "mindmap_mermaid": "", "pitfalls": [], "examples": []}
        return {"models": [], "methods": [], "traps": [], "multi_solutions": [], "practices": []}

    container.ai.complete_json = fake_complete_json  # type: ignore[method-assign]
    client = TestClient(create_app(container=container))
    client.put("/api/textbooks/pipeline/config", json={"auto_pipeline_enabled": False})

    # 导入两本带书签的测试教材
    for idx in (1, 2):
        doc = pymupdf.open()
        p = doc.new_page()
        p.insert_text((72, 72), f"Book {idx} Lesson 1 detailed textbook content " * 5, fontsize=11)
        doc.set_toc([[1, f"第一单元 教材{idx}", 1]])
        buf = io.BytesIO()
        doc.save(buf)
        doc.close()
        resp = client.post(
            "/api/textbooks/upload",
            files={"file": (f"book{idx}.pdf", buf.getvalue(), "application/pdf")},
            data={"title": f"测试教材{idx}", "subject": "数学", "grade": "一年级"},
        )
        assert resp.status_code == 200

    res = client.post("/api/textbooks/pipeline/run-all", json={"mode": "incremental"})
    assert res.status_code == 200
    body = res.json()
    assert body["total_books"] == 2
    assert body["enqueued_count"] == 2
    assert body["skipped_count"] == 0

    # 确认试卷表为空：书架整体流水线绝不自动组卷
    with container.db.connect() as conn:
        exam_cnt = conn.execute("SELECT COUNT(*) FROM exams").fetchone()[0]
    assert exam_cnt == 0


def test_vertex_ai_auth_base_url_and_openssl_rs256(tmp_path: Path) -> None:
    import json
    import subprocess

    # 1) 端点自动补齐测试（Express 全局 / Service Account 全局 / Service Account 区域）
    assert (
        _resolve_vertex_base_url("https://aiplatform.googleapis.com/v1/publishers/google")
        == "https://aiplatform.googleapis.com/v1/publishers/google"
    )
    assert (
        _resolve_vertex_base_url("https://aiplatform.googleapis.com/v1/publishers/google", project_id="my-gcp-proj")
        == "https://aiplatform.googleapis.com/v1/projects/my-gcp-proj/locations/global/publishers/google"
    )
    assert (
        _resolve_vertex_base_url("https://us-central1-aiplatform.googleapis.com/v1/publishers/google", project_id="my-gcp-proj")
        == "https://us-central1-aiplatform.googleapis.com/v1/projects/my-gcp-proj/locations/us-central1/publishers/google"
    )

    # 2) 使用临时 RSA-2048 密钥验证 OpenSSL RS256 JWT 签名与 SA JSON 解析/脱敏
    pem = subprocess.check_output(["openssl", "genrsa", "2048"], stderr=subprocess.DEVNULL).decode("utf-8")
    sa_obj = {
        "type": "service_account",
        "project_id": "demo-vertex-proj",
        "client_email": "vertex@demo-vertex-proj.iam.gserviceaccount.com",
        "private_key": pem,
        "token_uri": "https://oauth2.googleapis.com/token",
    }
    sa_text = json.dumps(sa_obj)
    assert _parse_vertex_sa_json(sa_text)["project_id"] == "demo-vertex-proj"  # type: ignore[index]
    sa_file = tmp_path / "sa.json"
    sa_file.write_text(sa_text, encoding="utf-8")
    assert _parse_vertex_sa_json(str(sa_file))["client_email"] == sa_obj["client_email"]  # type: ignore[index]
    assert SecretsStore.mask_secret(sa_text) == "SA JSON (demo-vertex-proj)"

    sig = _sign_rs256_openssl(b"header.payload", pem)
    assert len(sig) == 256  # RSA-2048 signature is 256 bytes
