"""Task P2-7a 单元测试：二期全量 REST API 路由装配、题库/裁图/绘图/专题/OCR 契约与安全边界（TDD）。"""

from __future__ import annotations

import json
import os
import re
import uuid
import warnings
from pathlib import Path
from typing import Any

import httpx
import pymupdf
import pytest
import yaml
from starlette.exceptions import StarletteDeprecationWarning

with warnings.catch_warnings():
    warnings.simplefilter("ignore", StarletteDeprecationWarning)
    from fastapi.testclient import TestClient

from app.api.deps import AppContainer
from app.main import create_app

_REPO_ROOT = Path(__file__).resolve().parents[3]
_REAL_TIANJIN_DIR = _REPO_ROOT / "configs" / "tianjin"
_REAL_KATEX_DIR = _REPO_ROOT / "backend" / "app" / "exporter" / "static" / "katex"


def _clear_learneasy_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """清理测试环境变量，防止宿主机环境覆写干扰断言。"""
    for key in list(os.environ.keys()):
        if key.startswith("LEARNEASY_"):
            monkeypatch.delenv(key, raising=False)


def _write_test_settings_yaml(
    tmp_path: Path,
    *,
    llm_base_url: str = "http://127.0.0.1:19999/v1",
    llm_model: str = "mock-gpt",
) -> Path:
    """在临时目录生成含二期配置段的隔离测试 YAML 文件（零硬编码生产路径）。"""
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    db_path = data_dir / "learneasy_p2_7a.db"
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
        "zxx_platform": {
            "version_url": "http://127.0.0.1:19998/version/data_version.json",
            "catalog_base_url": "http://127.0.0.1:19998/part",
            "detail_url_template": "http://127.0.0.1:19998/resources/{content_id}/detail.json",
            "pdf_url_template": "",
            "preview_url_template": "https://basic.smartedu.cn/tchMaterial/detail?contentId={content_id}",
            "timeout_seconds": 5.0,
            "user_agent": "LearnEasy-Test/2.0",
        },
        "parser": {
            "toc_scan_pages": 6,
            "render_dpi": 120,
            "min_text_chars_per_page": 10,
            "max_image_coverage_ratio": 0.55,
            "provider": "vlm",
            "ocr": {
                "engine_type": "generic",
                "endpoint_url": "",
                "timeout_seconds": 10.0,
                "api_token": "",
            },
        },
        "llm": {
            "default": {
                "base_url": llm_base_url,
                "api_key": "",
                "model": llm_model,
                "timeout_seconds": 10.0,
                "max_retries": 0,
                "temperature": 0.2,
                "max_concurrency": 2,
            },
            "vision": {},
            "generation": {},
            "verification": {},
        },
        "export": {
            "blank_lines_short_answer": 6,
            "blank_lines_essay": 12,
            "chrome_timeout_seconds": 45,
            "katex_asset_dir": str(_REAL_KATEX_DIR),
            "reference_docx_path": str(ref_docx_path),
        },
        "diagram": {
            "crop_dpi": 180,
            "plot": {
                "timeout_seconds": 15.0,
                "max_memory_mb": 512,
                "dpi": 144,
                "font_families": [
                    "Noto Sans CJK SC",
                    "WenQuanYi Zen Hei",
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


def _build_pdf_bytes(
    pages: list[str],
    *,
    bookmarks: list[tuple[int, str, int]] | None = None,
    draw_figure_on_page2: bool = False,
) -> bytes:
    """使用 PyMuPDF 构造带文本层、可选原生书签及可选第 2 页几何彩图的测试 PDF。"""
    doc = pymupdf.open()
    try:
        for idx, text in enumerate(pages, start=1):
            page = doc.new_page(width=595, height=842)
            page.insert_text((60, 72), text, fontsize=12)
            if draw_figure_on_page2 and idx == 2:
                rect = pymupdf.Rect(120, 200, 420, 480)
                page.draw_rect(rect, color=(0.8, 0.1, 0.1), fill=(0.9, 0.2, 0.2), width=2.0)
                page.draw_circle(
                    pymupdf.Point(270, 340), 60, color=(0.1, 0.2, 0.9), fill=(0.2, 0.4, 0.95)
                )
        if bookmarks:
            doc.set_toc(bookmarks)
        return doc.tobytes()
    finally:
        doc.close()


def _build_scan_pdf_bytes() -> bytes:
    """构造纯栅格图像扫描页 PDF（确保分流至 VLM/OCR 图像解析通道）。"""
    pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 300, 420), 0)
    pix.set_rect(pix.irect, (236, 240, 246))
    img_bytes = pix.tobytes("png")
    doc = pymupdf.open()
    try:
        page = doc.new_page(width=595, height=842)
        page.insert_image(page.rect, stream=img_bytes, keep_proportion=False)
        return doc.tobytes()
    finally:
        doc.close()


def _parse_sse_events(raw_text: str) -> list[dict[str, Any]]:
    """解析标准 SSE 文本流为事件字典列表。"""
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
        events.append({"event": current_event, "data": json.loads("\n".join(data_lines))})
    return events


def test_bank_crud_import_and_exam_deposit_endpoints(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """验证题库 CRUD、哈希去重、四格式安全导入以及试卷一键沉淀回流接口。"""
    _clear_learneasy_env(monkeypatch)
    cfg_path = _write_test_settings_yaml(tmp_path)
    container = AppContainer.from_config(cfg_path)
    app = create_app(container=container)

    pdf_bytes = _build_pdf_bytes(
        ["第一单元 一元一次方程 移项与合并同类项基础讲解。"],
        bookmarks=[[1, "第一单元 一元一次方程", 1]],
    )

    with TestClient(app) as client:
        # 1. 创建单题并验证空白/标点归一化防重
        q_payload = {
            "stage": "junior",
            "grade": "七年级",
            "subject": "数学",
            "publisher_version": "人教版",
            "unit_tag": "一元一次方程",
            "source_origin": "manual",
            "exam_year": "2024",
            "district": "和平区",
            "question_type": "single_choice",
            "difficulty": "easy",
            "stem_md": "方程 $2x - 4 = 0$ 的解是（ ）。",
            "options": ["A. x = 1", "B. x = 2", "C. x = -2", "D. x = 4"],
            "answer_md": "B",
            "analysis_md": "移项得 $2x = 4$，系数化为 1 得 $x = 2$。",
            "scoring_rubric_md": "选对得 3 分。",
            "knowledge_tags": ["一元一次方程", "解方程"],
        }
        create_resp = client.post("/api/bank/questions", json=q_payload)
        assert create_resp.status_code == 200
        created = create_resp.json()
        q1_id = created["id"]
        assert created["duplicate"] is False
        assert created["used_count"] == 0

        dup_payload = dict(q_payload)
        dup_payload["stem_md"] = "方程  $2x-4=0$  的解是（ ）"
        dup_resp = client.post("/api/bank/questions", json=dup_payload)
        assert dup_resp.status_code == 200
        assert dup_resp.json()["duplicate"] is True
        assert dup_resp.json()["id"] == q1_id

        # 2. 创建第二道不同题目并测试检索过滤、分页总数与更新/删除/404
        q2_payload = {
            "stage": "junior",
            "grade": "七年级",
            "subject": "数学",
            "source_origin": "tj_real_exam",
            "exam_year": "2023",
            "district": "南开区",
            "question_type": "fill_blank",
            "difficulty": "medium",
            "stem_md": "若 $x = 3$ 是方程 $ax - 6 = 0$ 的解，则 $a = $ ____。",
            "options": [],
            "answer_md": "2",
            "analysis_md": "代入得 $3a = 6$，故 $a = 2$。",
            "knowledge_tags": ["方程的解"],
        }
        q2_id = client.post("/api/bank/questions", json=q2_payload).json()["id"]

        list_resp = client.get(
            "/api/bank/questions",
            params={"stage": "junior", "subject": "数学", "limit": 1, "offset": 0},
        )
        assert list_resp.status_code == 200
        list_body = list_resp.json()
        assert len(list_body["items"]) == 1
        assert list_body["total"] == 2

        filter_resp = client.get(
            "/api/bank/questions",
            params={"source_tag": "tj_real_exam", "keyword": "3a = 6"},
        )
        assert filter_resp.status_code == 200
        assert filter_resp.json()["total"] == 1
        assert filter_resp.json()["items"][0]["id"] == q2_id

        detail_resp = client.get(f"/api/bank/questions/{q1_id}")
        assert detail_resp.status_code == 200
        assert detail_resp.json()["id"] == q1_id

        # 尝试把第 2 题改成与第 1 题内容完全相同应被防重拒绝 400
        conflict_upd = client.put(
            f"/api/bank/questions/{q2_id}",
            json={
                "stem_md": q_payload["stem_md"],
                "options": q_payload["options"],
                "answer_md": q_payload["answer_md"],
            },
        )
        assert conflict_upd.status_code == 400

        upd_resp = client.put(
            f"/api/bank/questions/{q1_id}",
            json={"difficulty": "medium", "analysis_md": "更新后的解析"},
        )
        assert upd_resp.status_code == 200
        assert upd_resp.json()["difficulty"] == "medium"
        assert upd_resp.json()["analysis_md"] == "更新后的解析"

        del_resp = client.delete(f"/api/bank/questions/{q2_id}")
        assert del_resp.status_code == 200
        assert del_resp.json() == {"deleted": True, "id": q2_id}
        assert client.get(f"/api/bank/questions/{q2_id}").status_code == 404
        assert client.delete(f"/api/bank/questions/{q2_id}").status_code == 404

        # 3. 批量真题导入（JSON 去重 + Markdown + 恶意文件名安全过滤 + 空文件拦截）
        json_import_bytes = json.dumps(
            [
                {
                    "question_type": "single_choice",
                    "difficulty": "easy",
                    "stem_md": q_payload["stem_md"],  # 与库内 q1 重复
                    "options": q_payload["options"],
                    "answer_md": q_payload["answer_md"],
                },
                {
                    "question_type": "single_choice",
                    "difficulty": "medium",
                    "stem_md": "2024 天津中考真题：已知 $|a| = 3$，则 $a$ 的值为（ ）。",
                    "options": ["A. 3", "B. -3", "C. ±3", "D. 0"],
                    "answer_md": "C",
                    "analysis_md": "绝对值为 3 的数有 3 与 -3。",
                },
            ],
            ensure_ascii=False,
        ).encode("utf-8")

        imp_json = client.post(
            "/api/bank/import",
            files={"file": ("../../etc/evil_traversal.json", json_import_bytes, "application/json")},
            data={
                "stage": "junior",
                "subject": "数学",
                "grade": "七年级",
                "source_year": "2024",
                "region": "天津市",
                "source_name": "2024天津中考",
            },
        )
        assert imp_json.status_code == 200
        imp_body = imp_json.json()
        assert imp_body["total_parsed"] == 2
        assert imp_body["imported_count"] == 1
        assert imp_body["duplicate_count"] == 1
        assert imp_body["skipped_duplicate_count"] == 1
        assert len(imp_body["imported_ids"]) == 1

        md_import_bytes = (
            "## 一、解答题\n\n"
            "1. 已知 $x + y = 5$，$xy = 6$，求 $x^2 + y^2$ 的值。\n"
            "答案：$13$\n"
            "解析：$(x+y)^2 - 2xy = 25 - 12 = 13$。\n"
        ).encode("utf-8")
        imp_md = client.post(
            "/api/bank/import",
            files={"file": ("tj_real_2024.md", md_import_bytes, "text/markdown")},
            data={"stage": "junior", "subject": "数学", "exam_year": "2024"},
        )
        assert imp_md.status_code == 200
        assert imp_md.json()["imported_count"] == 1

        # 空文件或非法扩展名必须返回 400
        assert (
            client.post(
                "/api/bank/import",
                files={"file": ("empty.json", b"", "application/json")},
                data={"stage": "junior", "subject": "数学"},
            ).status_code
            == 400
        )
        assert (
            client.post(
                "/api/bank/import",
                files={"file": ("payload.exe", b"MZ...", "application/octet-stream")},
                data={"stage": "junior", "subject": "数学"},
            ).status_code
            == 400
        )

        # 4. 试卷题目沉淀入题库 POST /api/exams/{exam_id}/deposit-bank
        tb_id = client.post(
            "/api/textbooks/upload",
            files={"file": ("math_7a.pdf", pdf_bytes, "application/pdf")},
            data={"title": "七年级数学上册", "stage": "junior", "subject": "数学"},
        ).json()["id"]
        unit_id = client.post(f"/api/textbooks/{tb_id}/toc/bookmarks").json()["items"][0]["id"]
        exam_id = client.post(
            "/api/exams",
            json={
                "title": "一元一次方程单元测试",
                "stage": "junior",
                "grade": "七年级",
                "subject": "数学",
                "exam_type": "unit",
                "unit_ids": [unit_id],
                "blueprint": {
                    "id": "bp_deposit_test",
                    "name": "沉淀测试卷",
                    "stage": "junior",
                    "subject": "数学",
                    "exam_type": "unit",
                    "total_score": 15.0,
                    "duration_minutes": 30,
                    "difficulty_ratio": {"easy": 0.4, "medium": 0.4, "hard": 0.2},
                    "sections": [
                        {
                            "title": "综合题",
                            "question_type": "single_choice",
                            "count": 2,
                            "section_total_score": 15.0,
                        }
                    ],
                },
            },
        ).json()["id"]

        q_pass_id = uuid.uuid4().hex
        q_pend_id = uuid.uuid4().hex
        grp_id = uuid.uuid4().hex
        q_sub_id = uuid.uuid4().hex
        with container.db.connect() as conn:
            conn.execute(
                """
                INSERT INTO exam_question_groups (
                    id, exam_id, section_index, section_title, group_type, title, material_md, sort_order
                ) VALUES (?, ?, 0, '综合题', 'material', '阅读材料', '共享材料正文', 2)
                """,
                (grp_id, exam_id),
            )
            conn.execute(
                """
                INSERT INTO exam_questions (
                    id, exam_id, group_id, section_index, section_title, question_no,
                    question_type, score, difficulty, knowledge_tags_json, stem_md,
                    options_json, answer_md, analysis_md, audit_status, sort_order
                ) VALUES (?, ?, NULL, 0, '综合题', 1, 'single_choice', 5.0, 'easy', '["方程"]',
                          '沉淀测试已过审单题：$3x = 9$ 的解为（ ）。',
                          '["A. 1","B. 2","C. 3","D. 4"]', 'C', '系数化为 1 得 3。', 'passed', 0)
                """,
                (q_pass_id, exam_id),
            )
            conn.execute(
                """
                INSERT INTO exam_questions (
                    id, exam_id, group_id, section_index, section_title, question_no,
                    question_type, score, difficulty, knowledge_tags_json, stem_md,
                    options_json, answer_md, analysis_md, audit_status, sort_order
                ) VALUES (?, ?, NULL, 0, '综合题', 2, 'fill_blank', 5.0, 'medium', '["方程"]',
                          '沉淀测试未过审单题：$5x = 20$，则 $x = $ ____。',
                          '[]', '4', '解得 4。', 'pending', 1)
                """,
                (q_pend_id, exam_id),
            )
            conn.execute(
                """
                INSERT INTO exam_questions (
                    id, exam_id, group_id, section_index, section_title, question_no,
                    question_type, score, difficulty, knowledge_tags_json, stem_md,
                    options_json, answer_md, analysis_md, audit_status, sort_order
                ) VALUES (?, ?, ?, 0, '综合题', 3, 'short_answer', 5.0, 'hard', '["综合"]',
                          '题组子题不应独立沉淀', '[]', '略', '略', 'passed', 0)
                """,
                (q_sub_id, exam_id, grp_id),
            )

        # 默认仅沉淀已过审独立单题（skipped 包含 1 道 pending 单题 + 1 道题组子题 = 2）
        dep_default = client.post(f"/api/exams/{exam_id}/deposit-bank")
        assert dep_default.status_code == 200
        assert dep_default.json()["deposited"] == 1
        assert dep_default.json()["duplicates"] == 0
        assert dep_default.json()["skipped"] == 2

        exam_detail = client.get(f"/api/exams/{exam_id}").json()
        q_map = {q["id"]: q for q in exam_detail["questions"]}
        assert q_map[q_pass_id]["source_bank_id"] is not None
        assert q_map[q_pend_id]["source_bank_id"] is None

        # 传 include_unpassed=True 时将未过审单题也沉淀，已沉淀单题命中去重
        dep_all = client.post(
            f"/api/exams/{exam_id}/deposit-bank",
            json={"include_unpassed": True},
        )
        assert dep_all.status_code == 200
        assert dep_all.json()["deposited"] == 1
        assert dep_all.json()["duplicates"] == 1
        assert dep_all.json()["skipped"] == 1

        # 不存在的试卷返回 404
        assert client.post("/api/exams/non-existent-exam/deposit-bank").status_code == 404


def test_pdf_crop_plot_spec_and_plot_script_endpoints(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """验证教材页图预览、PDF 框选裁图、声明式绘图、受控脚本绘图与沙箱/DPI 防护。"""
    _clear_learneasy_env(monkeypatch)
    cfg_path = _write_test_settings_yaml(tmp_path)
    container = AppContainer.from_config(cfg_path)
    app = create_app(container=container)

    pdf_bytes = _build_pdf_bytes(
        [
            "第1页 函数与几何引言。",
            "第2页 函数图像与圆形示意图区域。",
        ],
        bookmarks=[[1, "第一单元 函数", 1]],
        draw_figure_on_page2=True,
    )

    with TestClient(app) as client:
        tb_id = client.post(
            "/api/textbooks/upload",
            files={"file": ("geo.pdf", pdf_bytes, "application/pdf")},
            data={"title": "八年级数学", "stage": "junior", "subject": "数学"},
        ).json()["id"]
        unit_id = client.post(f"/api/textbooks/{tb_id}/toc/bookmarks").json()["items"][0]["id"]

        exam_id = client.post(
            "/api/exams",
            json={
                "title": "配图路由测试卷",
                "stage": "junior",
                "subject": "数学",
                "exam_type": "unit",
                "unit_ids": [unit_id],
                "blueprint": {
                    "id": "bp_fig_test",
                    "name": "配图微卷",
                    "stage": "junior",
                    "subject": "数学",
                    "exam_type": "unit",
                    "total_score": 15.0,
                    "duration_minutes": 20,
                    "difficulty_ratio": {"easy": 0.4, "medium": 0.4, "hard": 0.2},
                    "sections": [
                        {
                            "title": "解答题",
                            "question_type": "short_answer",
                            "count": 3,
                            "score_per_question": 5.0,
                        }
                    ],
                },
            },
        ).json()["id"]

        q_crop_id = uuid.uuid4().hex
        q_spec_id = uuid.uuid4().hex
        q_script_id = uuid.uuid4().hex
        with container.db.connect() as conn:
            for idx, (qid, status, hint) in enumerate(
                [
                    (q_crop_id, "needs_manual_image", "请裁剪教材第2页几何图"),
                    (q_spec_id, "none", ""),
                    (q_script_id, "needs_manual_image", "绘制函数抛物线"),
                ],
                start=1,
            ):
                conn.execute(
                    """
                    INSERT INTO exam_questions (
                        id, exam_id, section_index, section_title, question_no,
                        question_type, score, stem_md, figure_status, figure_hint, sort_order
                    ) VALUES (?, ?, 0, '解答题', ?, 'short_answer', 5.0, ?, ?, ?, ?)
                    """,
                    (qid, exam_id, idx, f"第 {idx} 题干", status, hint, idx - 1),
                )

        # 1. 验证原页预览图路由（正常 PNG + 越界页码 400 + 非法 DPI 422）
        page_img_ok = client.get(f"/api/textbooks/{tb_id}/pages/2/image", params={"dpi": 120})
        assert page_img_ok.status_code == 200
        assert page_img_ok.headers["content-type"].startswith("image/png")
        assert page_img_ok.content.startswith(b"\x89PNG")
        assert client.get(f"/api/textbooks/{tb_id}/pages/99/image").status_code == 400
        assert client.get(f"/api/textbooks/{tb_id}/pages/1/image", params={"dpi": 999}).status_code == 422

        # 2. PDF 框选裁图：DPI 越界 (>600 / <72) 被拒绝，非法选区被拒绝，正常裁图成功
        bad_dpi_high = client.post(
            "/api/figures/pdf-crop",
            json={
                "textbook_id": tb_id,
                "page_no": 2,
                "x0": 0.15,
                "y0": 0.2,
                "x1": 0.75,
                "y1": 0.6,
                "owner_type": "question",
                "owner_id": q_crop_id,
                "dpi": 601,
            },
        )
        assert bad_dpi_high.status_code in (400, 422)

        bad_dpi_low = client.post(
            "/api/figures/pdf-crop",
            json={
                "textbook_id": tb_id,
                "page_no": 2,
                "x0": 0.15,
                "y0": 0.2,
                "x1": 0.75,
                "y1": 0.6,
                "owner_type": "question",
                "owner_id": q_crop_id,
                "dpi": 50,
            },
        )
        assert bad_dpi_low.status_code in (400, 422)

        bad_box = client.post(
            "/api/figures/pdf-crop",
            json={
                "textbook_id": tb_id,
                "page_no": 2,
                "x0": 0.8,
                "y0": 0.2,
                "x1": 0.3,
                "y1": 0.6,
                "owner_type": "question",
                "owner_id": q_crop_id,
            },
        )
        assert bad_box.status_code in (400, 422)

        crop_ok = client.post(
            "/api/figures/pdf-crop",
            json={
                "textbook_id": tb_id,
                "page_no": 2,
                "x0": 0.15,
                "y0": 0.2,
                "x1": 0.75,
                "y1": 0.6,
                "owner_type": "question",
                "owner_id": q_crop_id,
                "caption": "教材第2页圆形图",
                "width_percent": 60,
                "dpi": 180,
            },
        )
        assert crop_ok.status_code == 200
        crop_asset = crop_ok.json()
        assert crop_asset["source_type"] == "pdf_crop"
        assert crop_asset["crop_meta"]["page_no"] == 2

        crop_file = client.get(f"/api/figures/{crop_asset['id']}/file")
        assert crop_file.status_code == 200
        assert crop_file.content.startswith(b"\x89PNG")
        assert crop_file.headers.get("x-content-type-options") == "nosniff"

        # 确认嵌套 crop_box 也能正常解析
        crop_nested = client.post(
            "/api/figures/pdf-crop",
            json={
                "textbook_id": tb_id,
                "page_no": 2,
                "crop_box": {"x0": 0.2, "y0": 0.25, "x1": 0.7, "y1": 0.55},
                "owner_type": "question",
                "owner_id": q_crop_id,
            },
        )
        assert crop_nested.status_code == 200
        assert crop_nested.json()["source_type"] == "pdf_crop"

        # 3. 声明式绘图 POST /api/figures/plot-spec
        # 先向已有 pdf_crop (uploaded) 的 q_crop 附加一张 SVG 绘图：绝不能将 figure_status 降级！
        spec_on_uploaded = client.post(
            "/api/figures/plot-spec",
            json={
                "owner_type": "question",
                "owner_id": q_crop_id,
                "output_format": "svg",
                "caption": "附加函数示意图",
                "spec": {
                    "kind": "function",
                    "title": "一次函数",
                    "x_min": -3,
                    "x_max": 3,
                    "curves": [{"expr": "2*x + 1", "label": "y=2x+1"}],
                },
            },
        )
        assert spec_on_uploaded.status_code == 200
        assert spec_on_uploaded.json()["source_type"] == "script"

        q_map = {q["id"]: q for q in client.get(f"/api/exams/{exam_id}").json()["questions"]}
        assert q_map[q_crop_id]["figure_status"] == "uploaded"

        # 向无图的 q_spec 绑定 SVG 绘图 -> 应变为 svg_generated，文件接口返回消毒 SVG 与 nosniff
        spec_svg = client.post(
            "/api/figures/plot-spec",
            json={
                "owner_type": "question",
                "owner_id": q_spec_id,
                "output_format": "svg",
                "caption": "正弦曲线",
                "spec": {
                    "kind": "function",
                    "title": "正弦函数",
                    "x_min": -3.14,
                    "x_max": 3.14,
                    "curves": [{"expr": "sin(x)", "label": "y=sin(x)"}],
                },
            },
        )
        assert spec_svg.status_code == 200
        spec_svg_id = spec_svg.json()["id"]
        assert spec_svg.json()["source_type"] == "script"
        assert "<svg" in spec_svg.json()["svg_content"]

        svg_file_resp = client.get(f"/api/figures/{spec_svg_id}/file")
        assert svg_file_resp.status_code == 200
        assert svg_file_resp.headers["content-type"].startswith("image/svg+xml")
        assert svg_file_resp.headers.get("x-content-type-options") == "nosniff"
        assert "<script" not in svg_file_resp.text.lower()

        q_map = {q["id"]: q for q in client.get(f"/api/exams/{exam_id}").json()["questions"]}
        assert q_map[q_spec_id]["figure_status"] == "svg_generated"

        # 统计图导出 PNG
        spec_png = client.post(
            "/api/figures/plot-spec",
            json={
                "owner_type": "question",
                "owner_id": q_spec_id,
                "output_format": "png",
                "caption": "成绩柱状图",
                "spec": {
                    "kind": "stat",
                    "chart_type": "bar",
                    "title": "单元成绩分布",
                    "labels": ["A", "B", "C"],
                    "values": [12, 18, 8],
                },
            },
        )
        assert spec_png.status_code == 200
        spec_png_id = spec_png.json()["id"]
        assert spec_png.json()["file_path"]
        assert client.get(f"/api/figures/{spec_png_id}/file").content.startswith(b"\x89PNG")
        q_map = {q["id"]: q for q in client.get(f"/api/exams/{exam_id}").json()["questions"]}
        assert q_map[q_spec_id]["figure_status"] == "uploaded"

        # 恶意表达式拦截返回 400 + PLOT_SANDBOX_ERROR
        bad_expr = client.post(
            "/api/figures/plot-spec",
            json={
                "owner_type": "question",
                "owner_id": q_spec_id,
                "spec": {
                    "kind": "function",
                    "x_min": -2,
                    "x_max": 2,
                    "curves": [{"expr": "__import__('os').system('id')"}],
                },
            },
        )
        assert bad_expr.status_code == 400
        assert bad_expr.json()["code"] == "PLOT_SANDBOX_ERROR"

        # 4. 受控脚本绘图 POST /api/figures/plot-script
        safe_script = (
            "import numpy as np\n"
            "import matplotlib.pyplot as plt\n"
            "fig, ax = plt.subplots()\n"
            "x = np.linspace(-2, 2, 100)\n"
            "y = x ** 2\n"
            "ax.plot(x, y, label='y=x^2')\n"
            "ax.legend()\n"
            "ax.set_title('二次函数')\n"
        )
        script_ok = client.post(
            "/api/figures/plot-script",
            json={
                "owner_type": "question",
                "owner_id": q_script_id,
                "output_format": "svg",
                "caption": "抛物线图像",
                "script": safe_script,
            },
        )
        assert script_ok.status_code == 200
        script_asset_id = script_ok.json()["id"]
        assert "<svg" in script_ok.json()["svg_content"]
        assert client.get(f"/api/figures/{script_asset_id}/file").headers["content-type"].startswith(
            "image/svg+xml"
        )

        # 恶意脚本拦截返回 400 + PLOT_SANDBOX_ERROR（必须不被 ValueError 抢占）
        for evil_code in ("import os\nos.system('whoami')", "open('/etc/passwd').read()"):
            evil_resp = client.post(
                "/api/figures/plot-script",
                json={
                    "owner_type": "question",
                    "owner_id": q_script_id,
                    "script": evil_code,
                },
            )
            assert evil_resp.status_code == 400
            assert evil_resp.json()["code"] == "PLOT_SANDBOX_ERROR"

        # 删除 q_script 配图后，figure_status 正确回落为 needs_manual_image
        assert client.delete(f"/api/figures/{script_asset_id}").status_code == 200
        q_map = {q["id"]: q for q in client.get(f"/api/exams/{exam_id}").json()["questions"]}
        assert q_map[q_script_id]["figure_status"] == "needs_manual_image"


def test_topic_reviews_crud_rollback_and_export_endpoints(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """验证跨单元总复习专题生成、跨科拦截、列表/详情/修订/回滚/删除与导出路由。"""
    _clear_learneasy_env(monkeypatch)
    cfg_path = _write_test_settings_yaml(tmp_path)

    def _llm_handler(request: httpx.Request) -> httpx.Response:
        # 故意在 mindmap_mermaid 中返回危险 <script> 标签，验证 Mermaid 守卫安全回退
        payload = {
            "mindmap_mermaid": "flowchart TD\n    A[总复习] --> B[<script>alert(1)</script>]",
            "cross_unit_themes": [
                {
                    "title": "数与式综合专题",
                    "summary": "串联有理数运算与整式加减",
                    "unit_titles": ["有理数", "整式的加减"],
                    "core_ideas": ["符号法则", "合并同类项"],
                }
            ],
            "key_connections": [
                {
                    "title": "数式通性",
                    "from_topic": "有理数乘法分配律",
                    "to_topic": "整式去括号法则",
                    "connection": "均遵循乘法对加法的分配律 $a(b+c)=ab+ac$。",
                }
            ],
            "high_freq_pitfalls": [
                {
                    "title": "去括号漏变号",
                    "misconception": "括号前为负号时仅改变首项符号",
                    "correction": "括号内每一项均需变号",
                }
            ],
            "exam_sprint_strategy": [
                {
                    "title": "基础计算零失误训练",
                    "phase": "第一轮",
                    "action_plan": "每日限时 10 分钟完成混合运算训练",
                }
            ],
            "tianjin_exam_tips": ["天津期中试卷第 19 题常考整式化简求值"],
        }
        return httpx.Response(
            200,
            json={
                "model": "mock-gen",
                "choices": [{"message": {"role": "assistant", "content": json.dumps(payload, ensure_ascii=False)}}],
                "usage": {"prompt_tokens": 15, "completion_tokens": 25, "total_tokens": 40},
            },
        )

    llm_client = httpx.AsyncClient(transport=httpx.MockTransport(_llm_handler))
    container = AppContainer.from_config(cfg_path, llm_http_client=llm_client)
    app = create_app(container=container)

    math_pdf1 = _build_pdf_bytes(
        ["第一单元 有理数及其四则运算概念与绝对值性质详解。"],
        bookmarks=[[1, "第一单元 有理数", 1]],
    )
    math_pdf2 = _build_pdf_bytes(
        ["第二单元 整式的加减与去括号合并同类项法则讲解。"],
        bookmarks=[[1, "第二单元 整式的加减", 1]],
    )
    phy_pdf = _build_pdf_bytes(
        ["第一章 机械运动与参照物基本概念。"],
        bookmarks=[[1, "第一章 机械运动", 1]],
    )

    with TestClient(app) as client:
        tb_m1 = client.post(
            "/api/textbooks/upload",
            files={"file": ("m1.pdf", math_pdf1, "application/pdf")},
            data={"title": "七上数学一", "stage": "junior", "grade": "七年级", "subject": "数学"},
        ).json()["id"]
        tb_m2 = client.post(
            "/api/textbooks/upload",
            files={"file": ("m2.pdf", math_pdf2, "application/pdf")},
            data={"title": "七上数学二", "stage": "junior", "grade": "七年级", "subject": "数学"},
        ).json()["id"]
        tb_p = client.post(
            "/api/textbooks/upload",
            files={"file": ("p1.pdf", phy_pdf, "application/pdf")},
            data={"title": "八上物理", "stage": "junior", "grade": "八年级", "subject": "物理"},
        ).json()["id"]

        u_m1 = client.post(f"/api/textbooks/{tb_m1}/toc/bookmarks").json()["items"][0]["id"]
        u_m2 = client.post(f"/api/textbooks/{tb_m2}/toc/bookmarks").json()["items"][0]["id"]
        u_p1 = client.post(f"/api/textbooks/{tb_p}/toc/bookmarks").json()["items"][0]["id"]

        assert client.post(f"/api/units/{u_m1}/parse", params={"sync": "true"}).status_code == 200
        assert client.post(f"/api/units/{u_m2}/parse", params={"sync": "true"}).status_code == 200

        # 1. 跨学科混选必须报错 400
        bad_cross = client.post(
            "/api/topic-reviews",
            json={
                "title": "跨科非法专题",
                "stage": "junior",
                "grade": "七年级",
                "subject": "数学",
                "unit_ids": [u_m1, u_p1],
            },
        )
        assert bad_cross.status_code == 400

        # 2. 正常生成跨册总复习专题
        create_resp = client.post(
            "/api/topic-reviews",
            json={
                "title": "七年级数学期中总复习专题",
                "stage": "junior",
                "grade": "七年级",
                "subject": "数学",
                "unit_ids": [u_m1, u_m2],
            },
        )
        assert create_resp.status_code == 200
        review = create_resp.json()
        review_id = review["id"]
        assert review["version"] == 1
        assert "<script" not in review["sections"]["mindmap_mermaid"].lower()

        # 3. 列表与详情查询
        list_resp = client.get("/api/topic-reviews", params={"stage": "junior", "subject": "数学"})
        assert list_resp.status_code == 200
        assert list_resp.json()["total"] == 1
        assert list_resp.json()["items"][0]["id"] == review_id

        detail_resp = client.get(f"/api/topic-reviews/{review_id}")
        assert detail_resp.status_code == 200
        assert detail_resp.json()["title"] == "七年级数学期中总复习专题"
        assert client.get("/api/topic-reviews/missing-review-id").status_code == 404

        # 4. 在线修订、回滚与导出 Markdown
        edited_sections = dict(review["sections"])
        edited_sections["tianjin_exam_tips"] = ["教师修订：期中压轴必练绝对值分类讨论"]
        upd_resp = client.put(
            f"/api/topic-reviews/{review_id}",
            json={"title": "七上数学期中冲刺专题（教师修订版）", "sections": edited_sections},
        )
        assert upd_resp.status_code == 200
        assert upd_resp.json()["version"] == 2
        assert upd_resp.json()["is_user_edited"] is True
        assert upd_resp.json()["title"] == "七上数学期中冲刺专题（教师修订版）"

        rb_resp = client.post(f"/api/topic-reviews/{review_id}/rollback")
        assert rb_resp.status_code == 200
        assert rb_resp.json()["version"] == 3
        assert rb_resp.json()["title"] == "七年级数学期中总复习专题"
        assert rb_resp.json()["sections"]["tianjin_exam_tips"] == ["天津期中试卷第 19 题常考整式化简求值"]

        # 再次无快照回滚返回 400
        assert client.post(f"/api/topic-reviews/{review_id}/rollback").status_code == 400

        exp_md = client.get(f"/api/topic-reviews/{review_id}/export", params={"format": "md"})
        assert exp_md.status_code == 200
        assert exp_md.headers["content-type"].startswith("text/markdown")
        assert "七年级数学期中总复习专题" in exp_md.text
        assert "数与式综合专题" in exp_md.text

        # 5. 删除专题后，详情、修订、导出与再次删除均返回 404
        del_resp = client.delete(f"/api/topic-reviews/{review_id}")
        assert del_resp.status_code == 200
        assert del_resp.json() == {"deleted": True, "id": review_id}
        assert client.get(f"/api/topic-reviews/{review_id}").status_code == 404
        assert client.get(f"/api/topic-reviews/{review_id}/export").status_code == 404
        assert client.delete(f"/api/topic-reviews/{review_id}").status_code == 404


def test_exam_generate_with_bank_mix_and_export_a3_answer_sheet(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """验证题库混排组卷、无体一期兼容以及 A3 双栏 PDF 与答题卡 PDF 导出路由参数透传。"""
    _clear_learneasy_env(monkeypatch)
    cfg_path = _write_test_settings_yaml(tmp_path)
    captured_prompts: list[str] = []

    def _llm_handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        user_msg = str(body["messages"][-1]["content"])
        captured_prompts.append(user_msg)

        # 提取期望生成的 item_no 数量（无体生成 2 道，混排 50% 生成 1 道）
        item_nos = re.findall(r'item_no="([^"]+)"', user_msg)
        items_out = [
            {
                "item_no": no,
                "question_type": "single_choice",
                "score": 5.0,
                "difficulty": "easy",
                "knowledge_tags": ["一元一次方程"],
                "stem_md": f"AI 原创第 {no} 题：若 $x + 2 = 7$，则 $x = $（ ）。",
                "options": ["A. 3", "B. 4", "C. 5", "D. 6"],
                "answer_md": "C",
                "analysis_md": "移项得 $x = 5$。",
                "scoring_rubric_md": "选对得 5 分。",
                "figure_status": "none",
                "figure_hint": "",
            }
            for no in (item_nos or ["1", "2"])
        ]
        return httpx.Response(
            200,
            json={
                "model": "mock-gen",
                "choices": [
                    {
                        "message": {
                            "role": "assistant",
                            "content": json.dumps({"items": items_out}, ensure_ascii=False),
                        }
                    }
                ],
                "usage": {"prompt_tokens": 20, "completion_tokens": 30, "total_tokens": 50},
            },
        )

    llm_client = httpx.AsyncClient(transport=httpx.MockTransport(_llm_handler))
    container = AppContainer.from_config(cfg_path, llm_http_client=llm_client)
    app = create_app(container=container)

    pdf_bytes = _build_pdf_bytes(
        ["第一单元 一元一次方程 等式性质与移项法则详解。"],
        bookmarks=[[1, "第一单元 一元一次方程", 1]],
    )

    with TestClient(app) as client:
        # 1. 向题库写入 1 道天津真题单选
        bank_resp = client.post(
            "/api/bank/questions",
            json={
                "stage": "junior",
                "grade": "七年级",
                "subject": "数学",
                "unit_tag": "一元一次方程",
                "source_origin": "tj_real_exam",
                "exam_year": "2024",
                "district": "天津",
                "question_type": "single_choice",
                "difficulty": "easy",
                "stem_md": "天津真题样本：已知 $3x - 6 = 0$，则 $x$ 的值为（ ）。",
                "options": ["A. 1", "B. 2", "C. 3", "D. 4"],
                "answer_md": "B",
                "analysis_md": "移项解得 $x = 2$。",
                "knowledge_tags": ["一元一次方程"],
            },
        )
        assert bank_resp.status_code == 200
        bank_id = bank_resp.json()["id"]

        tb_id = client.post(
            "/api/textbooks/upload",
            files={"file": ("m7.pdf", pdf_bytes, "application/pdf")},
            data={"title": "七上数学", "stage": "junior", "subject": "数学"},
        ).json()["id"]
        unit_id = client.post(f"/api/textbooks/{tb_id}/toc/bookmarks").json()["items"][0]["id"]
        assert client.post(f"/api/units/{unit_id}/parse", params={"sync": "true"}).status_code == 200

        exam_id = client.post(
            "/api/exams",
            json={
                "title": "混排组卷与A3导出测试卷",
                "stage": "junior",
                "grade": "七年级",
                "subject": "数学",
                "exam_type": "unit",
                "unit_ids": [unit_id],
                "blueprint": {
                    "id": "bp_mix_export",
                    "name": "混排测试微卷",
                    "stage": "junior",
                    "subject": "数学",
                    "exam_type": "unit",
                    "total_score": 10.0,
                    "duration_minutes": 15,
                    "difficulty_ratio": {"easy": 1.0, "medium": 0.0, "hard": 0.0},
                    "sections": [
                        {
                            "title": "选择题",
                            "question_type": "single_choice",
                            "count": 2,
                            "score_per_question": 5.0,
                        }
                    ],
                },
            },
        ).json()["id"]

        spec_resp = client.put(
            f"/api/exams/{exam_id}/spec",
            json={
                "items": [
                    {
                        "item_no": "1",
                        "section_index": 0,
                        "section_title": "选择题",
                        "question_type": "single_choice",
                        "score": 5.0,
                        "difficulty": "easy",
                        "textbook_id": tb_id,
                        "unit_id": unit_id,
                        "knowledge_point": "一元一次方程",
                    },
                    {
                        "item_no": "2",
                        "section_index": 0,
                        "section_title": "选择题",
                        "question_type": "single_choice",
                        "score": 5.0,
                        "difficulty": "easy",
                        "textbook_id": tb_id,
                        "unit_id": unit_id,
                        "knowledge_point": "一元一次方程",
                    },
                ]
            },
        )
        assert spec_resp.status_code == 200

        # 2. 一期兼容：无请求体调用 POST /api/exams/{exam_id}/generate
        compat_gen = client.post(f"/api/exams/{exam_id}/generate")
        assert compat_gen.status_code == 200
        compat_tid = compat_gen.json()["task_id"]
        with client.stream("GET", f"/api/tasks/{compat_tid}/events") as stream:
            compat_events = _parse_sse_events("".join(stream.iter_text()))
        assert compat_events[-1]["data"]["status"] == "completed"
        compat_qs = client.get(f"/api/exams/{exam_id}").json()["questions"]
        assert all(q["source_bank_id"] is None for q in compat_qs)

        # 3. 非法混排比例立即返回 422 VALIDATION_ERROR（含 Pydantic ValueError 安全序列化）
        bad_mix = client.post(
            f"/api/exams/{exam_id}/generate",
            json={"bank_mix": {"bank_mix_ratio": 1.5}},
        )
        assert bad_mix.status_code == 422
        assert bad_mix.json()["code"] == "VALIDATION_ERROR"
        assert "0.0 至 1.0" in bad_mix.json()["message"]

        # 4. 带 bank_mix 混排参数调用生成（50% 抽题 = 1 题命中题库 + 1 题 AI 生成并注入风格样本）
        captured_prompts.clear()
        mix_gen = client.post(
            f"/api/exams/{exam_id}/generate",
            json={
                "bank_mix": {
                    "bank_mix_ratio": 0.5,
                    "prefer_real_exam": True,
                    "avoid_history_duplicates": True,
                    "inject_style_samples": True,
                    "max_style_samples": 3,
                }
            },
        )
        assert mix_gen.status_code == 200
        mix_tid = mix_gen.json()["task_id"]
        with client.stream("GET", f"/api/tasks/{mix_tid}/events") as stream:
            mix_events = _parse_sse_events("".join(stream.iter_text()))
        assert mix_events[-1]["data"]["status"] == "completed"

        detail = client.get(f"/api/exams/{exam_id}").json()
        qs = detail["questions"]
        assert len(qs) == 2
        assert qs[0]["source_bank_id"] == bank_id
        assert qs[0]["audit_status"] == "passed"
        assert qs[1]["source_bank_id"] is None
        assert captured_prompts
        assert "天津真题命题风格参考" in captured_prompts[-1]
        assert client.get(f"/api/bank/questions/{bank_id}").json()["used_count"] == 1

        # 5. 导出 A3 横向双栏学生 PDF 与 A4 配套答题卡 PDF，及非法组合拦截
        exp_a3 = client.get(
            f"/api/exams/{exam_id}/export",
            params={"format": "pdf", "variant": "student", "layout": "a3_double"},
        )
        assert exp_a3.status_code == 200
        assert exp_a3.headers["content-type"].startswith("application/pdf")
        with pymupdf.open(stream=exp_a3.content, filetype="pdf") as a3_doc:
            assert a3_doc.page_count >= 1
            first_rect = a3_doc[0].rect
            assert first_rect.width > first_rect.height  # 横向 A3

        exp_sheet = client.get(
            f"/api/exams/{exam_id}/export",
            params={"format": "pdf", "variant": "answer_sheet", "layout": "a4"},
        )
        assert exp_sheet.status_code == 200
        assert exp_sheet.headers["content-type"].startswith("application/pdf")
        with pymupdf.open(stream=exp_sheet.content, filetype="pdf") as sheet_doc:
            sheet_text = "\n".join(p.get_text("text") for p in sheet_doc)
        assert "选择题填涂区" in sheet_text
        assert "移项解得" not in sheet_text

        for bad_params in (
            {"format": "md", "variant": "answer_sheet"},
            {"format": "docx", "variant": "student", "layout": "a3_double"},
            {"format": "pdf", "variant": "answer_sheet", "layout": "a3_double"},
        ):
            bad_exp = client.get(f"/api/exams/{exam_id}/export", params=bad_params)
            assert bad_exp.status_code == 400
            assert bad_exp.json()["code"] == "EXPORTER_INVALID_ARGUMENT"


def test_ocr_plugin_settings_secrets_masking_and_error_mapping(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """验证 OCR 插件配置、凭据掩码脱敏、HTTP 客户端注入与 OcrPluginError 状态码映射。"""
    _clear_learneasy_env(monkeypatch)
    cfg_path = _write_test_settings_yaml(tmp_path)
    ocr_secret = "ocr-secret-tj-2026-xyz"
    observed_auth_headers: list[str] = []

    def _ocr_handler(request: httpx.Request) -> httpx.Response:
        observed_auth_headers.append(request.headers.get("authorization", ""))
        if str(request.url).endswith("/fail"):
            # 模拟 OCR 上游报错并在返回体中意外带回请求头令牌，检验脱敏拦截
            return httpx.Response(500, text=f"Upstream error token={ocr_secret}")
        return httpx.Response(
            200,
            json={"markdown_content": "# MinerU 识别结果\n\n解方程：$x^2 = 9$", "has_figures": False},
        )

    mock_ocr_client = httpx.AsyncClient(transport=httpx.MockTransport(_ocr_handler))
    container = AppContainer.from_config(cfg_path, ocr_http_client=mock_ocr_client)
    app = create_app(container=container)

    scan_pdf = _build_scan_pdf_bytes()

    with TestClient(app) as client:
        # 1. 严禁通过普通 /api/settings 写入 parser.ocr.api_token
        bad_set = client.put(
            "/api/settings",
            json={"parser": {"ocr": {"api_token": ocr_secret}}},
        )
        assert bad_set.status_code == 400

        # 2. 通过 /api/settings/secrets 安全保存并在 /api/settings 严格掩码脱敏
        sec_resp = client.put(
            "/api/settings/secrets",
            json={"parser.ocr.api_token": ocr_secret},
        )
        assert sec_resp.status_code == 200
        assert ocr_secret not in json.dumps(sec_resp.json(), ensure_ascii=False)

        upd_resp = client.put(
            "/api/settings",
            json={
                "parser": {
                    "provider": "ocr",
                    "ocr": {
                        "engine_type": "mineru",
                        "endpoint_url": "",
                        "timeout_seconds": 15.0,
                    },
                }
            },
        )
        assert upd_resp.status_code == 200
        get_body = client.get("/api/settings").json()
        assert ocr_secret not in json.dumps(get_body, ensure_ascii=False)
        assert get_body["parser"]["provider"] == "ocr"
        assert get_body["parser"]["ocr"]["engine_type"] == "mineru"
        assert "****" in get_body["parser"]["ocr"]["api_token"]

        # 上传扫描版 PDF
        tb_id = client.post(
            "/api/textbooks/upload",
            files={"file": ("scan.pdf", scan_pdf, "application/pdf")},
            data={"title": "扫描测试教材", "stage": "junior", "subject": "数学"},
        ).json()["id"]

        # 3. OCR 端点未配置时重解扫描页 -> OcrPluginError 映射 HTTP 400 + OCR_PLUGIN_ERROR
        unconfigured_resp = client.post(
            f"/api/textbooks/{tb_id}/pages/1/reparse",
            params={"mode": "vlm"},
        )
        assert unconfigured_resp.status_code == 400
        assert unconfigured_resp.json()["code"] == "OCR_PLUGIN_ERROR"

        # 4. 配置故障端点 -> HTTP 502 + OCR_PLUGIN_ERROR 且响应绝不泄露明文 token
        client.put(
            "/api/settings",
            json={"parser": {"ocr": {"endpoint_url": "http://127.0.0.1:19888/ocr/fail"}}},
        )
        fail_resp = client.post(
            f"/api/textbooks/{tb_id}/pages/1/reparse",
            params={"mode": "vlm"},
        )
        assert fail_resp.status_code == 502
        fail_body = fail_resp.json()
        assert fail_body["code"] == "OCR_PLUGIN_ERROR"
        assert ocr_secret not in json.dumps(fail_body, ensure_ascii=False)

        # 5. 配置正常端点 -> 路由至 LocalOcrHttpParser 成功解析并携带 Bearer Token
        client.put(
            "/api/settings",
            json={"parser": {"ocr": {"endpoint_url": "http://127.0.0.1:19888/ocr/ok"}}},
        )
        ok_resp = client.post(
            f"/api/textbooks/{tb_id}/pages/1/reparse",
            params={"mode": "vlm"},
        )
        assert ok_resp.status_code == 200
        parsed_page = ok_resp.json()
        assert parsed_page["parser_type"] == "ocr"
        assert "MinerU 识别结果" in parsed_page["markdown_content"]
        assert observed_auth_headers[-1] == f"Bearer {ocr_secret}"
