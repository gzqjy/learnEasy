"""Task 11 单元测试：FastAPI 完整 REST + SSE 路由层、依赖装配、脱敏与状态码契约。"""

from __future__ import annotations

import io
import json
import logging
import os
import threading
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


def _build_pdf_bytes(
    pages: list[str],
    *,
    bookmarks: list[tuple[int, str, int]] | None = None,
) -> bytes:
    """使用 PyMuPDF 构造带真实文本层与可选原生书签的测试 PDF 字节流。"""
    doc = pymupdf.open()
    try:
        for text in pages:
            page = doc.new_page()
            page.insert_text((72, 72), text, fontsize=12)
        if bookmarks:
            doc.set_toc(bookmarks)
        return doc.tobytes()
    finally:
        doc.close()


def _build_png_bytes() -> bytes:
    """生成合法 PNG 二进制测试图片。"""
    svg = (
        b'<svg xmlns="http://www.w3.org/2000/svg" width="80" height="60" viewBox="0 0 80 60">'
        b'<rect x="2" y="2" width="76" height="56" fill="#ffffff" stroke="#1e293b"/>'
        b'<line x1="10" y1="50" x2="70" y2="10" stroke="#2563eb" stroke-width="2"/>'
        b"</svg>"
    )
    doc = pymupdf.open(stream=svg, filetype="svg")
    try:
        return doc[0].get_pixmap(dpi=120).tobytes("png")
    finally:
        doc.close()


def _write_test_settings_yaml(
    tmp_path: Path,
    *,
    llm_base_url: str = "http://127.0.0.1:19999/v1",
    llm_model: str = "mock-gpt",
    zxx_overrides: dict[str, Any] | None = None,
) -> Path:
    """在临时目录生成隔离的测试配置文件（零硬编码生产路径）。"""
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    db_path = data_dir / "learneasy.db"
    secrets_path = data_dir / "secrets.json"
    local_import_dir = data_dir / "local_imports"
    export_dir = data_dir / "exports"
    ref_docx_path = data_dir / "templates" / "reference.docx"

    zxx_cfg: dict[str, Any] = {
        "version_url": "http://127.0.0.1:19998/version/data_version.json",
        "catalog_base_url": "http://127.0.0.1:19998/part",
        "detail_url_template": "http://127.0.0.1:19998/resources/{content_id}/detail.json",
        "pdf_url_template": "http://127.0.0.1:19998/assets/{content_id}/pdf.pdf",
        "preview_url_template": "https://basic.smartedu.cn/tchMaterial/detail?contentId={content_id}",
        "timeout_seconds": 5.0,
        "user_agent": "LearnEasy-Test/1.0",
    }
    if zxx_overrides:
        zxx_cfg.update(zxx_overrides)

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
        "zxx_platform": zxx_cfg,
        "parser": {
            "toc_scan_pages": 6,
            "render_dpi": 120,
            "min_text_chars_per_page": 10,
            "max_image_coverage_ratio": 0.55,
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
            "blank_lines_essay": 14,
            "chrome_timeout_seconds": 45,
            "katex_asset_dir": str(_REAL_KATEX_DIR),
            "reference_docx_path": str(ref_docx_path),
        },
    }
    cfg_path = tmp_path / "settings.yaml"
    cfg_path.write_text(yaml.safe_dump(payload, allow_unicode=True), encoding="utf-8")
    return cfg_path


def _parse_sse_events(raw_text: str) -> list[dict[str, Any]]:
    """解析标准 SSE 文本块为事件列表。"""
    events: list[dict[str, Any]] = []
    current_event = "message"
    data_lines: list[str] = []

    for line in raw_text.splitlines():
        if line == "":
            if data_lines:
                raw_data = "\n".join(data_lines)
                events.append(
                    {
                        "event": current_event,
                        "data": json.loads(raw_data),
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


def test_settings_endpoints_mask_secrets_and_report_toolchain(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """验证设置脱敏、环境变量锁、工具链探测与天津配置覆写/重置/导入导出接口。"""
    _clear_learneasy_env(monkeypatch)
    env_locked_key = "sk-env-locked-super-secret-998877"
    monkeypatch.setenv("LEARNEASY_LLM__VISION__API_KEY", env_locked_key)

    cfg_path = _write_test_settings_yaml(tmp_path)

    def _llm_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "model": "mock-gpt",
                "choices": [{"message": {"role": "assistant", "content": "OK"}}],
                "usage": {"prompt_tokens": 5, "completion_tokens": 2, "total_tokens": 7},
            },
        )

    mock_http = httpx.AsyncClient(transport=httpx.MockTransport(_llm_handler))
    container = AppContainer.from_config(cfg_path, llm_http_client=mock_http)
    app = create_app(container=container)

    with TestClient(app) as client:
        # 1. 写入敏感凭据（含试图覆写被环境变量锁定的 vision api_key）
        secret_default = "sk-default-plain-secret-123456"
        secret_cookie = "SESSION=plain_cookie_value_abcdef9876"
        put_sec_resp = client.put(
            "/api/settings/secrets",
            json={
                "llm.default.api_key": secret_default,
                "llm.vision.api_key": "sk-should-not-override-env",
                "zxx_platform.cookie": secret_cookie,
            },
        )
        assert put_sec_resp.status_code == 200
        sec_body = put_sec_resp.json()
        sec_dump = json.dumps(sec_body, ensure_ascii=False)
        assert secret_default not in sec_dump
        assert secret_cookie not in sec_dump
        assert env_locked_key not in sec_dump
        assert "sk-should-not-override-env" not in sec_dump
        assert "llm.vision.api_key" in sec_body["locked_fields"]

        # 2. 读取设置视图同样严格脱敏并返回 locked_fields
        get_resp = client.get("/api/settings")
        assert get_resp.status_code == 200
        get_body = get_resp.json()
        get_dump = json.dumps(get_body, ensure_ascii=False)
        assert secret_default not in get_dump
        assert secret_cookie not in get_dump
        assert env_locked_key not in get_dump
        assert "****" in get_body["llm"]["default"]["api_key"]
        assert "****" in get_body["zxx_platform"]["cookie"]
        assert "llm.vision.api_key" in get_body["locked_fields"]

        # 3. 更新非敏感设置与测试 LLM 连通性
        upd_resp = client.put(
            "/api/settings",
            json={"parser": {"render_dpi": 200}},
        )
        assert upd_resp.status_code == 200
        assert upd_resp.json()["parser"]["render_dpi"] == 200

        test_llm_resp = client.post("/api/settings/llm/test/generation")
        assert test_llm_resp.status_code == 200
        assert test_llm_resp.json()["ok"] is True

        # 4. 删除单个凭据键
        del_sec_resp = client.delete("/api/settings/secrets/zxx_platform.cookie")
        assert del_sec_resp.status_code == 200
        assert del_sec_resp.json()["zxx_platform"]["cookie"] == ""

        # 5. 工具链自检：验证真实 pandoc 与离线 katex 可用，且结构包含 chrome 字段
        tc_resp = client.get("/api/settings/toolchain")
        assert tc_resp.status_code == 200
        tc_body = tc_resp.json()
        assert tc_body["pandoc"]["available"] is True
        assert tc_body["katex"]["available"] is True
        assert "chrome" in tc_body
        assert "available" in tc_body["chrome"]

        # 6. 天津教材版本与试卷蓝图覆写、重置、导出与导入
        ver_resp = client.get("/api/tianjin/versions", params={"stage": "junior", "subject": "数学"})
        assert ver_resp.status_code == 200
        ver_items = ver_resp.json()["items"]
        assert len(ver_items) >= 1

        first_ver = dict(ver_items[0])
        first_ver["publisher_version"] = "测试自定义版"
        ovr_resp = client.put("/api/tianjin/versions/override", json=first_ver)
        assert ovr_resp.status_code == 200
        assert ovr_resp.json()["publisher_version"] == "测试自定义版"

        bp_resp = client.get("/api/tianjin/blueprints", params={"stage": "junior", "subject": "数学"})
        assert bp_resp.status_code == 200
        bps = bp_resp.json()["items"]
        assert len(bps) >= 1

        custom_bp = dict(bps[0])
        custom_bp["id"] = "custom_api_test_bp"
        custom_bp["name"] = "API 测试定制蓝图"
        save_bp_resp = client.post("/api/tianjin/blueprints", json=custom_bp)
        assert save_bp_resp.status_code == 200
        assert save_bp_resp.json()["is_custom"] is True

        export_resp = client.get("/api/tianjin/export")
        assert export_resp.status_code == 200
        bundle = export_resp.json()
        assert len(bundle["version_overrides"]) == 1
        assert len(bundle["custom_blueprints"]) == 1

        reset_ver_resp = client.post("/api/tianjin/versions/reset")
        assert reset_ver_resp.status_code == 200
        assert reset_ver_resp.json()["reset_count"] == 1

        reset_bp_resp = client.post("/api/tianjin/blueprints/reset")
        assert reset_bp_resp.status_code == 200
        assert reset_bp_resp.json()["reset_count"] == 1

        import_resp = client.post("/api/tianjin/import", json=bundle)
        assert import_resp.status_code == 200
        assert import_resp.json()["version_overrides"] == 1
        assert import_resp.json()["custom_blueprints"] == 1


def test_textbook_upload_toc_and_preflight_endpoints(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """验证 PDF 上传、原生书签切分、单页修订、平台合规降级响应以及同科/跨科组卷前置校验。"""
    _clear_learneasy_env(monkeypatch)
    cfg_path = _write_test_settings_yaml(tmp_path)
    container = AppContainer.from_config(cfg_path)
    app = create_app(container=container)

    math_pdf = _build_pdf_bytes(
        [
            "第1页 第一单元 一元一次方程 正文内容足够长用于纯文本识别验证。",
            "第2页 一元一次方程求解步骤与典型例题汇总说明。",
            "第3页 第二单元 整式的加减 后续尚未讲授的章节内容。",
        ],
        bookmarks=[
            [1, "第一单元 一元一次方程", 1],
            [1, "第二单元 整式的加减", 3],
        ],
    )
    physics_pdf = _build_pdf_bytes(
        [
            "第1页 第一章 机械运动 长度与时间的测量基础概念。",
            "第2页 速度计算与匀速直线运动图像分析。",
        ],
        bookmarks=[[1, "第一章 机械运动", 1]],
    )

    with TestClient(app) as client:
        # 1. 上传数学与物理两本教材
        math_up = client.post(
            "/api/textbooks/upload",
            files={"file": ("math_7a.pdf", math_pdf, "application/pdf")},
            data={
                "title": "七年级数学上册",
                "stage": "junior",
                "grade": "七年级",
                "term": "上册",
                "subject": "数学",
                "publisher_version": "人教版",
            },
        )
        assert math_up.status_code == 200
        math_tb = math_up.json()
        math_id = math_tb["id"]
        assert math_tb["page_count"] == 3

        phy_up = client.post(
            "/api/textbooks/upload",
            files={"file": ("physics_8a.pdf", physics_pdf, "application/pdf")},
            data={
                "title": "八年级物理上册",
                "stage": "junior",
                "grade": "八年级",
                "term": "上册",
                "subject": "物理",
                "publisher_version": "人教版",
            },
        )
        assert phy_up.status_code == 200
        phy_id = phy_up.json()["id"]

        # 2. 书签切分目录
        math_toc_resp = client.post(f"/api/textbooks/{math_id}/toc/bookmarks")
        assert math_toc_resp.status_code == 200
        math_units = math_toc_resp.json()["items"]
        assert len(math_units) == 2
        math_u1_id = math_units[0]["id"]
        assert math_units[0]["start_page"] == 1
        assert math_units[0]["end_page"] == 2

        phy_toc_resp = client.post(f"/api/textbooks/{phy_id}/toc/bookmarks")
        assert phy_toc_resp.status_code == 200
        phy_u1_id = phy_toc_resp.json()["items"][0]["id"]

        # 3. 渲染原页 PNG 与单页人工修订
        img_resp = client.get(f"/api/textbooks/{math_id}/pages/1/image")
        assert img_resp.status_code == 200
        assert img_resp.headers["content-type"].startswith("image/png")
        assert img_resp.content.startswith(b"\x89PNG")

        edit_page_resp = client.put(
            f"/api/textbooks/{math_id}/pages/1",
            json={"markdown_content": "# 第一单元 一元一次方程\n\n人工校对后内容：$2x + 1 = 5$"},
        )
        assert edit_page_resp.status_code == 200
        assert edit_page_resp.json()["quality_flag"] == "ok"

        pages_resp = client.get(f"/api/textbooks/{math_id}/pages", params={"unit_id": math_u1_id})
        assert pages_resp.status_code == 200
        assert len(pages_resp.json()["items"]) == 1

        # 4. 同科 preflight 成功并正确算出未学禁区（第二单元）与缺页统计
        ok_pre_resp = client.post(
            "/api/exams/preflight",
            json={"stage": "junior", "subject": "数学", "unit_ids": [math_u1_id]},
        )
        assert ok_pre_resp.status_code == 200
        pre_body = ok_pre_resp.json()
        assert pre_body["valid"] is True
        assert "第二单元 整式的加减" in pre_body["forbidden_future_topics"]
        assert pre_body["missing_text_pages"] == 1  # 第 1 页已修订落库，仅缺第 2 页

        # 5. 跨科 preflight 必须返回 400 且包含清晰中文错误
        bad_pre_resp = client.post(
            "/api/exams/preflight",
            json={"stage": "junior", "subject": "数学", "unit_ids": [math_u1_id, phy_u1_id]},
        )
        assert bad_pre_resp.status_code == 400
        assert "跨学科" in bad_pre_resp.json()["message"]

        # 6. 验证无平台凭据调用 /api/platform/download 时返回结构化 SourceAccessError（401 + preview_url + fallback_hint）
        dl_err_resp = client.post(
            "/api/platform/download",
            json={"content_id": "test-doc-001"},
        )
        assert dl_err_resp.status_code == 401
        dl_err_body = dl_err_resp.json()
        assert dl_err_body["code"] == "AUTH_MISSING"
        assert dl_err_body["preview_url"]
        assert dl_err_body["fallback_hint"]

        # 7. 验证不存在资源返回 404
        not_found_resp = client.get("/api/textbooks/non-existent-id-999")
        assert not_found_resp.status_code == 404


def test_exam_lifecycle_endpoints_and_export_headers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """验证创建试卷、保存细目表、编辑单题、防拆组调序报错 400 及导出响应头与防泄题剥离。"""
    _clear_learneasy_env(monkeypatch)
    cfg_path = _write_test_settings_yaml(tmp_path)
    container = AppContainer.from_config(cfg_path)
    app = create_app(container=container)

    pdf_bytes = _build_pdf_bytes(
        ["第一单元 阅读与单项选择基础测试教材正文内容。"],
        bookmarks=[[1, "第一单元 综合训练", 1]],
    )

    with TestClient(app) as client:
        up_resp = client.post(
            "/api/textbooks/upload",
            files={"file": ("english_8a.pdf", pdf_bytes, "application/pdf")},
            data={
                "title": "八年级英语上册",
                "stage": "junior",
                "grade": "八年级",
                "term": "上册",
                "subject": "英语",
            },
        )
        assert up_resp.status_code == 200
        tb_id = up_resp.json()["id"]

        toc_resp = client.post(f"/api/textbooks/{tb_id}/toc/bookmarks")
        assert toc_resp.status_code == 200
        unit_id = toc_resp.json()["items"][0]["id"]

        # 1. 创建试卷草稿（1 道独立单选 5 分 + 1 组 2 小题共享阅读 10 分，总分 15）
        blueprint = {
            "id": "bp_api_exam_test",
            "name": "API 测试英语微卷",
            "stage": "junior",
            "subject": "英语",
            "exam_type": "unit",
            "total_score": 15.0,
            "duration_minutes": 30,
            "difficulty_ratio": {"easy": 0.4, "medium": 0.4, "hard": 0.2},
            "sections": [
                {
                    "title": "综合选择与阅读",
                    "question_type": "mixed",
                    "count": 2,
                    "section_total_score": 15.0,
                    "is_grouped": False,
                }
            ],
        }
        create_resp = client.post(
            "/api/exams",
            json={
                "title": "八年级英语第一单元检测",
                "stage": "junior",
                "grade": "八年级",
                "subject": "英语",
                "exam_type": "unit",
                "unit_ids": [unit_id],
                "blueprint": blueprint,
            },
        )
        assert create_resp.status_code == 200
        exam_id = create_resp.json()["id"]

        # 2. 保存人工调整后的双向细目表
        spec_payload = {
            "items": [
                {
                    "item_no": "1",
                    "section_index": 0,
                    "section_title": "综合选择与阅读",
                    "question_type": "single_choice",
                    "is_grouped": False,
                    "is_listening": False,
                    "sub_question_count": 1,
                    "score": 5.0,
                    "difficulty": "easy",
                    "textbook_id": tb_id,
                    "unit_id": unit_id,
                    "knowledge_point": "一般现在时",
                },
                {
                    "item_no": "2",
                    "section_index": 0,
                    "section_title": "综合选择与阅读",
                    "question_type": "reading",
                    "is_grouped": True,
                    "is_listening": False,
                    "sub_question_count": 2,
                    "score": 10.0,
                    "difficulty": "medium",
                    "textbook_id": tb_id,
                    "unit_id": unit_id,
                    "knowledge_point": "细节理解",
                },
            ]
        }
        spec_resp = client.put(f"/api/exams/{exam_id}/spec", json=spec_payload)
        assert spec_resp.status_code == 200
        assert len(spec_resp.json()["items"]) == 2

        # 写入一个独立单题与一个包含 2 道子题的共享阅读题组供精编与调序测试
        q_single_id = uuid.uuid4().hex
        grp_id = uuid.uuid4().hex
        q_sub1_id = uuid.uuid4().hex
        q_sub2_id = uuid.uuid4().hex
        with container.db.connect() as conn:
            conn.execute(
                """
                INSERT INTO exam_question_groups (
                    id, exam_id, section_index, section_title, group_type,
                    title, material_md, listening_script_md, sort_order
                ) VALUES (?, ?, 0, '综合选择与阅读', 'reading', '短文阅读', 'Read the passage carefully.', '', 1)
                """,
                (grp_id, exam_id),
            )
            conn.execute(
                """
                INSERT INTO exam_questions (
                    id, exam_id, group_id, section_index, section_title, question_no,
                    question_type, score, difficulty, knowledge_tags_json, stem_md,
                    options_json, answer_md, analysis_md, scoring_rubric_md, sort_order
                ) VALUES (?, ?, NULL, 0, '综合选择与阅读', 1, 'single_choice', 5.0, 'easy', '["时态"]',
                          'He ____ to school every day.', '["A. go","B. goes","C. going","D. went"]',
                          'SECRET_ANS_B', 'SECRET_ANALYSIS_SINGLE', '答对得 5 分', 0)
                """,
                (q_single_id, exam_id),
            )
            conn.execute(
                """
                INSERT INTO exam_questions (
                    id, exam_id, group_id, section_index, section_title, question_no,
                    question_type, score, difficulty, knowledge_tags_json, stem_md,
                    options_json, answer_md, analysis_md, scoring_rubric_md, sort_order
                ) VALUES (?, ?, ?, 0, '综合选择与阅读', 2, 'single_choice', 5.0, 'medium', '["细节"]',
                          'What does the passage say?', '["A. One","B. Two","C. Three","D. Four"]',
                          'SECRET_ANS_A', 'SECRET_ANALYSIS_SUB1', '答对得 5 分', 0)
                """,
                (q_sub1_id, exam_id, grp_id),
            )
            conn.execute(
                """
                INSERT INTO exam_questions (
                    id, exam_id, group_id, section_index, section_title, question_no,
                    question_type, score, difficulty, knowledge_tags_json, stem_md,
                    options_json, answer_md, analysis_md, scoring_rubric_md, sort_order
                ) VALUES (?, ?, ?, 0, '综合选择与阅读', 3, 'single_choice', 5.0, 'medium', '["主旨"]',
                          'What is the main idea?', '["A. Alpha","B. Beta","C. Gamma","D. Delta"]',
                          'SECRET_ANS_C', 'SECRET_ANALYSIS_SUB2', '答对得 5 分', 1)
                """,
                (q_sub2_id, exam_id, grp_id),
            )

        # 3. 更新单题分值并验证联动总分重算
        upd_q_resp = client.put(
            f"/api/questions/{q_single_id}",
            json={"score": 6.0, "audit_status": "passed"},
        )
        assert upd_q_resp.status_code == 200
        assert upd_q_resp.json()["score"] == 6.0
        assert upd_q_resp.json()["exam_total_score"] == 16.0

        # 4. 非法调序：试图将属于材料题组的子题拆成独立 question 重排 -> 必须返回 400
        illegal_reorder = client.put(
            f"/api/exams/{exam_id}/sections/0/reorder",
            json={
                "ordered_entries": [
                    {"kind": "question", "id": q_sub1_id},
                    {"kind": "question", "id": q_single_id},
                    {"kind": "group", "id": grp_id},
                ]
            },
        )
        assert illegal_reorder.status_code == 400
        assert "拆散" in illegal_reorder.json()["message"]

        # 5. 合法调序：将材料题组整体移到单题之前，全卷题号重排为 1,2,3
        legal_reorder = client.put(
            f"/api/exams/{exam_id}/sections/0/reorder",
            json={
                "ordered_entries": [
                    {"kind": "group", "id": grp_id},
                    {"kind": "question", "id": q_single_id},
                ]
            },
        )
        assert legal_reorder.status_code == 200
        reordered_items = legal_reorder.json()["items"]
        assert reordered_items[0]["kind"] == "group"
        assert reordered_items[0]["questions"][0]["question_no"] == 1
        assert reordered_items[1]["question"]["question_no"] == 3

        # 6. 导出学生卷 Markdown 并验证 Content-Disposition、MIME 类型与防泄题剥离
        exp_student = client.get(
            f"/api/exams/{exam_id}/export",
            params={"format": "md", "variant": "student"},
        )
        assert exp_student.status_code == 200
        assert exp_student.headers["content-type"].startswith("text/markdown")
        content_disp = exp_student.headers.get("content-disposition", "")
        assert "attachment" in content_disp.lower()
        assert ".md" in content_disp.lower()
        md_text = exp_student.text
        assert "He ____ to school every day." in md_text
        assert "SECRET_ANS_B" not in md_text
        assert "SECRET_ANALYSIS_SINGLE" not in md_text

        # 7. 验证 SVG 配图 XSS 消毒拦截映射为 400
        bad_svg_resp = client.post(
            "/api/figures/svg",
            json={
                "owner_type": "question",
                "owner_id": q_single_id,
                "svg_content": "<!DOCTYPE foo><svg xmlns='http://www.w3.org/2000/svg'><script>alert(1)</script></svg>",
            },
        )
        assert bad_svg_resp.status_code == 400


def test_tasks_sse_stream_and_resume_endpoint(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """验证异步单元解析 SSE 实时事件流至终态，以及失败任务断点恢复接口。"""
    _clear_learneasy_env(monkeypatch)
    cfg_path = _write_test_settings_yaml(tmp_path)
    container = AppContainer.from_config(cfg_path)
    app = create_app(container=container)

    # 构造 2 页纯文本测试 PDF（切分在同一个单元内）
    pdf_bytes = _build_pdf_bytes(
        [
            "第1页 单元开头：代数式的概念与表示方法，正文内容充分超过阈值。",
            "第2页 单元进阶：列代数式与求代数式的值，同样满足纯文本字符要求。",
        ],
        bookmarks=[[1, "第一单元 代数式", 1]],
    )

    with TestClient(app) as client:
        up_resp = client.post(
            "/api/textbooks/upload",
            files={"file": ("algebra.pdf", pdf_bytes, "application/pdf")},
            data={"title": "代数专题", "stage": "junior", "subject": "数学"},
        )
        assert up_resp.status_code == 200
        tb_id = up_resp.json()["id"]

        toc_resp = client.post(f"/api/textbooks/{tb_id}/toc/bookmarks")
        assert toc_resp.status_code == 200
        unit_id = toc_resp.json()["items"][0]["id"]

        # 1. 提交异步解析任务并通过 SSE 流读取直到 completed 终态
        parse_resp = client.post(f"/api/units/{unit_id}/parse")
        assert parse_resp.status_code == 200
        task_id = parse_resp.json()["task_id"]

        with client.stream("GET", f"/api/tasks/{task_id}/events") as sse_resp:
            assert sse_resp.status_code == 200
            assert sse_resp.headers["content-type"].startswith("text/event-stream")
            raw_sse = "".join(sse_resp.iter_text())

        events = _parse_sse_events(raw_sse)
        assert len(events) >= 1
        assert all(ev["event"] == "task_update" for ev in events)
        assert events[-1]["data"]["status"] == "completed"
        assert events[-1]["data"]["progress_percent"] == 100.0

        task_detail = client.get(f"/api/tasks/{task_id}").json()
        assert task_detail["status"] == "completed"
        assert task_detail["result"]["total_pages"] == 2

        # 2. 注册一个可模拟“首轮失败 -> 恢复成功”的任务处理器验证 POST /api/tasks/{id}/resume
        state = {"attempt": 0}
        gate = threading.Event()

        async def _flaky_handler(ctx: Any, payload: dict[str, Any]) -> dict[str, Any]:
            state["attempt"] += 1
            if state["attempt"] == 1:
                ctx.update_progress(1, 2, "第一步已完成", checkpoint={"step1": True})
                raise RuntimeError("模拟临时上游超时")
            cp = ctx.get_checkpoint()
            assert cp.get("step1") is True
            ctx.update_progress(2, 2, "断点恢复执行成功", checkpoint={"step1": True, "step2": True})
            gate.set()
            return {"recovered": True, "echo": payload.get("tag")}

        container.task_manager.register_handler("test_flaky_job", _flaky_handler)
        flaky_task_id = container.task_manager.submit_task(
            "test_flaky_job",
            "target-1",
            {"tag": "ok"},
        )

        # 通过 SSE 等待首次失败终态
        with client.stream("GET", f"/api/tasks/{flaky_task_id}/events") as fail_sse:
            fail_raw = "".join(fail_sse.iter_text())
        fail_events = _parse_sse_events(fail_raw)
        assert fail_events[-1]["data"]["status"] == "failed"

        # 调用 resume 接口恢复执行，并通过 SSE 收到 completed 事件
        resume_resp = client.post(f"/api/tasks/{flaky_task_id}/resume")
        assert resume_resp.status_code == 200
        assert resume_resp.json()["task_id"] == flaky_task_id

        with client.stream("GET", f"/api/tasks/{flaky_task_id}/events") as ok_sse:
            ok_raw = "".join(ok_sse.iter_text())
        ok_events = _parse_sse_events(ok_raw)
        assert ok_events[-1]["data"]["status"] == "completed"
        assert gate.is_set()

        # 对已完成任务再次 resume 应返回 400
        bad_resume = client.post(f"/api/tasks/{flaky_task_id}/resume")
        assert bad_resume.status_code == 400

        # 3. 验证任务列表包含上述任务
        list_resp = client.get("/api/tasks")
        assert list_resp.status_code == 200
        listed_ids = {item["id"] for item in list_resp.json()["items"]}
        assert task_id in listed_ids
        assert flaky_task_id in listed_ids


def test_platform_sync_vlm_toc_and_textbook_delete_cascade(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """验证平台目录同步下载、403 结构化降级、目录页 VLM 切分、本地扫描与级联删除清理。"""
    _clear_learneasy_env(monkeypatch)
    cfg_path = _write_test_settings_yaml(tmp_path)

    sample_pdf = _build_pdf_bytes(
        [
            "封面页",
            "目录页 第一单元 走进科学 1",
            "第一单元 走进科学 课程正文内容非常丰富足够通过纯文本阈值判定。",
        ]
    )

    def _zxx_handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url.endswith("data_version.json"):
            return httpx.Response(200, json={"urls": "part_1.json"})
        if url.endswith("part_1.json"):
            return httpx.Response(
                200,
                json=[
                    {
                        "id": "zxx-math-7a",
                        "title": "人教版数学七年级上册",
                        "stage": "junior",
                        "grade": "七年级",
                        "term": "上册",
                        "subject": "数学",
                        "publisher_version": "人教版",
                        "tag_paths": ["初中/数学/人教版/七年级/上册"],
                    }
                ],
            )
        if "zxx-forbidden" in url:
            return httpx.Response(403, text="<html>captcha</html>")
        if "zxx-math-7a" in url:
            return httpx.Response(200, content=sample_pdf, headers={"content-type": "application/pdf"})
        return httpx.Response(404)

    def _llm_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "model": "mock-vision",
                "choices": [
                    {
                        "message": {
                            "role": "assistant",
                            "content": json.dumps(
                                {
                                    "units": [
                                        {"title": "第一单元 走进科学", "start_page": 1, "end_page": 1}
                                    ]
                                },
                                ensure_ascii=False,
                            ),
                        }
                    }
                ],
                "usage": {"prompt_tokens": 10, "completion_tokens": 10, "total_tokens": 20},
            },
        )

    zxx_client = httpx.AsyncClient(transport=httpx.MockTransport(_zxx_handler))
    llm_client = httpx.AsyncClient(transport=httpx.MockTransport(_llm_handler))
    container = AppContainer.from_config(
        cfg_path, llm_http_client=llm_client, zxx_http_client=zxx_client
    )
    app = create_app(container=container)

    with TestClient(app) as client:
        # 1. 平台目录同步与天津版本检索
        sync_resp = client.post("/api/platform/sync")
        assert sync_resp.status_code == 200
        assert sync_resp.json()["synced_count"] == 1

        cat_resp = client.get(
            "/api/platform/catalog",
            params={"stage": "junior", "subject": "数学", "only_tianjin_matched": "true"},
        )
        assert cat_resp.status_code == 200
        cat_items = cat_resp.json()["items"]
        assert len(cat_items) == 1
        assert cat_items[0]["tianjin_recommended"] is True

        # 2. 配置平台凭据后验证 403 降级结构与 200 成功下载
        client.put(
            "/api/settings/secrets",
            json={"zxx_platform.cookie": "SESS=valid_secret_cookie_12345"},
        )
        forbid_resp = client.post(
            "/api/platform/download", json={"content_id": "zxx-forbidden"}
        )
        assert forbid_resp.status_code == 403
        forbid_body = forbid_resp.json()
        assert forbid_body["code"] == "CAPTCHA_OR_FORBIDDEN"
        assert forbid_body["preview_url"]
        assert "valid_secret_cookie_12345" not in json.dumps(forbid_body)

        ok_dl = client.post("/api/platform/download", json={"content_id": "zxx-math-7a"})
        assert ok_dl.status_code == 200
        tb_id = ok_dl.json()["id"]
        saved_pdf_path = Path(ok_dl.json()["file_path"])
        assert saved_pdf_path.is_file()

        # 3. 缩略图初筛与目录页 VLM 切分（带偏移量 2：印刷第1页 -> 物理第3页）
        cand_resp = client.get(f"/api/textbooks/{tb_id}/toc/candidates")
        assert cand_resp.status_code == 200
        assert len(cand_resp.json()["items"]) == 3

        vlm_toc_resp = client.post(
            f"/api/textbooks/{tb_id}/toc/vlm",
            json={"page_nos": [2], "page_offset": 2},
        )
        assert vlm_toc_resp.status_code == 200
        units = vlm_toc_resp.json()["items"]
        assert units[0]["start_page"] == 3
        assert units[0]["end_page"] == 3

        # 4. 人工提交越界页码应返回 400 中文错误
        bad_units_resp = client.put(
            f"/api/textbooks/{tb_id}/units",
            json={"nodes": [{"level": "unit", "title": "越界", "start_page": 2, "end_page": 99}]},
        )
        assert bad_units_resp.status_code == 400

        # 5. 级联删除教材后清理磁盘 PDF，再查返回 404
        del_resp = client.delete(f"/api/textbooks/{tb_id}")
        assert del_resp.status_code == 200
        assert del_resp.json()["deleted"] is True
        assert not saved_pdf_path.exists()
        assert client.get(f"/api/textbooks/{tb_id}").status_code == 404


def test_knowledge_and_figures_lifecycle_endpoints(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """验证知识点同步/异步生成、在线修订、单步回滚、导出以及图片上传/获取/删除联动。"""
    _clear_learneasy_env(monkeypatch)
    cfg_path = _write_test_settings_yaml(tmp_path)

    def _llm_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "model": "mock-gen",
                "choices": [
                    {
                        "message": {
                            "role": "assistant",
                            "content": json.dumps(
                                {
                                    "mindmap_mermaid": "flowchart TD\n    A[\"勾股定理\"] --> B[\"直角三角形\"]",
                                    "core_points": [
                                        {
                                            "title": "勾股定理",
                                            "summary": "a^2 + b^2 = c^2",
                                            "detail_md": "直角三角形两直角边平方和等于斜边平方 $a^2+b^2=c^2$。",
                                            "page_refs": [1],
                                        }
                                    ],
                                    "key_difficulties": [
                                        {
                                            "title": "逆定理判定",
                                            "difficulty_analysis": "区分条件与结论",
                                            "breakthrough_method": "先找最长边",
                                            "page_refs": [1],
                                        }
                                    ],
                                    "common_pitfalls": [
                                        {
                                            "title": "直角边混淆",
                                            "misconception": "未确认直角位置直接套用",
                                            "correction": "先标明直角顶点再代入公式",
                                        }
                                    ],
                                    "worked_examples": [
                                        {
                                            "title": "例1",
                                            "problem_md": "已知直角边 3 和 4，求斜边。",
                                            "hint_md": "代入公式",
                                            "solution_md": "斜边长为 $5$。",
                                            "variation_md": "若斜边为 5、一条直角边为 3，求另一直角边。",
                                        }
                                    ],
                                    "tianjin_exam_tips": ["天津中考常与网格作图结合考查"],
                                },
                                ensure_ascii=False,
                            ),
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
        ["第一单元 勾股定理 正文内容包含直角三角形三边关系推导与证明过程。"],
        bookmarks=[[1, "第一单元 勾股定理", 1]],
    )
    png_bytes = _build_png_bytes()

    with TestClient(app) as client:
        up_resp = client.post(
            "/api/textbooks/upload",
            files={"file": ("pythagoras.pdf", pdf_bytes, "application/pdf")},
            data={"title": "八年级数学下", "stage": "junior", "subject": "数学"},
        )
        tb_id = up_resp.json()["id"]
        unit_id = client.post(f"/api/textbooks/{tb_id}/toc/bookmarks").json()["items"][0]["id"]

        # 1. 未解析单元生成知识点应返回 400
        unparsed_resp = client.post(
            f"/api/units/{unit_id}/knowledge/generate", params={"sync": "true"}
        )
        assert unparsed_resp.status_code == 400

        # 2. 同步解析并同步生成知识点
        assert client.post(f"/api/units/{unit_id}/parse", params={"sync": "true"}).status_code == 200
        gen_resp = client.post(
            f"/api/units/{unit_id}/knowledge/generate", params={"sync": "true"}
        )
        assert gen_resp.status_code == 200
        guide = gen_resp.json()
        guide_id = guide["id"]
        assert guide["version"] == 1

        # 3. 查询、修订、回滚与导出讲义
        get_unit_guide = client.get(f"/api/units/{unit_id}/knowledge")
        assert get_unit_guide.status_code == 200
        assert get_unit_guide.json()["id"] == guide_id

        edited_sections = dict(guide["sections"])
        edited_sections["tianjin_exam_tips"] = ["人工补充：注意分类讨论直角顶点"]
        put_guide = client.put(f"/api/knowledge/{guide_id}", json={"sections": edited_sections})
        assert put_guide.status_code == 200
        assert put_guide.json()["is_user_edited"] is True
        assert put_guide.json()["version"] == 2

        rb_resp = client.post(f"/api/knowledge/{guide_id}/rollback")
        assert rb_resp.status_code == 200
        assert rb_resp.json()["version"] == 3
        assert rb_resp.json()["sections"]["tianjin_exam_tips"] == ["天津中考常与网格作图结合考查"]

        # 无快照再次回滚返回 400
        assert client.post(f"/api/knowledge/{guide_id}/rollback").status_code == 400

        exp_md = client.get(f"/api/knowledge/{guide_id}/export", params={"format": "md"})
        assert exp_md.status_code == 200
        assert exp_md.headers["content-type"].startswith("text/markdown")
        assert "勾股定理" in exp_md.text

        # 4. 配图上传、列表、文件读取与删除
        fig_up = client.post(
            "/api/figures/upload",
            files={"file": ("diagram.png", png_bytes, "image/png")},
            data={"owner_type": "knowledge", "owner_id": guide_id, "caption": "直角示意", "width_percent": "50"},
        )
        assert fig_up.status_code == 200
        asset_id = fig_up.json()["id"]

        fig_list = client.get(
            "/api/figures", params={"owner_type": "knowledge", "owner_id": guide_id}
        )
        assert fig_list.status_code == 200
        assert len(fig_list.json()["items"]) == 1

        fig_file = client.get(f"/api/figures/{asset_id}/file")
        assert fig_file.status_code == 200
        assert fig_file.content.startswith(b"\x89PNG")

        fig_del = client.delete(f"/api/figures/{asset_id}")
        assert fig_del.status_code == 200
        assert fig_del.json()["deleted"] is True
        assert client.get(f"/api/figures/{asset_id}/file").status_code == 404


def test_full_async_exam_pipeline_and_lifespan_recovery(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """验证 prepare-and-spec、generate、audit 全异步任务编排及重启恢复 paused 任务。"""
    _clear_learneasy_env(monkeypatch)
    cfg_path = _write_test_settings_yaml(tmp_path)

    def _llm_handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        user_msg = str(body["messages"][-1]["content"])

        if "六大板块知识点讲义" in user_msg:
            content_obj: Any = {
                "mindmap_mermaid": "flowchart TD\n    A[\"有理数\"] --> B[\"加减法\"]",
                "core_points": [{"title": "有理数加法", "summary": "同号相加", "detail_md": "同号两数相加取相同符号", "page_refs": [1]}],
                "key_difficulties": [],
                "common_pitfalls": [],
                "worked_examples": [],
                "tianjin_exam_tips": ["基础计算务必零失误"],
            }
        elif "双向细目表" in user_msg:
            # 从 prompt 提取出 unit_id 与 textbook_id
            import re
            uid_m = re.search(r'unit_id="([^"]+)"', user_msg)
            tb_m = re.search(r'textbook_id="([^"]+)"', user_msg)
            uid_val = uid_m.group(1) if uid_m else ""
            tb_val = tb_m.group(1) if tb_m else ""
            content_obj = {
                "items": [
                    {
                        "item_no": "1",
                        "section_index": 0,
                        "section_title": "选择题",
                        "question_type": "single_choice",
                        "is_grouped": False,
                        "is_listening": False,
                        "sub_question_count": 1,
                        "score": 5.0,
                        "difficulty": "easy",
                        "textbook_id": tb_val,
                        "unit_id": uid_val,
                        "knowledge_point": "有理数加法",
                    }
                ]
            }
        elif "独立审校任务" in user_msg:
            content_obj = {
                "independent_answer": "A",
                "solving_steps": "$-2 + 5 = 3$",
                "has_contradiction": False,
                "contradiction_reason": "",
                "out_of_scope": False,
                "out_of_scope_reason": "",
            }
        else:
            content_obj = {
                "items": [
                    {
                        "item_no": "1",
                        "question_type": "single_choice",
                        "score": 5.0,
                        "difficulty": "easy",
                        "knowledge_tags": ["有理数加法"],
                        "stem_md": "计算 $-2 + 5$ 的结果是（ ）。",
                        "options": ["A. 3", "B. -3", "C. 7", "D. -7"],
                        "answer_md": "A",
                        "analysis_md": "异号两数相加取绝对值较大者符号，故为 $3$。",
                        "scoring_rubric_md": "选对得 5 分。",
                        "figure_status": "none",
                        "figure_hint": "",
                    }
                ]
            }

        return httpx.Response(
            200,
            json={
                "model": "mock-gpt",
                "choices": [{"message": {"role": "assistant", "content": json.dumps(content_obj, ensure_ascii=False)}}],
                "usage": {"prompt_tokens": 10, "completion_tokens": 10, "total_tokens": 20},
            },
        )

    llm_client = httpx.AsyncClient(transport=httpx.MockTransport(_llm_handler))
    container = AppContainer.from_config(cfg_path, llm_http_client=llm_client)

    # 预先建表并插入一条模拟服务重启前残留的 running 任务，测试 lifespan 启动恢复
    container.db.run_migrations()
    orphan_id = uuid.uuid4().hex
    with container.db.connect() as conn:
        conn.execute(
            """
            INSERT INTO background_tasks (id, task_type, target_id, status, current_message)
            VALUES (?, 'unit_parse', 'u1', 'running', '正在解析')
            """,
            (orphan_id,),
        )

    app = create_app(container=container)
    pdf_bytes = _build_pdf_bytes(
        ["第一单元 有理数及其运算 正文内容充分满足纯文本识别要求。"],
        bookmarks=[[1, "第一单元 有理数", 1]],
    )

    with TestClient(app) as client:
        # 1. 验证重启恢复残留 running 任务为 paused
        orphan_resp = client.get(f"/api/tasks/{orphan_id}")
        assert orphan_resp.status_code == 200
        assert orphan_resp.json()["status"] == "paused"

        # 2. 上传教材 -> 切分 -> 推荐单元 -> 创建微卷
        tb_id = client.post(
            "/api/textbooks/upload",
            files={"file": ("rational.pdf", pdf_bytes, "application/pdf")},
            data={"title": "七上数学", "stage": "junior", "subject": "数学"},
        ).json()["id"]
        client.post(f"/api/textbooks/{tb_id}/toc/bookmarks")
        suggest_resp = client.get(
            f"/api/textbooks/{tb_id}/suggest-units", params={"exam_type": "unit"}
        )
        assert suggest_resp.status_code == 200
        unit_ids = suggest_resp.json()["unit_ids"]

        exam_id = client.post(
            "/api/exams",
            json={
                "title": "有理数微测",
                "stage": "junior",
                "grade": "七年级",
                "subject": "数学",
                "exam_type": "unit",
                "unit_ids": unit_ids,
                "blueprint": {
                    "id": "bp_tiny",
                    "name": "微测",
                    "stage": "junior",
                    "subject": "数学",
                    "exam_type": "unit",
                    "total_score": 5.0,
                    "duration_minutes": 10,
                    "difficulty_ratio": {"easy": 1.0, "medium": 0.0, "hard": 0.0},
                    "sections": [
                        {
                            "title": "选择题",
                            "question_type": "single_choice",
                            "count": 1,
                            "score_per_question": 5.0,
                        }
                    ],
                },
            },
        ).json()["id"]

        # 3. 依次跑通 prepare-and-spec -> generate -> audit 全部异步流水线
        for endpoint in (
            f"/api/exams/{exam_id}/prepare-and-spec",
            f"/api/exams/{exam_id}/generate",
            f"/api/exams/{exam_id}/audit",
        ):
            submit_resp = client.post(endpoint)
            assert submit_resp.status_code == 200
            tid = submit_resp.json()["task_id"]
            with client.stream("GET", f"/api/tasks/{tid}/events") as stream:
                events = _parse_sse_events("".join(stream.iter_text()))
            assert events[-1]["data"]["status"] == "completed"

        detail = client.get(f"/api/exams/{exam_id}").json()
        assert detail["status"] == "audited"
        assert detail["questions"][0]["audit_status"] == "passed"


def test_spa_static_mounting_and_api_404_isolation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """验证存在前端 dist 构建产物时支持静态托管与 SPA 回退，同时绝不拦截 /api/* 404。"""
    _clear_learneasy_env(monkeypatch)
    cfg_path = _write_test_settings_yaml(tmp_path)
    dist_dir = tmp_path / "frontend_dist"
    (dist_dir / "assets").mkdir(parents=True)
    (dist_dir / "index.html").write_text("<html><body>LearnEasy SPA</body></html>", encoding="utf-8")
    (dist_dir / "assets" / "main.js").write_text("console.log('ok');", encoding="utf-8")

    container = AppContainer.from_config(cfg_path)
    app = create_app(container=container, frontend_dist_dir=dist_dir)

    with TestClient(app) as client:
        assert client.get("/").status_code == 200
        assert "LearnEasy SPA" in client.get("/").text
        assert "LearnEasy SPA" in client.get("/exams/studio/123").text
        js_resp = client.get("/assets/main.js")
        assert js_resp.status_code == 200
        assert "console.log('ok')" in js_resp.text

        # 未命中的 /api/* 无论任何 HTTP 方法都绝不可回退返回 index.html 或误报 405
        for method in ("GET", "POST", "PUT", "DELETE", "PATCH"):
            api_miss = client.request(method, "/api/non-existent-route")
            assert api_miss.status_code == 404, f"{method} /api/non-existent-route 应返回 404"
            assert "LearnEasy SPA" not in api_miss.text
            miss_body = api_miss.json()
            assert miss_body["code"] == "NOT_FOUND"
            assert miss_body["message"]
            assert miss_body["detail"]


def test_unified_404_error_shape_and_scan_local_security_boundary(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """验证全部 404 端点统一返回 code+message+detail，以及 scan-local 严禁目录越界与空字节。"""
    _clear_learneasy_env(monkeypatch)
    cfg_path = _write_test_settings_yaml(tmp_path)
    container = AppContainer.from_config(cfg_path)
    app = create_app(container=container)

    local_import_dir = tmp_path / "data" / "local_imports"
    sub_dir = local_import_dir / "grade7"
    sub_dir.mkdir(parents=True, exist_ok=True)
    valid_pdf = _build_pdf_bytes(["七年级本地导入目录扫描测试教材正文内容。"])
    (sub_dir / "scan_ok.pdf").write_bytes(valid_pdf)

    with TestClient(app) as client:
        # 1. 所有资源缺失接口统一输出 {"code", "message", "detail"}
        for path in (
            "/api/tasks/missing-task-001",
            "/api/knowledge/missing-guide-001",
            "/api/textbooks/missing-book-001",
            "/api/figures/missing-fig-001/file",
            "/api/does-not-exist",
        ):
            resp = client.get(path)
            assert resp.status_code == 404, f"GET {path} 应返回 404"
            err = resp.json()
            assert err["code"] == "NOT_FOUND"
            assert err["message"]
            assert err["detail"]

        # 2. scan-local 安全边界：越界绝对路径、相对 ../ 逃逸与空字节均返回 400
        for bad_dir in ("/etc", "/", "../secrets.json", "../../etc", "sub\x00dir"):
            bad_resp = client.post(
                "/api/textbooks/scan-local",
                json={"directory": bad_dir},
            )
            assert bad_resp.status_code == 400, f"directory={bad_dir!r} 应被拒绝返回 400"
            assert bad_resp.json()["code"] == "BAD_REQUEST"
            assert bad_resp.json()["message"]

        # 3. 允许扫描 local_import_dir 合法子目录
        ok_resp = client.post(
            "/api/textbooks/scan-local",
            json={"directory": "grade7"},
        )
        assert ok_resp.status_code == 200
        assert ok_resp.json()["imported_count"] == 1


def test_subdir_cwd_relative_paths_and_child_logger_masking(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """验证从 backend/ 子目录启动时相对路径基准一致，以及子 Logger 日志经 root Handler 脱敏。"""
    _clear_learneasy_env(monkeypatch)
    monkeypatch.chdir(_REPO_ROOT / "backend")

    # 构造使用相对路径（./data/...）的临时配置
    rel_cfg = tmp_path / "settings.yaml"
    rel_cfg.write_text(
        yaml.safe_dump(
            {
                "server": {"host": "127.0.0.1", "port": 8765},
                "paths": {
                    "data_dir": "./data",
                    "db_path": "./data/learneasy.db",
                    "secrets_path": "./data/secrets.json",
                    "tianjin_config_dir": str(_REAL_TIANJIN_DIR),
                    "local_import_dir": "./data/local_imports",
                    "export_dir": "./data/exports",
                },
                "export": {
                    "blank_lines_short_answer": 6,
                    "blank_lines_essay": 14,
                    "chrome_timeout_seconds": 45,
                    "katex_asset_dir": str(_REAL_KATEX_DIR),
                    "reference_docx_path": "./data/templates/reference.docx",
                },
            },
            allow_unicode=True,
        ),
        encoding="utf-8",
    )

    # 先向 root logger 挂载内存日志 Handler 验证子模块日志脱敏
    log_stream = io.StringIO()
    mem_handler = logging.StreamHandler(log_stream)
    mem_handler.setLevel(logging.INFO)
    root_logger = logging.getLogger()
    orig_level = root_logger.level
    root_logger.addHandler(mem_handler)
    if root_logger.level == logging.NOTSET or root_logger.level > logging.INFO:
        root_logger.setLevel(logging.INFO)

    try:
        container = AppContainer.from_config(rel_cfg)
        app = create_app(container=container)

        sample_pdf = _build_pdf_bytes(["子目录启动相对路径一致性测试教材内容。"])
        secret_val = "sk-child-logger-secret-998811"

        with TestClient(app) as client:
            # 1. 写入凭据后，子模块 app.test_child 发往 root Handler 的日志必须脱敏
            assert (
                client.put(
                    "/api/settings/secrets",
                    json={"llm.default.api_key": secret_val},
                ).status_code
                == 200
            )
            logging.getLogger("app.test_child").info("calling upstream key=%s", secret_val)
            mem_handler.flush()
            captured_log = log_stream.getvalue()
            assert "calling upstream" in captured_log
            assert secret_val not in captured_log
            assert "sk-c****8811" in captured_log

            # 2. 上传教材后确认落盘路径严格位于 tmp_path/data/textbooks（而非 backend/data）
            up_resp = client.post(
                "/api/textbooks/upload",
                files={"file": ("subdir_test.pdf", sample_pdf, "application/pdf")},
                data={"title": "子目录路径测试", "stage": "junior", "subject": "数学"},
            )
            assert up_resp.status_code == 200
            tb_id = up_resp.json()["id"]
            saved_path = Path(up_resp.json()["file_path"]).resolve()
            expected_tb_dir = (tmp_path / "data" / "textbooks").resolve()
            assert saved_path.is_file()
            assert saved_path.is_relative_to(expected_tb_dir)
            assert not (_REPO_ROOT / "backend" / "data").exists()

            # 3. 删除教材时必须能定位并清理该磁盘 PDF 文件
            del_resp = client.delete(f"/api/textbooks/{tb_id}")
            assert del_resp.status_code == 200
            assert not saved_path.exists()
    finally:
        root_logger.removeHandler(mem_handler)
        root_logger.setLevel(orig_level)


