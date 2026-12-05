"""Task P2-8：二期全链路离线端到端集成测试（题库混排/PDF裁图/沙箱绘图/跨册专题/本地OCR/A3答题卡）。"""

from __future__ import annotations

import json
import os
import re
import subprocess
import warnings
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from typing import Any

import pymupdf
import pytest
import yaml
from PIL import Image
from starlette.exceptions import StarletteDeprecationWarning

with warnings.catch_warnings():
    warnings.simplefilter("ignore", StarletteDeprecationWarning)
    from fastapi.testclient import TestClient

from app.config import ConfigLoader
from app.main import create_app
from tests.e2e.mock_servers import (
    MockLocalOcrServer,
    MockOpenAIServer,
    MockZxxPlatformServer,
)
from tests.e2e.pdf_fixtures import (
    build_senior_math_book1_pdf,
    build_senior_math_book2_pdf,
)

_REPO_ROOT = Path(__file__).resolve().parents[3]
_REAL_TIANJIN_DIR = _REPO_ROOT / "configs" / "tianjin"
_REAL_KATEX_DIR = _REPO_ROOT / "backend" / "app" / "exporter" / "static" / "katex"
_REAL_FRONTEND_DIST_DIR = _REPO_ROOT / "frontend" / "dist"


def _clear_env_vars(monkeypatch: pytest.MonkeyPatch) -> None:
    """清理测试环境中的 LEARNEASY_* 与代理环境变量，确保 100% 离线隔离。"""
    proxy_vars = {
        "HTTP_PROXY",
        "HTTPS_PROXY",
        "ALL_PROXY",
        "NO_PROXY",
        "http_proxy",
        "https_proxy",
        "all_proxy",
        "no_proxy",
    }
    for key in list(os.environ.keys()):
        if key.startswith("LEARNEASY_") or key in proxy_vars:
            monkeypatch.delenv(key, raising=False)


def _write_e2e_settings_yaml(
    tmp_path: Path,
    *,
    zxx_server: MockZxxPlatformServer,
    openai_server: MockOpenAIServer,
) -> Path:
    """生成指向本地动态 Mock 服务与真实工具链的二期 E2E 隔离配置文件。"""
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    db_path = data_dir / "learneasy_p2_e2e.db"
    secrets_path = data_dir / "secrets.json"
    local_import_dir = data_dir / "local_imports"
    export_dir = data_dir / "exports"
    ref_docx_path = data_dir / "templates" / "reference.docx"

    payload: dict[str, Any] = {
        "server": {"host": "127.0.0.1", "port": 8765},
        "paths": {
            "data_dir": str(data_dir),
            "db_path": str(db_path),
            "secrets_path": str(secrets_path),
            "tianjin_config_dir": str(_REAL_TIANJIN_DIR),
            "local_import_dir": str(local_import_dir),
            "export_dir": str(export_dir),
        },
        "tools": {
            "pandoc_bin": "auto",
            "chrome_bin": "auto",
        },
        "zxx_platform": zxx_server.build_zxx_platform_config(),
        "parser": {
            "toc_scan_pages": 6,
            "render_dpi": 110,
            "min_text_chars_per_page": 60,
            "max_image_coverage_ratio": 0.55,
            "provider": "vlm",
            "ocr": {
                "engine_type": "generic",
                "endpoint_url": "",
                "timeout_seconds": 15.0,
                "api_token": "",
            },
        },
        "llm": {
            "default": {
                "base_url": openai_server.base_url,
                "api_key": "",
                "model": "mock-generation-llm",
                "timeout_seconds": 20.0,
                "max_retries": 0,
                "temperature": 0.2,
                "max_concurrency": 2,
            },
            "vision": {
                "base_url": openai_server.base_url,
                "api_key": "",
                "model": "mock-vision-vlm",
            },
            "generation": {
                "base_url": openai_server.base_url,
                "api_key": "",
                "model": "mock-generation-llm",
            },
            "verification": {
                "base_url": openai_server.base_url,
                "api_key": "",
                "model": "mock-verification-llm",
                "temperature": 0.0,
            },
        },
        "export": {
            "blank_lines_short_answer": 6,
            "blank_lines_essay": 14,
            "chrome_timeout_seconds": 45,
            "katex_asset_dir": str(_REAL_KATEX_DIR),
            "reference_docx_path": str(ref_docx_path),
        },
        "diagram": {
            "crop_dpi": 200,
            "plot": {
                "timeout_seconds": 15.0,
                "max_memory_mb": 512,
                "dpi": 150,
                "font_families": [
                    "Noto Sans CJK SC",
                    "WenQuanYi Zen Hei",
                    "AR PL UMing CN",
                    "DejaVu Sans",
                ],
            },
        },
        "bank": {
            "max_import_batch": 200,
        },
    }
    cfg_path = tmp_path / "settings.yaml"
    cfg_path.write_text(yaml.safe_dump(payload, allow_unicode=True), encoding="utf-8")
    return cfg_path


def _parse_sse_events(raw_text: str) -> list[dict[str, Any]]:
    """解析标准 SSE 事件流文本块。"""
    events: list[dict[str, Any]] = []
    current_event = "message"
    data_lines: list[str] = []

    for line in raw_text.splitlines():
        if line == "":
            if data_lines:
                events.append(
                    {
                        "event": current_event,
                        "data": json.loads("\n".join(data_lines)),
                    }
                )
            current_event = "message"
            data_lines = []
            continue
        if line.startswith("event:"):
            current_event = line[len("event:") :].strip()
        elif line.startswith("data:"):
            data_lines.append(line[len("data:") :].strip())

    if data_lines:
        events.append(
            {
                "event": current_event,
                "data": json.loads("\n".join(data_lines)),
            }
        )
    return events


def _wait_task_via_sse(
    client: TestClient,
    task_id: str,
    *,
    expected_status: str = "completed",
) -> dict[str, Any]:
    """通过 SSE `/api/tasks/{task_id}/events` 监听任务到达预期终态并返回详情。"""
    with client.stream("GET", f"/api/tasks/{task_id}/events") as sse_resp:
        assert sse_resp.status_code == 200
        assert sse_resp.headers["content-type"].startswith("text/event-stream")
        raw_sse = "".join(sse_resp.iter_text())

    events = _parse_sse_events(raw_sse)
    assert len(events) >= 1, f"任务 {task_id} 未收到任何 SSE 事件"
    assert all(ev["event"] == "task_update" for ev in events)
    final_ev = events[-1]["data"]
    assert final_ev["status"] == expected_status, (
        f"任务 {task_id} 终态不符合预期: 期望 {expected_status}, 实际 {final_ev.get('status')}, "
        f"error={final_ev.get('error_message')}"
    )
    if expected_status == "completed":
        assert final_ev["progress_percent"] == 100.0

    detail_resp = client.get(f"/api/tasks/{task_id}")
    assert detail_resp.status_code == 200
    return detail_resp.json()


def _build_real_docx_via_pandoc(tmp_path: Path, filename: str, md_content: str) -> bytes:
    """调用系统真实 Pandoc 将 Markdown 文本转换为标准 .docx 字节流。"""
    pandoc_bin = ConfigLoader.resolve_tool_binary("auto", ["pandoc"])
    assert pandoc_bin is not None, "测试环境未检测到可用的 pandoc 可执行文件"

    work_dir = tmp_path / "pandoc_inputs"
    work_dir.mkdir(parents=True, exist_ok=True)
    md_path = work_dir / f"{filename}.md"
    docx_path = work_dir / f"{filename}.docx"
    md_path.write_text(md_content, encoding="utf-8")

    proc = subprocess.run(
        [pandoc_bin, str(md_path), "-f", "markdown+tex_math_dollars", "-t", "docx", "-o", str(docx_path)],
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    assert proc.returncode == 0, f"Pandoc 生成 .docx 失败: {proc.stderr}"
    assert docx_path.is_file() and docx_path.stat().st_size > 0
    return docx_path.read_bytes()


def _build_text_with_figure_pdf(path: Path) -> Path:
    """生成带矢量图形与中文题干的合成 PDF，供原页预览与 PDF 裁图闭环测试。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    doc = pymupdf.open()
    try:
        page = doc.new_page(width=595.0, height=842.0)
        page.insert_text(
            (56, 72),
            "第一单元 一次函数与几何综合 —— 第1节 图像与坐标系",
            fontname="china-s",
            fontsize=15,
        )
        page.insert_text(
            (56, 108),
            "在平面直角坐标系中，一次函数 y = 2x + 1 与矩形区域共同构成几何图形，如右下方示意图所示。",
            fontname="china-s",
            fontsize=11,
        )
        # 在页面中部区域绘制可清晰辨识的蓝色矩形、红色圆与对角线图形
        page.draw_rect(
            pymupdf.Rect(110, 180, 460, 480),
            color=(0.15, 0.35, 0.85),
            fill=(0.94, 0.97, 1.0),
            width=2.0,
        )
        page.draw_circle(
            pymupdf.Point(285, 330),
            85.0,
            color=(0.85, 0.2, 0.2),
            fill=(1.0, 0.94, 0.94),
            width=2.0,
        )
        page.draw_line(
            pymupdf.Point(130, 450),
            pymupdf.Point(440, 210),
            color=(0.05, 0.55, 0.35),
            width=2.5,
        )
        doc.set_toc([[1, "第一单元 一次函数与几何综合", 1]])
        doc.save(str(path))
    finally:
        doc.close()
    return path


def _build_two_page_scan_pdf(path: Path) -> Path:
    """构造 2 页零文本层纯光栅扫描版 PDF，供 OCR 热切换与缓存隔离测试。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    doc = pymupdf.open()
    try:
        for idx, line in enumerate(
            [
                "第 1 页扫描件：声音的产生与传播（VLM 首轮解析目标）",
                "第 2 页扫描件：运动的快慢与瞬时速度公式（OCR 切换解析目标）",
            ],
            start=1,
        ):
            tmp_doc = pymupdf.open()
            try:
                tmp_page = tmp_doc.new_page(width=595.0, height=842.0)
                tmp_page.draw_rect(
                    pymupdf.Rect(32, 32, 563, 810),
                    color=(0.7, 0.75, 0.85),
                    fill=(0.98, 0.99, 1.0),
                    width=1.5,
                )
                tmp_page.insert_text((56, 90), f"扫描测试教材 · 物理 第 {idx} 页", fontname="china-s", fontsize=16)
                tmp_page.insert_text((56, 140), line, fontname="china-s", fontsize=12)
                pix = tmp_page.get_pixmap(dpi=110, alpha=False)
                png_bytes = pix.tobytes("png")
            finally:
                tmp_doc.close()

            page = doc.new_page(width=595.0, height=842.0)
            page.insert_image(page.rect, stream=png_bytes, keep_proportion=False)
        doc.save(str(path))
    finally:
        doc.close()
    return path


def _extract_markdown_export_text(
    tmp_path: Path,
    name: str,
    content: bytes,
    content_type: str,
) -> tuple[str, list[str]]:
    """读取导出响应中的 Markdown 内容（兼容单 .md 与含附件的 .zip）。"""
    assert len(content) > 0
    if "zip" in content_type.lower():
        zip_path = tmp_path / f"{name}.zip"
        zip_path.write_bytes(content)
        with zipfile.ZipFile(zip_path) as zf:
            names = zf.namelist()
            md_files = [n for n in names if n.endswith(".md")]
            assert len(md_files) == 1
            return zf.read(md_files[0]).decode("utf-8"), names
    return content.decode("utf-8"), []


def _inspect_docx_export(tmp_path: Path, name: str, content: bytes) -> tuple[str, str, list[str]]:
    """落地并使用 zipfile 检验 Pandoc .docx 产物（返回 document.xml 与全 XML 文本）。"""
    assert len(content) > 0
    docx_path = tmp_path / f"{name}.docx"
    docx_path.write_bytes(content)
    with zipfile.ZipFile(docx_path) as zf:
        names = zf.namelist()
        assert "word/document.xml" in names
        doc_xml = zf.read("word/document.xml").decode("utf-8")
        all_xml = "\n".join(
            zf.read(n).decode("utf-8", errors="ignore") for n in names if n.endswith(".xml")
        )
    return doc_xml, all_xml, names


def _inspect_pdf_export(
    tmp_path: Path,
    name: str,
    content: bytes,
) -> tuple[int, str, set[str], list[tuple[float, float]]]:
    """落地并用 PyMuPDF 检查 Chrome 导出 PDF（页数、文本、嵌入字体、每页物理尺寸 pt）。"""
    assert len(content) > 0
    assert content.lstrip().startswith(b"%PDF-")
    pdf_path = tmp_path / f"{name}.pdf"
    pdf_path.write_bytes(content)
    with pymupdf.open(str(pdf_path)) as doc:
        page_count = int(doc.page_count)
        full_text = "\n".join(page.get_text("text") for page in doc)
        fonts = {f[3] for page in doc for f in page.get_fonts()}
        page_sizes = [(float(page.rect.width), float(page.rect.height)) for page in doc]
    return page_count, full_text, fonts, page_sizes


def test_phase2_e2e_bank_import_deposit_and_cross_exam_mix(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """闭环 1：天津真题多格式导入(JSON+真实DOCX去重) → 试卷一键沉淀防重 → 混排与跨卷零重复出卷。"""
    _clear_env_vars(monkeypatch)

    with (
        MockZxxPlatformServer() as zxx_srv,
        MockOpenAIServer() as openai_srv,
    ):
        cfg_path = _write_e2e_settings_yaml(tmp_path, zxx_server=zxx_srv, openai_server=openai_srv)
        app = create_app(cfg_path, frontend_dist_dir=_REAL_FRONTEND_DIST_DIR)

        with TestClient(app) as client:
            # 1. 通过 POST /api/bank/import 导入真实 .json（3 道天津初中数学真题）
            json_questions = [
                {
                    "question_type": "single_choice",
                    "difficulty": "easy",
                    "unit_tag": "一元一次方程",
                    "stem_md": "若方程 $2x - 6 = 0$，则 $x$ 的值为（ ）。",
                    "options": ["A. 1", "B. 2", "C. 3", "D. 4"],
                    "answer_md": "C",
                    "analysis_md": "移项得 $2x = 6$，系数化为 1 得 $x = 3$。",
                    "knowledge_tags": ["一元一次方程"],
                },
                {
                    "question_type": "single_choice",
                    "difficulty": "easy",
                    "unit_tag": "一元一次方程",
                    "stem_md": "一元一次方程 $3(x - 1) = 9$ 的解为（ ）。",
                    "options": ["A. 2", "B. 3", "C. 4", "D. 5"],
                    "answer_md": "C",
                    "analysis_md": "两边同除以 3 得 $x - 1 = 3$，解得 $x = 4$。",
                    "knowledge_tags": ["一元一次方程"],
                },
                {
                    "question_type": "single_choice",
                    "difficulty": "easy",
                    "unit_tag": "一元一次方程",
                    "stem_md": "已知 $x = -2$ 是方程 $ax + 4 = 0$ 的解，则 $a$ 的值为（ ）。",
                    "options": ["A. -2", "B. 2", "C. 4", "D. -4"],
                    "answer_md": "B",
                    "analysis_md": "代入得 $-2a + 4 = 0$，解得 $a = 2$。",
                    "knowledge_tags": ["一元一次方程"],
                },
            ]
            json_bytes = json.dumps(json_questions, ensure_ascii=False).encode("utf-8")
            imp_json_resp = client.post(
                "/api/bank/import",
                files={"file": ("tj_junior_math_2024.json", json_bytes, "application/json")},
                data={
                    "stage": "junior",
                    "grade": "七年级",
                    "subject": "数学",
                    "exam_year": "2024",
                    "district": "和平区",
                    "publisher_version": "人教版",
                    "unit_tag": "一元一次方程",
                },
            )
            assert imp_json_resp.status_code == 200
            json_res = imp_json_resp.json()
            assert json_res["total_parsed"] == 3
            assert json_res["imported_count"] == 3
            assert json_res["duplicate_count"] == 0

            # 2. 使用真实 Pandoc 生成 .docx（包含 1 道与 JSON 首题空白/标点微调的重复题 + 2 道新题）
            docx_md = (
                "## 一、选择题\n\n"
                "第1题：若方程  $2x-6=0$, 则 $x$ 的值为( )？\n"
                "A. 1  B. 2  C. 3  D. 4\n"
                "答案：C\n"
                "解析：移项得 2x = 6。\n\n"
                "第2题：在数轴上表示 $-3$ 的点到原点的距离是（ ）。\n"
                "A. -3  B. 3  C. 1/3  D. -1/3\n"
                "答案：B\n"
                "解析：绝对值表示距离，|-3| = 3。\n\n"
                "第3题：若 $|m - 2| = 0$，则 $m$ 的相反数是（ ）。\n"
                "A. 2  B. -2  C. 0  D. 4\n"
                "答案：B\n"
                "解析：m = 2，其相反数为 -2。\n"
            )
            docx_bytes = _build_real_docx_via_pandoc(tmp_path, "tj_math_2023", docx_md)
            imp_docx_resp = client.post(
                "/api/bank/import",
                files={
                    "file": (
                        "tj_junior_math_2023.docx",
                        docx_bytes,
                        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                    )
                },
                data={
                    "stage": "junior",
                    "grade": "七年级",
                    "subject": "数学",
                    "exam_year": "2023",
                    "district": "南开区",
                    "publisher_version": "人教版",
                    "unit_tag": "一元一次方程",
                },
            )
            assert imp_docx_resp.status_code == 200
            docx_res = imp_docx_resp.json()
            assert docx_res["total_parsed"] == 3
            assert docx_res["duplicate_count"] == 1
            assert docx_res["imported_count"] == 2

            # 核实库内共入库 5 道不重复真题
            bank_list = client.get(
                "/api/bank/questions",
                params={"stage": "junior", "subject": "数学", "source_origin": "tj_real_exam"},
            )
            assert bank_list.status_code == 200
            assert bank_list.json()["total"] == 5

            # 3. 上传初中数学教材并生成 1 套审校通过试卷 exam_a，执行一键沉淀进题库与二次零新增验证
            tb_pdf_path = _build_text_with_figure_pdf(tmp_path / "fixtures" / "junior_math_bank.pdf")
            tb_id = client.post(
                "/api/textbooks/upload",
                files={"file": ("junior_math_bank.pdf", tb_pdf_path.read_bytes(), "application/pdf")},
                data={
                    "title": "七年级数学上册（人教版）",
                    "stage": "junior",
                    "grade": "七年级",
                    "term": "上册",
                    "subject": "数学",
                    "publisher_version": "人教版",
                },
            ).json()["id"]
            unit_id = client.post(f"/api/textbooks/{tb_id}/toc/bookmarks").json()["items"][0]["id"]
            assert client.post(f"/api/units/{unit_id}/parse", params={"sync": "true"}).status_code == 200
            assert (
                client.post(f"/api/units/{unit_id}/knowledge/generate", params={"sync": "true"}).status_code
                == 200
            )

            deposit_bp = {
                "id": "bp_e2e_deposit_unit",
                "name": "沉淀测试微卷",
                "stage": "junior",
                "subject": "数学",
                "exam_type": "unit",
                "total_score": 10.0,
                "duration_minutes": 20,
                "difficulty_ratio": {"easy": 1.0, "medium": 0.0, "hard": 0.0},
                "sections": [
                    {
                        "title": "一、选择题",
                        "question_type": "single_choice",
                        "count": 2,
                        "score_per_question": 5.0,
                    }
                ],
            }
            exam_a_id = client.post(
                "/api/exams",
                json={
                    "title": "沉淀来源测试卷 A",
                    "stage": "junior",
                    "grade": "七年级",
                    "subject": "数学",
                    "exam_type": "unit",
                    "unit_ids": [unit_id],
                    "blueprint": deposit_bp,
                },
            ).json()["id"]
            _wait_task_via_sse(client, client.post(f"/api/exams/{exam_a_id}/prepare-and-spec").json()["task_id"])
            _wait_task_via_sse(client, client.post(f"/api/exams/{exam_a_id}/generate").json()["task_id"])
            audit_a = _wait_task_via_sse(client, client.post(f"/api/exams/{exam_a_id}/audit").json()["task_id"])
            assert audit_a["result"]["overall_result"] == "passed"

            dep_first = client.post(f"/api/exams/{exam_a_id}/deposit-bank")
            assert dep_first.status_code == 200
            assert dep_first.json()["deposited"] == 2
            assert dep_first.json()["duplicates"] == 0

            dep_second = client.post(f"/api/exams/{exam_a_id}/deposit-bank")
            assert dep_second.status_code == 200
            assert dep_second.json()["deposited"] == 0
            assert dep_second.json()["duplicates"] == 2

            # 4. 开启混排与防重配置连续生成两套同段同科试卷，断言抽中题库 ID 零重复且 used_count >= 1
            mix_bp = {
                "id": "bp_e2e_bank_mix",
                "name": "混排对比微卷",
                "stage": "junior",
                "subject": "数学",
                "exam_type": "unit",
                "total_score": 20.0,
                "duration_minutes": 30,
                "difficulty_ratio": {"easy": 1.0, "medium": 0.0, "hard": 0.0},
                "sections": [
                    {
                        "title": "一、选择题",
                        "question_type": "single_choice",
                        "count": 4,
                        "score_per_question": 5.0,
                    }
                ],
            }
            mix_payload = {
                "bank_mix": {
                    "bank_mix_ratio": 0.5,
                    "prefer_real_exam": True,
                    "avoid_history_duplicates": True,
                    "inject_style_samples": True,
                    "max_style_samples": 3,
                }
            }

            exam1_id = client.post(
                "/api/exams",
                json={
                    "title": "混排测试卷一",
                    "stage": "junior",
                    "grade": "七年级",
                    "subject": "数学",
                    "exam_type": "unit",
                    "unit_ids": [unit_id],
                    "blueprint": mix_bp,
                },
            ).json()["id"]
            _wait_task_via_sse(client, client.post(f"/api/exams/{exam1_id}/prepare-and-spec").json()["task_id"])
            gen1 = _wait_task_via_sse(
                client,
                client.post(f"/api/exams/{exam1_id}/generate", json=mix_payload).json()["task_id"],
            )
            assert gen1["result"]["bank_drawn_count"] == 2
            assert gen1["result"]["ai_generated_count"] == 2

            exam2_id = client.post(
                "/api/exams",
                json={
                    "title": "混排测试卷二",
                    "stage": "junior",
                    "grade": "七年级",
                    "subject": "数学",
                    "exam_type": "unit",
                    "unit_ids": [unit_id],
                    "blueprint": mix_bp,
                },
            ).json()["id"]
            _wait_task_via_sse(client, client.post(f"/api/exams/{exam2_id}/prepare-and-spec").json()["task_id"])
            gen2 = _wait_task_via_sse(
                client,
                client.post(f"/api/exams/{exam2_id}/generate", json=mix_payload).json()["task_id"],
            )
            assert gen2["result"]["bank_drawn_count"] == 2
            assert gen2["result"]["ai_generated_count"] == 2

            qs1 = client.get(f"/api/exams/{exam1_id}").json()["questions"]
            qs2 = client.get(f"/api/exams/{exam2_id}").json()["questions"]
            drawn_ids_1 = {q["source_bank_id"] for q in qs1 if q.get("source_bank_id")}
            drawn_ids_2 = {q["source_bank_id"] for q in qs2 if q.get("source_bank_id")}
            assert len(drawn_ids_1) == 2
            assert len(drawn_ids_2) == 2
            assert drawn_ids_1.isdisjoint(drawn_ids_2), "连续两套同段同科试卷之间不得抽取重复的题库试题"

            for bid in drawn_ids_1 | drawn_ids_2:
                bank_rec = client.get(f"/api/bank/questions/{bid}")
                assert bank_rec.status_code == 200
                assert bank_rec.json()["used_count"] >= 1

            assert any("天津真题命题风格参考" in call["user_text"] for call in openai_srv.generation_calls)


def test_phase2_e2e_pdf_crop_and_plot_sandbox(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """闭环 2：教材原页预览与归一化 PDF 裁图 + Matplotlib 受限沙箱函数绘图 + 恶意逃逸脚本 400 拦截。"""
    _clear_env_vars(monkeypatch)
    tb_pdf_path = _build_text_with_figure_pdf(tmp_path / "fixtures" / "crop_source.pdf")

    with (
        MockZxxPlatformServer() as zxx_srv,
        MockOpenAIServer() as openai_srv,
    ):
        cfg_path = _write_e2e_settings_yaml(tmp_path, zxx_server=zxx_srv, openai_server=openai_srv)
        app = create_app(cfg_path, frontend_dist_dir=_REAL_FRONTEND_DIST_DIR)

        with TestClient(app) as client:
            # 1. 上传合成教材 PDF 并验证第 1 页预览图 PNG
            tb_id = client.post(
                "/api/textbooks/upload",
                files={"file": ("crop_source.pdf", tb_pdf_path.read_bytes(), "application/pdf")},
                data={
                    "title": "八年级数学图形教材",
                    "stage": "junior",
                    "grade": "八年级",
                    "subject": "数学",
                },
            ).json()["id"]
            unit_id = client.post(f"/api/textbooks/{tb_id}/toc/bookmarks").json()["items"][0]["id"]

            page_preview = client.get(f"/api/textbooks/{tb_id}/pages/1/image", params={"dpi": 120})
            assert page_preview.status_code == 200
            assert page_preview.headers["content-type"].startswith("image/png")
            assert page_preview.content.startswith(b"\x89PNG")
            preview_path = tmp_path / "preview_p1.png"
            preview_path.write_bytes(page_preview.content)
            with Image.open(preview_path) as im:
                assert im.width > 100 and im.height > 100

            # 2. 创建并生成包含 3 道解答题的微试卷
            exam_id = client.post(
                "/api/exams",
                json={
                    "title": "配图裁图与沙箱绘图测试卷",
                    "stage": "junior",
                    "grade": "八年级",
                    "subject": "数学",
                    "exam_type": "unit",
                    "unit_ids": [unit_id],
                    "blueprint": {
                        "id": "bp_e2e_figure_test",
                        "name": "配图专项卷",
                        "stage": "junior",
                        "subject": "数学",
                        "exam_type": "unit",
                        "total_score": 15.0,
                        "duration_minutes": 30,
                        "difficulty_ratio": {"easy": 1.0, "medium": 0.0, "hard": 0.0},
                        "sections": [
                            {
                                "title": "一、解答题",
                                "question_type": "short_answer",
                                "count": 3,
                                "score_per_question": 5.0,
                            }
                        ],
                    },
                },
            ).json()["id"]
            _wait_task_via_sse(client, client.post(f"/api/exams/{exam_id}/prepare-and-spec").json()["task_id"])
            _wait_task_via_sse(client, client.post(f"/api/exams/{exam_id}/generate").json()["task_id"])

            questions = client.get(f"/api/exams/{exam_id}").json()["questions"]
            assert len(questions) == 3
            q_crop_id, q_spec_id, q_script_id = questions[0]["id"], questions[1]["id"], questions[2]["id"]

            # 3. 教材 PDF 原页归一化裁图 + dpi=900 越界拦截
            bad_dpi_resp = client.post(
                "/api/figures/pdf-crop",
                json={
                    "textbook_id": tb_id,
                    "page_no": 1,
                    "x0": 0.15,
                    "y0": 0.2,
                    "x1": 0.8,
                    "y1": 0.6,
                    "owner_type": "question",
                    "owner_id": q_crop_id,
                    "dpi": 900,
                },
            )
            assert bad_dpi_resp.status_code in (400, 422)

            crop_resp = client.post(
                "/api/figures/pdf-crop",
                json={
                    "textbook_id": tb_id,
                    "page_no": 1,
                    "x0": 0.16,
                    "y0": 0.20,
                    "x1": 0.80,
                    "y1": 0.58,
                    "owner_type": "question",
                    "owner_id": q_crop_id,
                    "caption": "教材第1页几何裁剪图",
                    "width_percent": 65,
                    "dpi": 200,
                },
            )
            assert crop_resp.status_code == 200
            crop_asset = crop_resp.json()
            assert crop_asset["source_type"] == "pdf_crop"
            assert crop_asset["crop_meta"]["page_no"] == 1

            crop_file_resp = client.get(f"/api/figures/{crop_asset['id']}/file")
            assert crop_file_resp.status_code == 200
            assert crop_file_resp.headers["content-type"].startswith("image/png")
            assert crop_file_resp.content.startswith(b"\x89PNG")
            crop_img_path = tmp_path / "cropped.png"
            crop_img_path.write_bytes(crop_file_resp.content)
            with Image.open(crop_img_path) as im:
                assert im.width > 50 and im.height > 50

            # 4. 声明式二次函数 x**2 - 2*x - 3 SVG 渲染与安全头检查
            spec_resp = client.post(
                "/api/figures/plot-spec",
                json={
                    "owner_type": "question",
                    "owner_id": q_spec_id,
                    "output_format": "svg",
                    "caption": "二次函数抛物线",
                    "width_percent": 70,
                    "spec": {
                        "kind": "function",
                        "title": "y = x^2 - 2x - 3",
                        "x_min": -3.0,
                        "x_max": 5.0,
                        "curves": [{"expr": "x**2 - 2*x - 3", "label": "y=x^2-2x-3", "color": "#2563eb"}],
                        "points": [{"x": 1.0, "y": -4.0, "label": "顶点(1,-4)"}],
                        "grid": True,
                    },
                },
            )
            assert spec_resp.status_code == 200
            spec_asset = spec_resp.json()
            assert spec_asset["source_type"] == "script"

            svg_file_resp = client.get(f"/api/figures/{spec_asset['id']}/file")
            assert svg_file_resp.status_code == 200
            assert svg_file_resp.headers["content-type"].startswith("image/svg+xml")
            assert svg_file_resp.headers.get("x-content-type-options") == "nosniff"
            assert "<script" not in svg_file_resp.text.lower()
            svg_root = ET.fromstring(svg_file_resp.text)
            assert svg_root.tag.endswith("svg")

            # 5. 受控安全 Matplotlib 脚本绘图与恶意逃逸脚本 400 + PLOT_SANDBOX_ERROR 拦截
            safe_script_resp = client.post(
                "/api/figures/plot-script",
                json={
                    "owner_type": "question",
                    "owner_id": q_script_id,
                    "output_format": "svg",
                    "caption": "二次函数脚本绘图",
                    "script": (
                        "import numpy as np\n"
                        "import matplotlib.pyplot as plt\n"
                        "fig, ax = plt.subplots()\n"
                        "x = np.linspace(-3, 5, 100)\n"
                        "ax.plot(x, x**2 - 2*x - 3)\n"
                        "ax.set_title('抛物线图像')\n"
                    ),
                },
            )
            assert safe_script_resp.status_code == 200
            assert safe_script_resp.json()["source_type"] == "script"
            assert "<svg" in safe_script_resp.json()["svg_content"]

            evil_payloads = [
                "import matplotlib\nmatplotlib.widgets.enum.bltns.eval('6*7')",
                "__import__('os').system('id')",
            ]
            for evil_script in evil_payloads:
                evil_resp = client.post(
                    "/api/figures/plot-script",
                    json={
                        "owner_type": "question",
                        "owner_id": q_script_id,
                        "output_format": "svg",
                        "script": evil_script,
                    },
                )
                assert evil_resp.status_code == 400
                assert evil_resp.json()["code"] == "PLOT_SANDBOX_ERROR"


def test_phase2_e2e_cross_book_topic_review_rollback_and_exports(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """闭环 3：跨两册同科教材单元生成期中总复习专题讲义 + 跨科 400 拦截 + 修订/回滚 + 三格式导出。"""
    _clear_env_vars(monkeypatch)
    b1_path = build_senior_math_book1_pdf(tmp_path / "fixtures" / "senior_math_b1.pdf")
    b2_path = build_senior_math_book2_pdf(tmp_path / "fixtures" / "senior_math_b2.pdf")

    with (
        MockZxxPlatformServer() as zxx_srv,
        MockOpenAIServer() as openai_srv,
    ):
        cfg_path = _write_e2e_settings_yaml(tmp_path, zxx_server=zxx_srv, openai_server=openai_srv)
        app = create_app(cfg_path, frontend_dist_dir=_REAL_FRONTEND_DIST_DIR)

        with TestClient(app) as client:
            # 1. 上传高中数学必修一、必修二及高一物理对照教材
            b1_id = client.post(
                "/api/textbooks/upload",
                files={"file": ("senior_math_b1.pdf", b1_path.read_bytes(), "application/pdf")},
                data={
                    "title": "高中数学必修第一册（人教A版）",
                    "stage": "senior",
                    "grade": "高一",
                    "term": "必修第一册",
                    "subject": "数学",
                    "publisher_version": "人教A版",
                },
            ).json()["id"]
            b2_id = client.post(
                "/api/textbooks/upload",
                files={"file": ("senior_math_b2.pdf", b2_path.read_bytes(), "application/pdf")},
                data={
                    "title": "高中数学必修第二册（人教A版）",
                    "stage": "senior",
                    "grade": "高一",
                    "term": "必修第二册",
                    "subject": "数学",
                    "publisher_version": "人教A版",
                },
            ).json()["id"]

            phy_doc = pymupdf.open()
            try:
                page = phy_doc.new_page()
                page.insert_text((56, 78), "高中物理必修一 第一章 运动的描述", fontname="china-s", fontsize=12)
                phy_doc.set_toc([[1, "第一章 运动的描述", 1]])
                phy_bytes = phy_doc.tobytes()
            finally:
                phy_doc.close()
            phy_id = client.post(
                "/api/textbooks/upload",
                files={"file": ("senior_phy.pdf", phy_bytes, "application/pdf")},
                data={
                    "title": "高中物理必修第一册",
                    "stage": "senior",
                    "grade": "高一",
                    "subject": "物理",
                },
            ).json()["id"]

            b1_u1_id = client.post(f"/api/textbooks/{b1_id}/toc/bookmarks").json()["items"][0]["id"]
            b2_u1_id = client.post(f"/api/textbooks/{b2_id}/toc/bookmarks").json()["items"][0]["id"]
            phy_u1_id = client.post(f"/api/textbooks/{phy_id}/toc/bookmarks").json()["items"][0]["id"]

            # 2. 解析各选单元并生成单元讲义
            assert client.post(f"/api/units/{b1_u1_id}/parse", params={"sync": "true"}).status_code == 200
            assert client.post(f"/api/units/{b2_u1_id}/parse", params={"sync": "true"}).status_code == 200
            assert (
                client.post(f"/api/units/{b1_u1_id}/knowledge/generate", params={"sync": "true"}).status_code
                == 200
            )
            assert (
                client.post(f"/api/units/{b2_u1_id}/knowledge/generate", params={"sync": "true"}).status_code
                == 200
            )

            # 3. 跨学科混选必须返回 400
            bad_cross = client.post(
                "/api/topic-reviews",
                json={
                    "title": "非法跨科专题",
                    "stage": "senior",
                    "grade": "高一",
                    "subject": "数学",
                    "unit_ids": [b1_u1_id, phy_u1_id],
                },
            )
            assert bad_cross.status_code == 400

            # 4. 跨两册同科生成期中总复习专题讲义
            create_review = client.post(
                "/api/topic-reviews",
                json={
                    "title": "天津高一数学必修一二期中总复习专题",
                    "stage": "senior",
                    "grade": "高一",
                    "subject": "数学",
                    "unit_ids": [b1_u1_id, b2_u1_id],
                },
            )
            assert create_review.status_code == 200
            review = create_review.json()
            review_id = review["id"]
            assert review["version"] == 1
            assert review["is_user_edited"] is False
            secs = review["sections"]
            assert secs["mindmap_mermaid"].startswith("flowchart")
            assert len(secs["cross_unit_themes"]) >= 1
            assert len(secs["key_connections"]) >= 1
            assert len(secs["high_freq_pitfalls"]) >= 1
            assert len(secs["exam_sprint_strategy"]) >= 1
            assert len(secs["tianjin_exam_tips"]) >= 1
            original_tips = list(secs["tianjin_exam_tips"])

            # 5. 在线修订递增 version 并精确单步回滚
            edited_secs = dict(secs)
            edited_secs["tianjin_exam_tips"] = ["教师人工修订提示：集合与向量交汇压轴必考数形结合"]
            upd_resp = client.put(
                f"/api/topic-reviews/{review_id}",
                json={
                    "title": "天津高一数学期中总复习专题（修订版）",
                    "sections": edited_secs,
                },
            )
            assert upd_resp.status_code == 200
            assert upd_resp.json()["version"] == 2
            assert upd_resp.json()["is_user_edited"] is True
            assert upd_resp.json()["has_previous_snapshot"] is True

            rb_resp = client.post(f"/api/topic-reviews/{review_id}/rollback")
            assert rb_resp.status_code == 200
            assert rb_resp.json()["version"] == 3
            assert rb_resp.json()["title"] == "天津高一数学必修一二期中总复习专题"
            assert rb_resp.json()["sections"]["tianjin_exam_tips"] == original_tips

            # 6. 导出三格式验证（.md / 真实 Pandoc .docx / 真实 Chrome .pdf）
            md_resp = client.get(f"/api/topic-reviews/{review_id}/export", params={"format": "md"})
            assert md_resp.status_code == 200
            md_text, _ = _extract_markdown_export_text(
                tmp_path, "topic_review", md_resp.content, md_resp.headers["content-type"]
            )
            assert "天津高一数学必修一二期中总复习专题" in md_text
            assert "数形结合与代数转化专题" in md_text

            docx_resp = client.get(f"/api/topic-reviews/{review_id}/export", params={"format": "docx"})
            assert docx_resp.status_code == 200
            doc_xml, _, _ = _inspect_docx_export(tmp_path, "topic_review", docx_resp.content)
            assert "天津高一数学必修一二期中总复习专题" in doc_xml
            assert "<m:oMath>" in doc_xml or "<m:oMath " in doc_xml

            pdf_resp = client.get(f"/api/topic-reviews/{review_id}/export", params={"format": "pdf"})
            assert pdf_resp.status_code == 200
            pdf_pages, pdf_text, pdf_fonts, _ = _inspect_pdf_export(
                tmp_path, "topic_review", pdf_resp.content
            )
            assert pdf_pages >= 1
            assert "天津高一数学必修一二期中总复习专题" in pdf_text
            assert "$$" not in pdf_text
            assert "file:///" not in pdf_text
            assert any("KaTeX" in f for f in pdf_fonts)


def test_phase2_e2e_ocr_plugin_switch_token_redaction_and_cache_isolation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """闭环 4：在线切换 parser.provider='ocr' 对接 MockLocalOcrServer → 503 脱敏 → VLM 缓存隔离完好。"""
    _clear_env_vars(monkeypatch)
    scan_pdf_path = _build_two_page_scan_pdf(tmp_path / "fixtures" / "scan_2pages.pdf")
    ocr_secret_token = "ocr-e2e-super-secret-token-2026"

    with (
        MockZxxPlatformServer() as zxx_srv,
        MockOpenAIServer() as openai_srv,
        MockLocalOcrServer(expected_token=ocr_secret_token) as ocr_srv,
    ):
        cfg_path = _write_e2e_settings_yaml(tmp_path, zxx_server=zxx_srv, openai_server=openai_srv)
        app = create_app(cfg_path, frontend_dist_dir=_REAL_FRONTEND_DIST_DIR)

        with TestClient(app) as client:
            tb_id = client.post(
                "/api/textbooks/upload",
                files={"file": ("scan_2pages.pdf", scan_pdf_path.read_bytes(), "application/pdf")},
                data={
                    "title": "八年级物理扫描测试卷",
                    "stage": "junior",
                    "grade": "八年级",
                    "subject": "物理",
                },
            ).json()["id"]

            # 手工保存第 1 页和第 2 页各为独立单元
            save_units = client.put(
                f"/api/textbooks/{tb_id}/units",
                json={
                    "nodes": [
                        {"level": "unit", "title": "第一单元 第1页", "start_page": 1, "end_page": 1},
                        {"level": "unit", "title": "第二单元 第2页", "start_page": 2, "end_page": 2},
                    ]
                },
            )
            assert save_units.status_code == 200
            units = save_units.json()["items"]
            u1_id, u2_id = units[0]["id"], units[1]["id"]

            # 1. 在默认 parser.provider="vlm" 下解析第 1 页并记录原始 VLM 缓存内容
            vlm_task = _wait_task_via_sse(client, client.post(f"/api/units/{u1_id}/parse").json()["task_id"])
            assert vlm_task["result"]["image_pages_parsed"] == 1

            p1_before = client.get(f"/api/textbooks/{tb_id}/pages", params={"unit_id": u1_id}).json()["items"][0]
            assert p1_before["parser_type"] == "vlm"
            vlm_cached_md = p1_before["markdown_content"]
            assert vlm_cached_md

            # 2. 通过 /api/settings/secrets 写入令牌、/api/settings 切换 parser.provider="ocr"，校验脱敏
            sec_resp = client.put(
                "/api/settings/secrets",
                json={"parser.ocr.api_token": ocr_secret_token},
            )
            assert sec_resp.status_code == 200
            assert ocr_secret_token not in json.dumps(sec_resp.json(), ensure_ascii=False)

            upd_cfg = client.put(
                "/api/settings",
                json={
                    "parser": {
                        "provider": "ocr",
                        "ocr": {
                            "engine_type": "mineru",
                            "endpoint_url": ocr_srv.build_endpoint_url("/file_parse"),
                            "timeout_seconds": 15.0,
                        },
                    }
                },
            )
            assert upd_cfg.status_code == 200

            settings_view = client.get("/api/settings").json()
            settings_dump = json.dumps(settings_view, ensure_ascii=False)
            assert ocr_secret_token not in settings_dump
            assert settings_view["parser"]["provider"] == "ocr"
            assert settings_view["parser"]["ocr"]["engine_type"] == "mineru"
            assert "****" in settings_view["parser"]["ocr"]["api_token"]

            # 3. 触发解析第 2 页，验证落库 parser_type == "ocr" 且正确提取 Mock OCR Markdown + LaTeX
            ocr_task = _wait_task_via_sse(client, client.post(f"/api/units/{u2_id}/parse").json()["task_id"])
            assert ocr_task["result"]["image_pages_parsed"] == 1

            p2_after = client.get(f"/api/textbooks/{tb_id}/pages", params={"unit_id": u2_id}).json()["items"][0]
            assert p2_after["parser_type"] == "ocr"
            assert "MinerU 本地离线 OCR 识别结果" in p2_after["markdown_content"]
            assert r"\frac{\Delta s}{\Delta t}" in p2_after["markdown_content"]
            assert ocr_srv.request_log[-1]["token_matched"] is True

            # 4. 让 MockLocalOcrServer 返回 HTTP 503 并故意在响应体回显明文 token，强刷第 1 页验证任务失败且零泄露
            ocr_srv.set_fail_mode(True, status_code=503)
            fail_submit = client.post(
                f"/api/units/{u1_id}/parse",
                json={"force_reparse": True},
            )
            assert fail_submit.status_code == 200
            failed_task = _wait_task_via_sse(
                client,
                fail_submit.json()["task_id"],
                expected_status="failed",
            )
            assert failed_task["status"] == "failed"
            assert "503" in str(failed_task.get("error_message") or "")
            assert ocr_secret_token not in json.dumps(failed_task, ensure_ascii=False)

            # 同步单页重解失败亦返回 502 且绝不泄露明文 token
            reparse_fail = client.post(
                f"/api/textbooks/{tb_id}/pages/1/reparse",
                params={"mode": "vlm"},
            )
            assert reparse_fail.status_code == 502
            assert reparse_fail.json()["code"] == "OCR_PLUGIN_ERROR"
            assert ocr_secret_token not in json.dumps(reparse_fail.json(), ensure_ascii=False)

            # 5. 切回 vlm 后验证第 1 页原有 VLM 缓存 100% 完好未受损
            ocr_srv.set_fail_mode(False)
            client.put("/api/settings", json={"parser": {"provider": "vlm"}})
            recheck_task = _wait_task_via_sse(client, client.post(f"/api/units/{u1_id}/parse").json()["task_id"])
            assert recheck_task["result"]["cache_hits"] == 1
            assert recheck_task["result"]["image_pages_parsed"] == 0

            p1_after = client.get(f"/api/textbooks/{tb_id}/pages", params={"unit_id": u1_id}).json()["items"][0]
            assert p1_after["parser_type"] == "vlm"
            assert p1_after["markdown_content"] == vlm_cached_md


def test_phase2_e2e_a3_double_answer_sheet_zero_leak_and_bank_spa(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """闭环 5：真实 Chrome 导出 A3 横向双栏与配套 A4 答题卡（物理尺寸与绝对零泄题）+ SPA /bank 托管。"""
    _clear_env_vars(monkeypatch)
    tb_pdf_path = _build_text_with_figure_pdf(tmp_path / "fixtures" / "a3_source.pdf")

    with (
        MockZxxPlatformServer() as zxx_srv,
        MockOpenAIServer() as openai_srv,
    ):
        cfg_path = _write_e2e_settings_yaml(tmp_path, zxx_server=zxx_srv, openai_server=openai_srv)
        app = create_app(cfg_path, frontend_dist_dir=_REAL_FRONTEND_DIST_DIR)

        with TestClient(app) as client:
            # 1. 验证真实 frontend/dist 挂载下 GET /bank 返回 HTTP 200 HTML SPA 入口
            bank_spa = client.get("/bank")
            assert bank_spa.status_code == 200
            assert "text/html" in bank_spa.headers["content-type"]
            assert '<div id="app"></div>' in bank_spa.text
            assert "LearnEasy 天津全学段智能教研与组卷工作台" in bank_spa.text

            # 2. 上传教材并创建同时包含听力题组、选择题、填空题与解答题的测试卷
            tb_id = client.post(
                "/api/textbooks/upload",
                files={"file": ("a3_source.pdf", tb_pdf_path.read_bytes(), "application/pdf")},
                data={"title": "A3排版综合测试教材", "stage": "junior", "grade": "九年级", "subject": "综合"},
            ).json()["id"]
            unit_id = client.post(f"/api/textbooks/{tb_id}/toc/bookmarks").json()["items"][0]["id"]
            assert client.post(f"/api/units/{unit_id}/parse", params={"sync": "true"}).status_code == 200
            assert (
                client.post(f"/api/units/{unit_id}/knowledge/generate", params={"sync": "true"}).status_code
                == 200
            )

            a3_bp = {
                "id": "bp_e2e_a3_export",
                "name": "A3双栏与答题卡专项卷",
                "stage": "junior",
                "subject": "综合",
                "exam_type": "midterm",
                "total_score": 40.0,
                "duration_minutes": 60,
                "difficulty_ratio": {"easy": 0.5, "medium": 0.25, "hard": 0.25},
                "sections": [
                    {
                        "title": "一、听力理解",
                        "question_type": "listening_choice",
                        "count": 1,
                        "section_total_score": 10.0,
                        "is_grouped": True,
                        "is_listening": True,
                        "sub_question_count_per_group": 2,
                    },
                    {
                        "title": "二、单项选择",
                        "question_type": "single_choice",
                        "count": 2,
                        "score_per_question": 5.0,
                    },
                    {
                        "title": "三、填空题",
                        "question_type": "fill_blank",
                        "count": 2,
                        "score_per_question": 5.0,
                    },
                    {
                        "title": "四、综合解答题",
                        "question_type": "short_answer",
                        "count": 1,
                        "score_per_question": 10.0,
                    },
                ],
            }
            exam_id = client.post(
                "/api/exams",
                json={
                    "title": "天津九年级A3双栏与答题卡综合测试卷",
                    "stage": "junior",
                    "grade": "九年级",
                    "subject": "综合",
                    "exam_type": "midterm",
                    "unit_ids": [unit_id],
                    "blueprint": a3_bp,
                },
            ).json()["id"]

            _wait_task_via_sse(client, client.post(f"/api/exams/{exam_id}/prepare-and-spec").json()["task_id"])
            _wait_task_via_sse(client, client.post(f"/api/exams/{exam_id}/generate").json()["task_id"])

            # 3. 在线精编注入标准数学公式、听力原文脚本及秘密答案/解析/评分点哨兵
            detail = client.get(f"/api/exams/{exam_id}").json()
            grp_id = detail["groups"][0]["id"]
            listening_secret = "A3_LISTENING_SCRIPT_SECRET_9911"
            assert (
                client.put(
                    f"/api/question-groups/{grp_id}",
                    json={
                        "title": "Listening Section",
                        "material_md": "Listen to the dialogue carefully.",
                        "listening_script_md": f"{listening_secret}: Man: Meet at Tianjin Haihe Square at 8:30.",
                    },
                ).status_code
                == 200
            )

            secret_tokens = [listening_secret]
            stem_sentinel = "UNIQUE_STEM_CONTENT_NOT_IN_SHEET"
            for q in detail["questions"]:
                qtype = q["question_type"]
                qno = q["question_no"]
                ans_tok = f"A3_SECRET_ANSWER_{qno}"
                ana_tok = f"A3_SECRET_ANALYSIS_{qno}"
                rub_tok = f"A3_SECRET_RUBRIC_{qno}"
                secret_tokens.extend([ans_tok, ana_tok, rub_tok])

                patch_body: dict[str, Any] = {
                    "answer_md": ans_tok,
                    "analysis_md": f"{ana_tok}: 由公式推演可得正确结果。",
                    "scoring_rubric_md": f"{rub_tok}: 步骤完整给满分。",
                }
                if qtype == "single_choice":
                    patch_body["stem_md"] = f"（{stem_sentinel}）已知一元二次方程 $x^2 - 2x - 3 = 0$，其两根之和为（ ）。"
                    patch_body["options"] = ["A. -2", "B. 2", "C. 3", "D. -3"]
                elif qtype == "fill_blank":
                    patch_body["stem_md"] = f"已知函数 $y = \\frac{{6}}{{x}}$ 经过点 $(2, k)$，则 $k =$ ______。"
                elif qtype == "short_answer":
                    patch_body["stem_md"] = (
                        "已知分段函数\n"
                        "\\[\n"
                        "f(x) = \\begin{cases}\n"
                        "x^2 + 1, & x \\le 0 \\\\\n"
                        "2x - 3, & x > 0\n"
                        "\\end{cases}\n"
                        "\\]\n"
                        "求 $f(-2) + f(3)$ 的值。"
                    )
                assert client.put(f"/api/questions/{q['id']}", json=patch_body).status_code == 200

            # 4. 导出 A3 横向双栏学生空白卷 -> 校验 A3 横向物理尺寸与零泄题
            a3_stu_resp = client.get(
                f"/api/exams/{exam_id}/export",
                params={"format": "pdf", "variant": "student", "layout": "a3_double"},
            )
            assert a3_stu_resp.status_code == 200
            a3_stu_pages, a3_stu_text, a3_stu_fonts, a3_stu_sizes = _inspect_pdf_export(
                tmp_path, "a3_student", a3_stu_resp.content
            )
            assert a3_stu_pages >= 1
            for w_pt, h_pt in a3_stu_sizes:
                assert 1170.0 <= w_pt <= 1210.0, f"A3 横向宽度超出范围: {w_pt}"
                assert 825.0 <= h_pt <= 860.0, f"A3 横向高度超出范围: {h_pt}"
            assert "天津九年级A3双栏与答题卡综合测试卷" in a3_stu_text
            assert "f(x)" in a3_stu_text
            assert "$$" not in a3_stu_text
            assert r"\begin{cases}" not in a3_stu_text
            assert any("KaTeX" in f for f in a3_stu_fonts)
            for secret in secret_tokens:
                assert secret not in a3_stu_text

            # 5. 导出 A3 横向双栏教师解析卷 -> 校验 A3 横向尺寸与完整包含秘密答案/解析/听力原文
            a3_tea_resp = client.get(
                f"/api/exams/{exam_id}/export",
                params={"format": "pdf", "variant": "teacher", "layout": "a3_double"},
            )
            assert a3_tea_resp.status_code == 200
            a3_tea_pages, a3_tea_text, _, a3_tea_sizes = _inspect_pdf_export(
                tmp_path, "a3_teacher", a3_tea_resp.content
            )
            assert a3_tea_pages >= 1
            for w_pt, h_pt in a3_tea_sizes:
                assert 1170.0 <= w_pt <= 1210.0
                assert 825.0 <= h_pt <= 860.0
            for secret in secret_tokens:
                assert secret in a3_tea_text

            # 6. 导出 A4 配套答题卡 -> 校验 A4 纵向尺寸、填涂矩阵/作答区与零泄题/零题干
            sheet_resp = client.get(
                f"/api/exams/{exam_id}/export",
                params={"format": "pdf", "variant": "answer_sheet", "layout": "a4"},
            )
            assert sheet_resp.status_code == 200
            sheet_pages, sheet_text, _, sheet_sizes = _inspect_pdf_export(
                tmp_path, "answer_sheet_a4", sheet_resp.content
            )
            assert sheet_pages >= 1
            for w_pt, h_pt in sheet_sizes:
                assert 580.0 <= w_pt <= 610.0, f"A4 纵向宽度超出范围: {w_pt}"
                assert 825.0 <= h_pt <= 860.0, f"A4 纵向高度超出范围: {h_pt}"
            assert "准考证号" in sheet_text
            assert "选择题填涂区" in sheet_text
            assert "三、填空题" in sheet_text
            assert "解答过程作答区" in sheet_text
            assert stem_sentinel not in sheet_text
            for secret in secret_tokens:
                assert secret not in sheet_text

            # 7. 验证不支持的 docx + a3_double 组合返回 HTTP 400
            bad_export = client.get(
                f"/api/exams/{exam_id}/export",
                params={"format": "docx", "layout": "a3_double"},
            )
            assert bad_export.status_code == 400
            assert bad_export.json()["code"] == "EXPORTER_INVALID_ARGUMENT"


def test_phase2_e2e_browser_login_autofill_and_platform_download(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """闭环 6：未登录返回 AUTH_MISSING → 一键可见 Chrome 官方登录自动回填 0600 凭据 → 立即成功下载平台教材 PDF 入库。"""
    import time

    from tests.e2e.pdf_fixtures import build_primary_math_pdf
    from tests.unit.test_zxx_browser_login import _create_fake_chrome_script

    _clear_env_vars(monkeypatch)
    monkeypatch.setenv("DISPLAY", ":99")

    content_id = "zxx-primary-math-4a"
    pdf_path = build_primary_math_pdf(tmp_path / "primary_math.pdf")
    pdf_bytes = pdf_path.read_bytes()
    auto_token = "E2E_AUTO_LOGIN_TOKEN_20261205"
    auto_mac = "E2E_AUTO_LOGIN_MACKEY_20261205"

    with MockZxxPlatformServer(
        pdf_by_content_id={content_id: pdf_bytes}
    ) as zxx_srv, MockOpenAIServer() as llm_srv:
        fake_chrome, _ = _create_fake_chrome_script(
            tmp_path / "e2e_chrome",
            page_url=f"{zxx_srv.base_url}/tchMaterial",
            storage_sequence=[
                [],
                [
                    {
                        "key": "ND_UC_AUTH-e2e&ncet-xedu&token",
                        "value": json.dumps(
                            {
                                "value": json.dumps(
                                    {"access_token": auto_token, "mac_key": auto_mac}
                                )
                            }
                        ),
                    }
                ],
            ],
        )

        cfg_path = _write_e2e_settings_yaml(
            tmp_path, zxx_server=zxx_srv, openai_server=llm_srv
        )
        cfg_data = yaml.safe_load(cfg_path.read_text(encoding="utf-8"))
        cfg_data["tools"]["chrome_bin"] = str(fake_chrome)
        cfg_data["zxx_platform"]["login_url"] = f"{zxx_srv.base_url}/tchMaterial"
        cfg_data["zxx_platform"]["browser_profile_dir"] = str(
            tmp_path / "data" / "zxx_browser_profile"
        )
        cfg_data["zxx_platform"]["browser_login_timeout_seconds"] = 15.0
        cfg_data["zxx_platform"]["browser_login_poll_interval_seconds"] = 0.2
        cfg_path.write_text(yaml.safe_dump(cfg_data, allow_unicode=True), encoding="utf-8")

        app = create_app(config_path=cfg_path)
        with TestClient(app) as client:
            # 1. 同步目录并在未登录状态下尝试下载 -> 预期返回 401 AUTH_MISSING
            sync_resp = client.post("/api/platform/sync")
            assert sync_resp.status_code == 200
            dl_fail = client.post(
                "/api/platform/download", json={"content_id": content_id}
            )
            assert dl_fail.status_code == 401
            assert dl_fail.json()["code"] == "AUTH_MISSING"

            # 2. 触发一键可见 Chrome 官方登录并轮询直至自动回填 0600 凭据成功
            start_resp = client.post("/api/settings/zxx/browser-login/start")
            assert start_resp.status_code == 200
            assert start_resp.json()["status"] == "waiting_for_login"

            deadline = time.monotonic() + 8.0
            st_data: dict[str, Any] = {}
            while time.monotonic() < deadline:
                r = client.get("/api/settings/zxx/browser-login/status")
                assert r.status_code == 200
                st_data = r.json()
                if st_data["status"] != "waiting_for_login":
                    break
                time.sleep(0.15)

            assert st_data["status"] == "succeeded"
            assert auto_token not in json.dumps(st_data, ensure_ascii=False)
            assert auto_mac not in json.dumps(st_data, ensure_ascii=False)

            secrets_file = tmp_path / "data" / "secrets.json"
            assert secrets_file.is_file()
            assert (secrets_file.stat().st_mode & 0o777) == 0o600

            # 3. 无需人工复制粘贴，立即再次下载平台教材 PDF -> 应携带自动签名的 X-ND-AUTH 成功入库
            dl_ok = client.post(
                "/api/platform/download", json={"content_id": content_id}
            )
            assert dl_ok.status_code == 200, dl_ok.text
            book = dl_ok.json()
            assert book["source_type"] == "zxx"
            assert book["page_count"] >= 1
            assert Path(book["file_path"]).is_file()
