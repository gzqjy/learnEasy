"""Task 13：小/初/高全学段全链路端到端功能测试（100% 离线桩 + 真实 Pandoc + 真实 Chrome）。"""

from __future__ import annotations

import json
import os
import re
import warnings
import zipfile
from pathlib import Path
from typing import Any

import pymupdf
import pytest
import yaml
from starlette.exceptions import StarletteDeprecationWarning

with warnings.catch_warnings():
    warnings.simplefilter("ignore", StarletteDeprecationWarning)
    from fastapi.testclient import TestClient

from app.main import create_app
from tests.e2e.mock_servers import MockOpenAIServer, MockZxxPlatformServer
from tests.e2e.pdf_fixtures import (
    build_junior_english_pdf,
    build_junior_physics_scan_pdf,
    build_primary_math_pdf,
    build_senior_math_book1_pdf,
    build_senior_math_book2_pdf,
)

_REPO_ROOT = Path(__file__).resolve().parents[3]
_REAL_TIANJIN_DIR = _REPO_ROOT / "configs" / "tianjin"
_REAL_KATEX_DIR = _REPO_ROOT / "backend" / "app" / "exporter" / "static" / "katex"
_REAL_FRONTEND_DIST_DIR = _REPO_ROOT / "frontend" / "dist"


def _clear_env_vars(monkeypatch: pytest.MonkeyPatch) -> None:
    """清理测试环境中的 LEARNEASY_* 与系统代理变量，保证 100% 离线隔离。"""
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
    """生成指向本地动态 Mock 服务与真实本机工具链的隔离配置文件。"""
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    db_path = data_dir / "learneasy_e2e.db"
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


def _wait_task_via_sse(client: TestClient, task_id: str) -> dict[str, Any]:
    """通过 SSE `/api/tasks/{task_id}/events` 监听直至任务到达 completed 终态并返回详情。"""
    with client.stream("GET", f"/api/tasks/{task_id}/events") as sse_resp:
        assert sse_resp.status_code == 200
        assert sse_resp.headers["content-type"].startswith("text/event-stream")
        raw_sse = "".join(sse_resp.iter_text())

    events = _parse_sse_events(raw_sse)
    assert len(events) >= 1, f"任务 {task_id} 未收到任何 SSE 事件"
    assert all(ev["event"] == "task_update" for ev in events)
    final_ev = events[-1]["data"]
    assert final_ev["status"] == "completed", (
        f"任务 {task_id} 未正常完成: status={final_ev.get('status')}, error={final_ev.get('error_message')}"
    )
    assert final_ev["progress_percent"] == 100.0

    detail_resp = client.get(f"/api/tasks/{task_id}")
    assert detail_resp.status_code == 200
    return detail_resp.json()


def _extract_markdown_export_text(
    tmp_path: Path,
    name: str,
    content: bytes,
    content_type: str,
) -> tuple[str, list[str]]:
    """读取导出响应中的 Markdown 内容（自动兼容单 .md 与含 assets/ 的 .zip 压缩包）。"""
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
    """真实落地并使用 zipfile 解包验证 Pandoc 生成的 .docx（提取 document.xml 与全 XML 文本）。"""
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


def _inspect_pdf_export(tmp_path: Path, name: str, content: bytes) -> tuple[int, str, set[str]]:
    """真实落地并用 PyMuPDF 核验 Chrome 生成的离线 KaTeX PDF（页数、文本内容、嵌入字体）。"""
    assert len(content) > 0
    assert content.lstrip().startswith(b"%PDF-")
    pdf_path = tmp_path / f"{name}.pdf"
    pdf_path.write_bytes(content)
    with pymupdf.open(str(pdf_path)) as doc:
        page_count = int(doc.page_count)
        full_text = "\n".join(page.get_text("text") for page in doc)
        fonts = {f[3] for page in doc for f in page.get_fonts()}
    return page_count, full_text, fonts


def test_e2e_primary_math_platform_sync_knowledge_edit_and_export(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """链路 1：小学数学（平台目录同步 → 天津人教推荐 → 401降级 → 脱敏凭据下载 → 书签切分 → 解析 → 知识点修订反哺 → 组卷导出三格式）。"""
    _clear_env_vars(monkeypatch)
    primary_pdf_path = build_primary_math_pdf(tmp_path / "fixtures" / "primary_math_3a.pdf")
    primary_pdf_bytes = primary_pdf_path.read_bytes()

    valid_cookie = "SESSION=e2e-primary-secret-cookie-9988"
    llm_default_secret = "sk-e2e-default-secret-11223344"
    llm_gen_secret = "sk-e2e-gen-secret-55667788"

    with (
        MockZxxPlatformServer(
            pdf_by_content_id={"zxx-primary-math-rjb-3a": primary_pdf_bytes},
            valid_cookies={valid_cookie},
        ) as zxx_srv,
        MockOpenAIServer() as openai_srv,
    ):
        cfg_path = _write_e2e_settings_yaml(tmp_path, zxx_server=zxx_srv, openai_server=openai_srv)
        app = create_app(cfg_path, frontend_dist_dir=_REAL_FRONTEND_DIST_DIR)

        with TestClient(app) as client:
            # 1. 验证工具链实时探测全部就绪（真实 pandoc + 真实 chrome + 离线 katex）
            tc_resp = client.get("/api/settings/toolchain")
            assert tc_resp.status_code == 200
            tc_body = tc_resp.json()
            assert tc_body["pandoc"]["available"] is True
            assert tc_body["chrome"]["available"] is True
            assert tc_body["katex"]["available"] is True

            # 2. 同步平台目录并验证天津人教版推荐排序与过滤
            sync_resp = client.post("/api/platform/sync")
            assert sync_resp.status_code == 200
            assert sync_resp.json()["synced_count"] == 3

            rec_resp = client.get(
                "/api/platform/catalog",
                params={"stage": "primary", "subject": "数学", "only_tianjin_matched": "true"},
            )
            assert rec_resp.status_code == 200
            rec_items = rec_resp.json()["items"]
            assert len(rec_items) == 1
            assert rec_items[0]["content_id"] == "zxx-primary-math-rjb-3a"
            assert rec_items[0]["tianjin_recommended"] is True

            all_math_resp = client.get(
                "/api/platform/catalog",
                params={"stage": "primary", "subject": "数学", "only_tianjin_matched": "false"},
            )
            assert all_math_resp.status_code == 200
            all_items = all_math_resp.json()["items"]
            assert len(all_items) == 2
            assert all_items[0]["content_id"] == "zxx-primary-math-rjb-3a"
            assert all_items[1]["tianjin_recommended"] is False

            # 3. 无凭据下载必须拦截返回 401 合规降级指引含 preview_url
            no_auth_dl = client.post(
                "/api/platform/download",
                json={"content_id": "zxx-primary-math-rjb-3a"},
            )
            assert no_auth_dl.status_code == 401
            no_auth_body = no_auth_dl.json()
            assert no_auth_body["code"] == "AUTH_MISSING"
            assert "zxx-primary-math-rjb-3a" in no_auth_body["preview_url"]
            assert no_auth_body["fallback_hint"]

            # 4. 填入错误凭据向 Mock 平台拉取 -> 平台返回 401，后端映射 AUTH_EXPIRED 且脱敏
            bad_cookie = "SESSION=expired-wrong-cookie-7777"
            client.put("/api/settings/secrets", json={"zxx_platform.cookie": bad_cookie})
            expired_dl = client.post(
                "/api/platform/download",
                json={"content_id": "zxx-primary-math-rjb-3a"},
            )
            assert expired_dl.status_code == 401
            assert expired_dl.json()["code"] == "AUTH_EXPIRED"
            assert bad_cookie not in json.dumps(expired_dl.json(), ensure_ascii=False)

            # 5. 写入有效凭据与 LLM API Key，并校验 GET /api/settings 全量脱敏
            put_sec = client.put(
                "/api/settings/secrets",
                json={
                    "zxx_platform.cookie": valid_cookie,
                    "llm.default.api_key": llm_default_secret,
                    "llm.generation.api_key": llm_gen_secret,
                },
            )
            assert put_sec.status_code == 200
            settings_body = client.get("/api/settings").json()
            settings_dump = json.dumps(settings_body, ensure_ascii=False)
            for plain_secret in (valid_cookie, llm_default_secret, llm_gen_secret):
                assert plain_secret not in settings_dump
            assert "****" in settings_body["zxx_platform"]["cookie"]
            assert "****" in settings_body["llm"]["default"]["api_key"]
            assert "****" in settings_body["llm"]["generation"]["api_key"]

            # 6. 成功下载小学数学教材入库（并验证同 SHA-256 二次去重）
            ok_dl = client.post(
                "/api/platform/download",
                json={"content_id": "zxx-primary-math-rjb-3a"},
            )
            assert ok_dl.status_code == 200
            tb_data = ok_dl.json()
            tb_id = tb_data["id"]
            assert tb_data["page_count"] == 6
            assert Path(tb_data["file_path"]).is_file()

            dup_dl = client.post(
                "/api/platform/download",
                json={"content_id": "zxx-primary-math-rjb-3a"},
            )
            assert dup_dl.status_code == 200
            assert dup_dl.json()["deduplicated"] is True

            # 7. 原生两级书签切分目录（2 单元 + 4 课节）
            toc_resp = client.post(f"/api/textbooks/{tb_id}/toc/bookmarks")
            assert toc_resp.status_code == 200
            assert toc_resp.json()["has_bookmarks"] is True
            units = toc_resp.json()["items"]
            assert len(units) == 6
            top_units = [u for u in units if u["level"] == "unit"]
            assert len(top_units) == 2
            unit1_id = top_units[0]["id"]
            assert top_units[0]["start_page"] == 1
            assert top_units[0]["end_page"] == 3

            # 8. 异步解析第一单元并通过 SSE 等待完成
            parse_submit = client.post(f"/api/units/{unit1_id}/parse")
            assert parse_submit.status_code == 200
            parse_task = _wait_task_via_sse(client, parse_submit.json()["task_id"])
            assert parse_task["result"]["text_pages_parsed"] == 3
            assert parse_task["result"]["image_pages_parsed"] == 0

            # 9. 生成六大板块知识点并人工修订保存（验证版本与修订标记及反哺命题）
            kg_submit = client.post(f"/api/units/{unit1_id}/knowledge/generate")
            assert kg_submit.status_code == 200
            _wait_task_via_sse(client, kg_submit.json()["task_id"])

            guide_resp = client.get(f"/api/units/{unit1_id}/knowledge")
            assert guide_resp.status_code == 200
            guide = guide_resp.json()
            guide_id = guide["id"]
            assert guide["is_user_edited"] is False
            assert guide["version"] == 1
            assert len(guide["sections"]["core_points"]) >= 1

            edited_sections = dict(guide["sections"])
            edited_marker = "E2E_PRIMARY_EDITED_MARKER"
            edited_sections["core_points"][0]["summary"] = (
                f"人工修订：1分=60秒，经过时间计算需凑整点（{edited_marker}）。"
            )
            edited_sections["tianjin_exam_tips"].append(f"人工增补：{edited_marker}")
            upd_guide = client.put(
                f"/api/knowledge/{guide_id}",
                json={"sections": edited_sections},
            )
            assert upd_guide.status_code == 200
            assert upd_guide.json()["is_user_edited"] is True
            assert upd_guide.json()["version"] == 2

            # 10. 创建小学数学单元卷（出厂蓝图 tj_primary_math_unit），生成细目表并分大题命题
            create_exam_resp = client.post(
                "/api/exams",
                json={
                    "title": "天津小学三年级数学第一单元检测卷",
                    "stage": "primary",
                    "grade": "三年级",
                    "subject": "数学",
                    "exam_type": "unit",
                    "unit_ids": [unit1_id],
                    "blueprint_id": "tj_primary_math_unit",
                },
            )
            assert create_exam_resp.status_code == 200
            exam_id = create_exam_resp.json()["id"]

            spec_submit = client.post(f"/api/exams/{exam_id}/prepare-and-spec")
            assert spec_submit.status_code == 200
            _wait_task_via_sse(client, spec_submit.json()["task_id"])

            gen_submit = client.post(f"/api/exams/{exam_id}/generate")
            assert gen_submit.status_code == 200
            gen_task = _wait_task_via_sse(client, gen_submit.json()["task_id"])
            assert gen_task["result"]["question_count"] == 31
            assert gen_task["result"]["total_score"] == 100.0

            # 校验修订后的知识点标记确实反哺进入命题上下文
            assert any(edited_marker in call["user_text"] for call in openai_srv.generation_calls)

            # 11. 导出三格式学生卷与教师卷（校验非空、防泄题、OMML 与离线 KaTeX PDF）
            forbidden_tokens = (
                "PRIMARY_ANS_SECRET",
                "PRIMARY_ANALYSIS_SECRET",
                "PRIMARY_RUBRIC_SECRET",
            )

            # Markdown (.md / .zip)
            stu_md_resp = client.get(
                f"/api/exams/{exam_id}/export",
                params={"format": "md", "variant": "student"},
            )
            assert stu_md_resp.status_code == 200
            stu_md_text, stu_zip_names = _extract_markdown_export_text(
                tmp_path, "primary_stu", stu_md_resp.content, stu_md_resp.headers["content-type"]
            )
            assert any(n.endswith(".svg") for n in stu_zip_names)
            assert "天津小学三年级数学第一单元检测卷" in stu_md_text
            for tok in forbidden_tokens:
                assert tok not in stu_md_text

            tea_md_resp = client.get(
                f"/api/exams/{exam_id}/export",
                params={"format": "md", "variant": "teacher"},
            )
            assert tea_md_resp.status_code == 200
            tea_md_text, _ = _extract_markdown_export_text(
                tmp_path, "primary_tea", tea_md_resp.content, tea_md_resp.headers["content-type"]
            )
            for tok in forbidden_tokens:
                assert tok in tea_md_text

            # Word (.docx)
            stu_docx_resp = client.get(
                f"/api/exams/{exam_id}/export",
                params={"format": "docx", "variant": "student"},
            )
            assert stu_docx_resp.status_code == 200
            stu_doc_xml, stu_all_xml, stu_docx_files = _inspect_docx_export(
                tmp_path, "primary_stu", stu_docx_resp.content
            )
            assert "<m:oMath>" in stu_doc_xml or "<m:oMath " in stu_doc_xml
            assert any(n.startswith("word/media/") and n.endswith(".png") for n in stu_docx_files)
            for tok in forbidden_tokens:
                assert tok not in stu_all_xml

            tea_docx_resp = client.get(
                f"/api/exams/{exam_id}/export",
                params={"format": "docx", "variant": "teacher"},
            )
            assert tea_docx_resp.status_code == 200
            tea_doc_xml, _, _ = _inspect_docx_export(
                tmp_path, "primary_tea", tea_docx_resp.content
            )
            assert "<m:oMath>" in tea_doc_xml or "<m:oMath " in tea_doc_xml
            for tok in forbidden_tokens:
                assert tok in tea_doc_xml

            # PDF (.pdf)
            stu_pdf_resp = client.get(
                f"/api/exams/{exam_id}/export",
                params={"format": "pdf", "variant": "student"},
            )
            assert stu_pdf_resp.status_code == 200
            stu_pages, stu_pdf_text, stu_fonts = _inspect_pdf_export(
                tmp_path, "primary_stu", stu_pdf_resp.content
            )
            assert stu_pages >= 1
            assert "天津小学三年级数学第一单元检测卷" in stu_pdf_text
            assert "$$" not in stu_pdf_text
            assert "file:///" not in stu_pdf_text
            assert any("KaTeX" in f for f in stu_fonts)
            for tok in forbidden_tokens:
                assert tok not in stu_pdf_text

            tea_pdf_resp = client.get(
                f"/api/exams/{exam_id}/export",
                params={"format": "pdf", "variant": "teacher"},
            )
            assert tea_pdf_resp.status_code == 200
            tea_pages, tea_pdf_text, _ = _inspect_pdf_export(
                tmp_path, "primary_tea", tea_pdf_resp.content
            )
            assert tea_pages >= 1
            for tok in forbidden_tokens:
                assert tok in tea_pdf_text


def test_e2e_junior_physics_scan_vlm_and_english_120_listening(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """链路 2：初中物理无书签扫描版（目录页VLM+偏移+按需扫描+二次缓存命中）+ 初中英语120分含听力月考卷（三格式防泄题严格隔离）。"""
    _clear_env_vars(monkeypatch)
    physics_pdf_path = build_junior_physics_scan_pdf(tmp_path / "fixtures" / "junior_physics_scan.pdf")
    english_pdf_path = build_junior_english_pdf(tmp_path / "fixtures" / "junior_english_8a.pdf")

    with (
        MockZxxPlatformServer() as zxx_srv,
        MockOpenAIServer() as openai_srv,
    ):
        cfg_path = _write_e2e_settings_yaml(tmp_path, zxx_server=zxx_srv, openai_server=openai_srv)
        app = create_app(cfg_path, frontend_dist_dir=_REAL_FRONTEND_DIST_DIR)

        with TestClient(app) as client:
            # ==================== 第一部分：初中物理无书签扫描版 ====================
            phy_up = client.post(
                "/api/textbooks/upload",
                files={"file": ("junior_physics_scan.pdf", physics_pdf_path.read_bytes(), "application/pdf")},
                data={
                    "title": "人教版八年级物理上册（扫描版）",
                    "stage": "junior",
                    "grade": "八年级",
                    "term": "上册",
                    "subject": "物理",
                    "publisher_version": "人教版",
                },
            )
            assert phy_up.status_code == 200
            phy_tb_id = phy_up.json()["id"]
            assert phy_up.json()["page_count"] == 6

            # 1. 原生书签检测为空
            phy_bm_resp = client.post(f"/api/textbooks/{phy_tb_id}/toc/bookmarks")
            assert phy_bm_resp.status_code == 200
            assert phy_bm_resp.json()["has_bookmarks"] is False
            assert phy_bm_resp.json()["items"] == []

            # 2. 获取目录候选缩略图并调用 VLM 目录页切分（印刷第1页 + 偏移2 => 物理第3页）
            cand_resp = client.get(f"/api/textbooks/{phy_tb_id}/toc/candidates")
            assert cand_resp.status_code == 200
            candidates = cand_resp.json()["items"]
            assert len(candidates) == 6
            assert candidates[1]["page_no"] == 2
            assert candidates[1]["image_base64"]

            vlm_toc_resp = client.post(
                f"/api/textbooks/{phy_tb_id}/toc/vlm",
                json={"page_nos": [2], "page_offset": 2},
            )
            assert vlm_toc_resp.status_code == 200
            phy_units = vlm_toc_resp.json()["items"]
            assert len(phy_units) == 2
            assert phy_units[0]["title"] == "第一章 机械运动"
            assert phy_units[0]["start_page"] == 3
            assert phy_units[0]["end_page"] == 4
            assert phy_units[1]["start_page"] == 5
            assert phy_units[1]["end_page"] == 6
            phy_u1_id = phy_units[0]["id"]

            # 3. 首次按需解析物理扫描单元（走 VLM 转录并落库）
            calls_before_parse = len(openai_srv.vision_calls)
            phy_parse_1 = client.post(f"/api/units/{phy_u1_id}/parse")
            assert phy_parse_1.status_code == 200
            phy_task_1 = _wait_task_via_sse(client, phy_parse_1.json()["task_id"])
            assert phy_task_1["result"]["text_pages_parsed"] == 0
            assert phy_task_1["result"]["image_pages_parsed"] == 2
            assert phy_task_1["result"]["cache_hits"] == 0
            assert len(openai_srv.vision_calls) == calls_before_parse + 2

            phy_pages_resp = client.get(
                f"/api/textbooks/{phy_tb_id}/pages",
                params={"unit_id": phy_u1_id},
            )
            assert phy_pages_resp.status_code == 200
            phy_pages = phy_pages_resp.json()["items"]
            assert len(phy_pages) == 2
            assert all(p["parser_type"] == "vlm" for p in phy_pages)
            assert any(r"v = \frac{s}{t}" in p["markdown_content"] for p in phy_pages)

            # 4. 二次解析同一单元：验证 100% 命中缓存且绝不重复调用 VLM
            calls_after_first = len(openai_srv.vision_calls)
            phy_parse_2 = client.post(f"/api/units/{phy_u1_id}/parse")
            assert phy_parse_2.status_code == 200
            phy_task_2 = _wait_task_via_sse(client, phy_parse_2.json()["task_id"])
            assert phy_task_2["result"]["cache_hits"] == 2
            assert phy_task_2["result"]["image_pages_parsed"] == 0
            assert len(openai_srv.vision_calls) == calls_after_first

            # ==================== 第二部分：初中英语 120 分含听力月考卷 ====================
            eng_up = client.post(
                "/api/textbooks/upload",
                files={"file": ("junior_english_8a.pdf", english_pdf_path.read_bytes(), "application/pdf")},
                data={
                    "title": "外研版八年级英语上册",
                    "stage": "junior",
                    "grade": "八年级",
                    "term": "上册",
                    "subject": "英语",
                    "publisher_version": "外研版",
                },
            )
            assert eng_up.status_code == 200
            eng_tb_id = eng_up.json()["id"]

            eng_toc = client.post(f"/api/textbooks/{eng_tb_id}/toc/bookmarks")
            assert eng_toc.status_code == 200
            eng_units = eng_toc.json()["items"]
            eng_u1_id = [u for u in eng_units if u["level"] == "unit"][0]["id"]

            # 确认天津出厂 120 分含听力英语蓝图已就绪，并登记 120 分含听力月考定制蓝图
            bp_list_resp = client.get(
                "/api/tianjin/blueprints",
                params={"stage": "junior", "subject": "英语"},
            )
            assert bp_list_resp.status_code == 200
            assert any(
                bp["id"] == "tj_junior_english_midterm" and bp["total_score"] == 120.0
                for bp in bp_list_resp.json()["items"]
            )

            monthly_120_bp = {
                "id": "tj_junior_english_monthly_120_e2e",
                "name": "天津初中英语月考卷（120分含听力）",
                "stage": "junior",
                "subject": "英语",
                "exam_type": "monthly",
                "total_score": 120.0,
                "duration_minutes": 90,
                "difficulty_ratio": {"easy": 0.5, "medium": 0.35, "hard": 0.15},
                "sections": [
                    {
                        "title": "一、听力理解",
                        "question_type": "listening_choice",
                        "count": 2,
                        "section_total_score": 30.0,
                        "is_grouped": True,
                        "is_listening": True,
                        "sub_question_count_per_group": 5,
                        "instructions": "共2组10小题，每小题3分；教师解析卷输出完整听力原文脚本。",
                    },
                    {
                        "title": "二、单项填空",
                        "question_type": "single_choice",
                        "count": 10,
                        "score_per_question": 3.0,
                    },
                    {
                        "title": "三、阅读理解",
                        "question_type": "reading_comprehension",
                        "count": 2,
                        "section_total_score": 40.0,
                        "is_grouped": True,
                        "is_listening": False,
                        "sub_question_count_per_group": 5,
                    },
                    {
                        "title": "四、书面表达",
                        "question_type": "writing",
                        "count": 1,
                        "score_per_question": 20.0,
                    },
                ],
            }
            save_bp = client.post("/api/tianjin/blueprints", json=monthly_120_bp)
            assert save_bp.status_code == 200

            eng_exam_resp = client.post(
                "/api/exams",
                json={
                    "title": "天津八年级英语120分月度综合测试卷",
                    "stage": "junior",
                    "grade": "八年级",
                    "subject": "英语",
                    "exam_type": "monthly",
                    "unit_ids": [eng_u1_id],
                    "blueprint_id": "tj_junior_english_monthly_120_e2e",
                },
            )
            assert eng_exam_resp.status_code == 200
            eng_exam_id = eng_exam_resp.json()["id"]

            # 跑通 prepare-and-spec -> generate -> audit
            _wait_task_via_sse(client, client.post(f"/api/exams/{eng_exam_id}/prepare-and-spec").json()["task_id"])
            gen_eng = _wait_task_via_sse(client, client.post(f"/api/exams/{eng_exam_id}/generate").json()["task_id"])
            assert gen_eng["result"]["total_score"] == 120.0
            assert gen_eng["result"]["group_count"] == 4

            audit_eng = _wait_task_via_sse(client, client.post(f"/api/exams/{eng_exam_id}/audit").json()["task_id"])
            assert audit_eng["result"]["overall_result"] == "passed"

            # 导出学生空白卷与教师解析卷（.md / .docx / .pdf），钉死 Review Focus #3
            forbidden_eng_tokens = (
                "ENG_LISTENING_SCRIPT_SECRET",
                "borrow English storybooks",
                "ENG_ANS_SECRET_WRITING",
                "ENG_ANALYSIS_SECRET",
                "ENG_RUBRIC_SECRET",
            )
            required_teacher_tokens = (
                "ENG_LISTENING_SCRIPT_SECRET",
                "borrow English storybooks",
                "ENG_ANS_SECRET_WRITING",
                "ENG_ANALYSIS_SECRET",
                "ENG_RUBRIC_SECRET",
            )

            # 1) Markdown
            eng_stu_md_resp = client.get(
                f"/api/exams/{eng_exam_id}/export",
                params={"format": "md", "variant": "student"},
            )
            assert eng_stu_md_resp.status_code == 200
            eng_stu_md, _ = _extract_markdown_export_text(
                tmp_path, "eng_stu", eng_stu_md_resp.content, eng_stu_md_resp.headers["content-type"]
            )
            assert "Where is Tom going this Sunday morning?" in eng_stu_md
            assert "Read the passage carefully" in eng_stu_md
            for tok in forbidden_eng_tokens:
                assert tok not in eng_stu_md

            eng_tea_md_resp = client.get(
                f"/api/exams/{eng_exam_id}/export",
                params={"format": "md", "variant": "teacher"},
            )
            assert eng_tea_md_resp.status_code == 200
            eng_tea_md, _ = _extract_markdown_export_text(
                tmp_path, "eng_tea", eng_tea_md_resp.content, eng_tea_md_resp.headers["content-type"]
            )
            for tok in required_teacher_tokens:
                assert tok in eng_tea_md

            # 2) Word (.docx)
            eng_stu_docx_resp = client.get(
                f"/api/exams/{eng_exam_id}/export",
                params={"format": "docx", "variant": "student"},
            )
            assert eng_stu_docx_resp.status_code == 200
            _, eng_stu_all_xml, _ = _inspect_docx_export(
                tmp_path, "eng_stu", eng_stu_docx_resp.content
            )
            assert "Where is Tom going this Sunday morning?" in eng_stu_all_xml
            for tok in forbidden_eng_tokens:
                assert tok not in eng_stu_all_xml

            eng_tea_docx_resp = client.get(
                f"/api/exams/{eng_exam_id}/export",
                params={"format": "docx", "variant": "teacher"},
            )
            assert eng_tea_docx_resp.status_code == 200
            eng_tea_doc_xml, _, _ = _inspect_docx_export(
                tmp_path, "eng_tea", eng_tea_docx_resp.content
            )
            for tok in required_teacher_tokens:
                assert tok in eng_tea_doc_xml

            # 3) PDF (.pdf)
            eng_stu_pdf_resp = client.get(
                f"/api/exams/{eng_exam_id}/export",
                params={"format": "pdf", "variant": "student"},
            )
            assert eng_stu_pdf_resp.status_code == 200
            eng_stu_pages, eng_stu_pdf_text, _ = _inspect_pdf_export(
                tmp_path, "eng_stu", eng_stu_pdf_resp.content
            )
            assert eng_stu_pages >= 1
            assert "天津八年级英语120分月度综合测试卷" in eng_stu_pdf_text
            assert "Where is Tom going this Sunday morning?" in eng_stu_pdf_text
            for tok in forbidden_eng_tokens:
                assert tok not in eng_stu_pdf_text

            eng_tea_pdf_resp = client.get(
                f"/api/exams/{eng_exam_id}/export",
                params={"format": "pdf", "variant": "teacher"},
            )
            assert eng_tea_pdf_resp.status_code == 200
            eng_tea_pages, eng_tea_pdf_text, _ = _inspect_pdf_export(
                tmp_path, "eng_tea", eng_tea_pdf_resp.content
            )
            assert eng_tea_pages >= 1
            for tok in required_teacher_tokens:
                assert tok in eng_tea_pdf_text


def test_e2e_senior_math_cross_book_audit_regen_score_omml_pdf_and_spa(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """链路 3：高中数学跨册期末卷（混选400拦截 → 缺页盘点 → 自动补齐+SSE → 多行分段函数 → 二次验算标failed/warning → 换题+改分联动 → OMML/PDF+SPA）。"""
    _clear_env_vars(monkeypatch)
    b1_path = build_senior_math_book1_pdf(tmp_path / "fixtures" / "senior_math_b1.pdf")
    b2_path = build_senior_math_book2_pdf(tmp_path / "fixtures" / "senior_math_b2.pdf")
    eng_path = build_junior_english_pdf(tmp_path / "fixtures" / "junior_eng_for_cross_check.pdf")

    with (
        MockZxxPlatformServer() as zxx_srv,
        MockOpenAIServer() as openai_srv,
    ):
        cfg_path = _write_e2e_settings_yaml(tmp_path, zxx_server=zxx_srv, openai_server=openai_srv)
        app = create_app(cfg_path, frontend_dist_dir=_REAL_FRONTEND_DIST_DIR)

        with TestClient(app) as client:
            # 1. 验证根路径 GET / 返回已构建的前端 frontend/dist/index.html，且 /api/* 404 不被吞
            spa_resp = client.get("/")
            assert spa_resp.status_code == 200
            assert "text/html" in spa_resp.headers["content-type"]
            assert "LearnEasy 天津全学段智能教研与组卷工作台" in spa_resp.text
            assert '<div id="app"></div>' in spa_resp.text
            asset_m = re.search(r'src="(/assets/[^"]+\.js)"', spa_resp.text)
            assert asset_m is not None
            assert client.get(asset_m.group(1)).status_code == 200

            miss_api = client.get("/api/non-existent-e2e-check")
            assert miss_api.status_code == 404
            assert miss_api.json()["code"] == "NOT_FOUND"

            # 2. 上传必修一、必修二及高一物理/初中英语对照教材并书签切分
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
            eng_id = client.post(
                "/api/textbooks/upload",
                files={"file": ("junior_eng.pdf", eng_path.read_bytes(), "application/pdf")},
                data={
                    "title": "八年级英语上册",
                    "stage": "junior",
                    "grade": "八年级",
                    "term": "上册",
                    "subject": "英语",
                },
            ).json()["id"]
            senior_phy_doc = pymupdf.open()
            try:
                p = senior_phy_doc.new_page()
                p.insert_text((60, 80), "高中物理必修第一册 第一章 运动的描述 匀变速直线运动规律。", fontname="china-s", fontsize=12)
                senior_phy_doc.set_toc([[1, "第一章 运动的描述", 1]])
                senior_phy_bytes = senior_phy_doc.tobytes()
            finally:
                senior_phy_doc.close()
            senior_phy_id = client.post(
                "/api/textbooks/upload",
                files={"file": ("senior_phy.pdf", senior_phy_bytes, "application/pdf")},
                data={
                    "title": "高中物理必修第一册",
                    "stage": "senior",
                    "grade": "高一",
                    "term": "必修第一册",
                    "subject": "物理",
                },
            ).json()["id"]

            b1_units = client.post(f"/api/textbooks/{b1_id}/toc/bookmarks").json()["items"]
            b2_units = client.post(f"/api/textbooks/{b2_id}/toc/bookmarks").json()["items"]
            eng_units = client.post(f"/api/textbooks/{eng_id}/toc/bookmarks").json()["items"]
            senior_phy_units = client.post(f"/api/textbooks/{senior_phy_id}/toc/bookmarks").json()["items"]
            assert len(b1_units) == 3
            assert len(b2_units) == 3

            b1_u1_id = b1_units[0]["id"]
            b1_u2_id = b1_units[1]["id"]
            b2_u1_id = b2_units[0]["id"]
            eng_u1_id = eng_units[0]["id"]
            senior_phy_u1_id = senior_phy_units[0]["id"]

            # 3. 混选跨学段（高中数学+初中英语）与同段混选跨科（高中数学+高中物理）必须均被拒绝返回 400
            bad_stage_preflight = client.post(
                "/api/exams/preflight",
                json={
                    "stage": "senior",
                    "subject": "数学",
                    "unit_ids": [b1_u1_id, eng_u1_id],
                },
            )
            assert bad_stage_preflight.status_code == 400
            assert "禁止跨学段" in bad_stage_preflight.json()["message"]

            bad_subject_preflight = client.post(
                "/api/exams/preflight",
                json={
                    "stage": "senior",
                    "subject": "数学",
                    "unit_ids": [b1_u1_id, senior_phy_u1_id],
                },
            )
            assert bad_subject_preflight.status_code == 400
            assert "禁止跨学科" in bad_subject_preflight.json()["message"]

            # 4. 跨册勾选必修一(1,2单元) + 必修二(第6章)，盘点缺页、缺知识点与未学禁区
            selected_senior_units = [b1_u1_id, b1_u2_id, b2_u1_id]
            ok_preflight = client.post(
                "/api/exams/preflight",
                json={
                    "stage": "senior",
                    "subject": "数学",
                    "unit_ids": selected_senior_units,
                },
            )
            assert ok_preflight.status_code == 200
            pre_body = ok_preflight.json()
            assert pre_body["valid"] is True
            assert pre_body["needs_preparation"] is True
            assert pre_body["missing_text_pages"] == 6
            assert pre_body["missing_vlm_pages"] == 0
            assert len(pre_body["missing_knowledge_unit_ids"]) == 3
            assert len(pre_body["source_textbook_ids"]) == 2
            assert "第三章 函数的概念与性质" in pre_body["forbidden_future_topics"]
            assert "第七章 复数" in pre_body["forbidden_future_topics"]
            assert "第八章 立体几何初步" in pre_body["forbidden_future_topics"]

            # 5. 使用出厂 150 分高考标准期末蓝图创建试卷
            create_senior = client.post(
                "/api/exams",
                json={
                    "title": "天津高中数学必修一二跨册期末测试卷",
                    "stage": "senior",
                    "grade": "高一",
                    "subject": "数学",
                    "exam_type": "final",
                    "unit_ids": selected_senior_units,
                    "blueprint_id": "tj_senior_math_final",
                },
            )
            assert create_senior.status_code == 200
            senior_exam_id = create_senior.json()["id"]
            assert create_senior.json()["total_score"] == 150.0

            # 6. 一键自动串联补齐（解析 + 知识点 + 细目表）并通过 SSE 监听至 completed
            prep_submit = client.post(f"/api/exams/{senior_exam_id}/prepare-and-spec")
            assert prep_submit.status_code == 200
            prep_detail = _wait_task_via_sse(client, prep_submit.json()["task_id"])
            assert len(prep_detail["children"]) == 3
            assert all(ch["status"] == "completed" for ch in prep_detail["children"])
            assert prep_detail["result"]["spec_item_count"] == 20

            # 7. 分大题命题（含多行分段函数公式、刻意错答第1题、刻意超纲第2题及SVG配图）
            gen_submit = client.post(f"/api/exams/{senior_exam_id}/generate")
            assert gen_submit.status_code == 200
            gen_detail = _wait_task_via_sse(client, gen_submit.json()["task_id"])
            assert gen_detail["result"]["question_count"] == 20
            assert gen_detail["result"]["total_score"] == 150.0

            # 8. 独立二次验算：精准拦截错答题为 failed、超纲题为 warning，并确认首轮物理隔离零泄密
            audit_submit = client.post(f"/api/exams/{senior_exam_id}/audit")
            assert audit_submit.status_code == 200
            audit_detail = _wait_task_via_sse(client, audit_submit.json()["task_id"])
            assert openai_srv.verification_leak_violations == []
            assert audit_detail["result"]["counts"]["failed"] == 1
            assert audit_detail["result"]["counts"]["warning"] == 1
            assert audit_detail["result"]["counts"]["passed"] == 18

            exam_after_audit = client.get(f"/api/exams/{senior_exam_id}").json()
            questions = exam_after_audit["questions"]
            assert len(questions) == 20
            q1 = questions[0]
            q2 = questions[1]
            q16 = questions[15]
            assert q1["audit_status"] == "failed"
            assert "不一致" in q1["audit_notes"]
            assert q2["audit_status"] == "warning"
            assert "超纲" in q2["audit_notes"]
            assert r"\begin{cases}" in q16["stem_md"]
            assert all(q["audit_status"] == "passed" for q in questions[2:])

            # 9. 单题换题修复错答题与超纲题 -> 复验全部 passed -> 修改分值联动总分
            regen_q1 = client.post(
                f"/api/questions/{q1['id']}/regenerate",
                json={"instruction": "请修正标准答案并确保集合交集计算准确"},
            )
            assert regen_q1.status_code == 200
            assert regen_q1.json()["audit_status"] == "pending"
            assert regen_q1.json()["answer_md"] == "B"

            regen_q2 = client.post(
                f"/api/questions/{q2['id']}/regenerate",
                json={"instruction": "严禁触及复数等未学禁区，请改为集合与充分必要条件"},
            )
            assert regen_q2.status_code == 200
            assert regen_q2.json()["audit_status"] == "pending"
            assert "复数" not in regen_q2.json()["stem_md"]

            re_audit = _wait_task_via_sse(
                client,
                client.post(f"/api/exams/{senior_exam_id}/audit").json()["task_id"],
            )
            assert re_audit["result"]["overall_result"] == "passed"
            assert re_audit["result"]["counts"]["passed"] == 20

            # 改分联动总分：第 16 题由 15.0 分调整为 17.0 分 -> 总分联动变为 152.0
            new_q16_score = float(q16["score"]) + 2.0
            score_upd = client.put(
                f"/api/questions/{q16['id']}",
                json={"score": new_q16_score},
            )
            assert score_upd.status_code == 200
            assert score_upd.json()["score"] == new_q16_score
            assert score_upd.json()["exam_total_score"] == 152.0
            assert client.get(f"/api/exams/{senior_exam_id}").json()["total_score"] == 152.0

            # 10. 真实 Markdown + Pandoc .docx + Chrome .pdf 导出校验
            forbidden_senior_tokens = (
                "SENIOR_ANALYSIS_SECRET",
                "SENIOR_RUBRIC_SECRET",
                "f(f(-1))=1",
            )

            # Markdown (.md / .zip)
            stu_md_resp = client.get(
                f"/api/exams/{senior_exam_id}/export",
                params={"format": "md", "variant": "student"},
            )
            assert stu_md_resp.status_code == 200
            stu_md_text, _ = _extract_markdown_export_text(
                tmp_path, "senior_stu", stu_md_resp.content, stu_md_resp.headers["content-type"]
            )
            assert r"\begin{cases}" in stu_md_text
            for tok in forbidden_senior_tokens:
                assert tok not in stu_md_text

            tea_md_resp = client.get(
                f"/api/exams/{senior_exam_id}/export",
                params={"format": "md", "variant": "teacher"},
            )
            assert tea_md_resp.status_code == 200
            tea_md_text, _ = _extract_markdown_export_text(
                tmp_path, "senior_tea", tea_md_resp.content, tea_md_resp.headers["content-type"]
            )
            for tok in ("SENIOR_ANALYSIS_SECRET", "SENIOR_RUBRIC_SECRET"):
                assert tok in tea_md_text

            # Word (.docx)
            stu_docx_resp = client.get(
                f"/api/exams/{senior_exam_id}/export",
                params={"format": "docx", "variant": "student"},
            )
            assert stu_docx_resp.status_code == 200
            stu_doc_xml, stu_all_xml, stu_docx_files = _inspect_docx_export(
                tmp_path, "senior_stu", stu_docx_resp.content
            )
            assert "<m:oMath>" in stu_doc_xml or "<m:oMath " in stu_doc_xml
            assert any(n.startswith("word/media/") and n.endswith(".png") for n in stu_docx_files)
            assert "152" in stu_doc_xml
            for tok in forbidden_senior_tokens:
                assert tok not in stu_all_xml

            tea_docx_resp = client.get(
                f"/api/exams/{senior_exam_id}/export",
                params={"format": "docx", "variant": "teacher"},
            )
            assert tea_docx_resp.status_code == 200
            tea_doc_xml, _, _ = _inspect_docx_export(
                tmp_path, "senior_tea", tea_docx_resp.content
            )
            assert "<m:oMath>" in tea_doc_xml or "<m:oMath " in tea_doc_xml
            for tok in ("SENIOR_ANALYSIS_SECRET", "SENIOR_RUBRIC_SECRET"):
                assert tok in tea_doc_xml

            # PDF (.pdf)
            stu_pdf_resp = client.get(
                f"/api/exams/{senior_exam_id}/export",
                params={"format": "pdf", "variant": "student"},
            )
            assert stu_pdf_resp.status_code == 200
            stu_pages, stu_pdf_text, stu_fonts = _inspect_pdf_export(
                tmp_path, "senior_stu", stu_pdf_resp.content
            )
            assert stu_pages >= 1
            assert "天津高中数学必修一二跨册期末测试卷" in stu_pdf_text
            assert "152" in stu_pdf_text
            assert "f(x)" in stu_pdf_text
            assert "$$" not in stu_pdf_text
            assert r"\begin{cases}" not in stu_pdf_text
            assert "file:///" not in stu_pdf_text
            assert any("KaTeX" in f for f in stu_fonts)
            for tok in ("SENIOR_ANALYSIS_SECRET", "SENIOR_RUBRIC_SECRET"):
                assert tok not in stu_pdf_text

            tea_pdf_resp = client.get(
                f"/api/exams/{senior_exam_id}/export",
                params={"format": "pdf", "variant": "teacher"},
            )
            assert tea_pdf_resp.status_code == 200
            tea_pages, tea_pdf_text, _ = _inspect_pdf_export(
                tmp_path, "senior_tea", tea_pdf_resp.content
            )
            assert tea_pages >= 1
            assert "$$" not in tea_pdf_text
            assert r"\begin{cases}" not in tea_pdf_text
            for tok in ("SENIOR_ANALYSIS_SECRET", "SENIOR_RUBRIC_SECRET"):
                assert tok in tea_pdf_text
