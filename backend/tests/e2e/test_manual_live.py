"""真实在线大模型 API 手工冒烟测试入口（默认跳过，仅在 LEARNEASY_LIVE_TEST=1 时执行）。

使用方式示例：
    LEARNEASY_LIVE_TEST=1 \\
    LEARNEASY_LLM__DEFAULT__BASE_URL="https://api.example.com/v1" \\
    LEARNEASY_LLM__DEFAULT__API_KEY="sk-your-real-key" \\
    LEARNEASY_LLM__DEFAULT__MODEL="your-model-name" \\
    .venv/bin/pytest -m manual_live backend/tests/e2e/test_manual_live.py -v
"""

from __future__ import annotations

import json
import os
import warnings
from pathlib import Path
from typing import Any

import pytest
import yaml
from starlette.exceptions import StarletteDeprecationWarning

with warnings.catch_warnings():
    warnings.simplefilter("ignore", StarletteDeprecationWarning)
    from fastapi.testclient import TestClient

from app.main import create_app
from tests.e2e.pdf_fixtures import build_primary_math_pdf

_REPO_ROOT = Path(__file__).resolve().parents[3]
_REAL_TIANJIN_DIR = _REPO_ROOT / "configs" / "tianjin"
_REAL_KATEX_DIR = _REPO_ROOT / "backend" / "app" / "exporter" / "static" / "katex"


def _parse_sse_events(raw_text: str) -> list[dict[str, Any]]:
    """解析标准 SSE 事件流文本块。"""
    events: list[dict[str, Any]] = []
    data_lines: list[str] = []
    for line in raw_text.splitlines():
        if line == "":
            if data_lines:
                events.append(json.loads("\n".join(data_lines)))
            data_lines = []
            continue
        if line.startswith("data:"):
            data_lines.append(line[len("data:") :].strip())
    if data_lines:
        events.append(json.loads("\n".join(data_lines)))
    return events


def _require_live_llm_env() -> None:
    """校验手工在线测试所需的真实大模型环境变量是否已配置。"""
    has_default = bool(
        os.environ.get("LEARNEASY_LLM__DEFAULT__BASE_URL", "").strip()
        and os.environ.get("LEARNEASY_LLM__DEFAULT__API_KEY", "").strip()
        and os.environ.get("LEARNEASY_LLM__DEFAULT__MODEL", "").strip()
    )
    has_gen = bool(
        os.environ.get("LEARNEASY_LLM__GENERATION__BASE_URL", "").strip()
        and os.environ.get("LEARNEASY_LLM__GENERATION__API_KEY", "").strip()
        and os.environ.get("LEARNEASY_LLM__GENERATION__MODEL", "").strip()
    )
    if not (has_default or has_gen):
        pytest.fail(
            "已启用 LEARNEASY_LIVE_TEST=1，但未检测到真实大模型配置环境变量。"
            "请至少设置 LEARNEASY_LLM__DEFAULT__BASE_URL、LEARNEASY_LLM__DEFAULT__API_KEY 与 "
            "LEARNEASY_LLM__DEFAULT__MODEL。"
        )


@pytest.mark.manual_live
@pytest.mark.skipif(
    os.environ.get("LEARNEASY_LIVE_TEST") != "1",
    reason="默认跳过真实在线 API 冒烟测试，仅在设置 LEARNEASY_LIVE_TEST=1 时手工触发",
)
def test_manual_live_smoke_pipeline(tmp_path: Path) -> None:
    """真实在线 API 端到端冒烟：连通性探测 → 教材入库 → 知识点生成 → 微卷命题审校与导出。"""
    _require_live_llm_env()

    data_dir = tmp_path / "live_data"
    data_dir.mkdir(parents=True, exist_ok=True)
    cfg_path = tmp_path / "live_settings.yaml"
    cfg_path.write_text(
        yaml.safe_dump(
            {
                "server": {"host": "127.0.0.1", "port": 8765},
                "paths": {
                    "data_dir": str(data_dir),
                    "db_path": str(data_dir / "learneasy_live.db"),
                    "secrets_path": str(data_dir / "secrets.json"),
                    "tianjin_config_dir": str(_REAL_TIANJIN_DIR),
                    "local_import_dir": str(data_dir / "local_imports"),
                    "export_dir": str(data_dir / "exports"),
                },
                "tools": {"pandoc_bin": "auto", "chrome_bin": "auto"},
                "parser": {
                    "toc_scan_pages": 6,
                    "render_dpi": 120,
                    "min_text_chars_per_page": 60,
                    "max_image_coverage_ratio": 0.55,
                },
                "export": {
                    "blank_lines_short_answer": 6,
                    "blank_lines_essay": 14,
                    "chrome_timeout_seconds": 60,
                    "katex_asset_dir": str(_REAL_KATEX_DIR),
                    "reference_docx_path": str(data_dir / "templates" / "reference.docx"),
                },
            },
            allow_unicode=True,
        ),
        encoding="utf-8",
    )

    pdf_path = build_primary_math_pdf(tmp_path / "live_primary_math.pdf")
    app = create_app(cfg_path)

    with TestClient(app) as client:
        # 1. 连通性探测
        probe_gen = client.post("/api/settings/llm/test/generation")
        assert probe_gen.status_code == 200
        assert probe_gen.json()["ok"] is True, f"generation 连通失败: {probe_gen.json()}"

        # 2. 上传教材与书签切分
        up = client.post(
            "/api/textbooks/upload",
            files={"file": ("live_math.pdf", pdf_path.read_bytes(), "application/pdf")},
            data={"title": "小学数学三年级上册", "stage": "primary", "grade": "三年级", "subject": "数学"},
        )
        assert up.status_code == 200
        tb_id = up.json()["id"]
        units = client.post(f"/api/textbooks/{tb_id}/toc/bookmarks").json()["items"]
        unit1_id = [u for u in units if u["level"] == "unit"][0]["id"]

        # 3. 创建极简 1 题微卷 -> 补齐解析+知识点+细目表 -> 命题 -> 二次验算
        micro_bp = {
            "id": "bp_live_smoke_micro",
            "name": "实时在线冒烟微卷",
            "stage": "primary",
            "subject": "数学",
            "exam_type": "unit",
            "total_score": 5.0,
            "duration_minutes": 10,
            "difficulty_ratio": {"easy": 1.0, "medium": 0.0, "hard": 0.0},
            "sections": [
                {
                    "title": "一、选择题",
                    "question_type": "single_choice",
                    "count": 1,
                    "score_per_question": 5.0,
                }
            ],
        }
        exam_resp = client.post(
            "/api/exams",
            json={
                "title": "实时在线冒烟微测",
                "stage": "primary",
                "grade": "三年级",
                "subject": "数学",
                "exam_type": "unit",
                "unit_ids": [unit1_id],
                "blueprint": micro_bp,
            },
        )
        assert exam_resp.status_code == 200
        exam_id = exam_resp.json()["id"]

        for ep in ("prepare-and-spec", "generate", "audit"):
            tid = client.post(f"/api/exams/{exam_id}/{ep}").json()["task_id"]
            with client.stream("GET", f"/api/tasks/{tid}/events") as sse:
                evs = _parse_sse_events("".join(sse.iter_text()))
            assert evs[-1]["status"] == "completed", f"阶段 {ep} 失败: {evs[-1]}"

        # 4. 导出学生卷三格式验证非空
        for fmt in ("md", "docx", "pdf"):
            exp = client.get(
                f"/api/exams/{exam_id}/export",
                params={"format": fmt, "variant": "student"},
            )
            assert exp.status_code == 200
            assert len(exp.content) > 0
