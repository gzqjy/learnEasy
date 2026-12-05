"""Task P2-6 单元测试：跨单元/跨册总复习专题讲义与本地离线 OCR 插件适配器（TDD）。"""

from __future__ import annotations

import json
import logging
import os
import zipfile
from pathlib import Path
from typing import Any

import httpx
import pymupdf
import pytest
import yaml
from pytest_httpx import HTTPXMock

from app.config.loader import ConfigLoader
from app.config.secrets_store import SecretsStore
from app.db.connection import DatabaseManager
from app.diagram import DiagramManager
from app.exporter import DocumentExporter, ExportArtifact, ExporterError
from app.knowledge import KnowledgeEngine, KnowledgeSections, TopicReviewSections
from app.llm import LLMRouter
from app.parser import (
    ConfiguredImageParser,
    HybridUnitParser,
    LocalOcrHttpParser,
    OcrPluginError,
    TocExtractor,
    TocNode,
    VlmPageImageParser,
    create_configured_image_parser,
)
from app.sources import LocalPdfSource

_REPO_ROOT = Path(__file__).resolve().parents[3]
_REAL_KATEX_DIR = _REPO_ROOT / "backend" / "app" / "exporter" / "static" / "katex"


def _clear_env_vars(monkeypatch: pytest.MonkeyPatch) -> None:
    """清理测试环境中的 LEARNEASY_* 与系统代理环境变量，避免宿主机干扰。"""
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


def _create_raster_png_bytes(width: int = 320, height: int = 440) -> bytes:
    """使用 PyMuPDF 构造纯内存扫描图像 PNG。"""
    pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, width, height), 0)
    pix.set_rect(pix.irect, (232, 236, 242))
    return pix.tobytes("png")


def _build_scan_pdf_bytes(page_count: int = 2) -> bytes:
    """构造全扫描页 PDF 字节流，确保均走图像解析插件通道。"""
    doc = pymupdf.open()
    raster_bytes = _create_raster_png_bytes()
    try:
        for _ in range(page_count):
            page = doc.new_page(width=595, height=842)
            page.insert_image(page.rect, stream=raster_bytes, keep_proportion=False)
        return doc.tobytes()
    finally:
        doc.close()


def _build_test_env(
    tmp_path: Path,
    *,
    parser_cfg: dict[str, Any] | None = None,
) -> tuple[ConfigLoader, DatabaseManager, LLMRouter, DiagramManager, DocumentExporter]:
    """构建测试隔离的 ConfigLoader、DatabaseManager、LLMRouter、DiagramManager 与 DocumentExporter。"""
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    db_path = data_dir / "learneasy_p2_6.db"
    secrets_path = data_dir / "secrets.json"
    export_dir = data_dir / "exports"
    ref_docx_path = data_dir / "templates" / "reference.docx"

    db = DatabaseManager(db_path)
    db.run_migrations()
    secrets = SecretsStore(secrets_path)

    effective_parser = (
        parser_cfg
        if parser_cfg is not None
        else {
            "toc_scan_pages": 4,
            "render_dpi": 120,
            "min_text_chars_per_page": 80,
            "max_image_coverage_ratio": 0.55,
            "provider": "vlm",
            "ocr": {
                "engine_type": "generic",
                "endpoint_url": "",
                "timeout_seconds": 30.0,
                "api_token": "",
            },
        }
    )

    yaml_payload: dict[str, Any] = {
        "paths": {
            "data_dir": str(data_dir),
            "db_path": str(db_path),
            "secrets_path": str(secrets_path),
            "local_import_dir": str(data_dir / "local_imports"),
            "export_dir": str(export_dir),
        },
        "tools": {
            "pandoc_bin": "auto",
            "chrome_bin": "auto",
        },
        "parser": effective_parser,
        "llm": {
            "default": {
                "base_url": "https://mock-llm.invalid/v1",
                "api_key": "test-llm-key-vlm",
                "model": "mock-model",
                "timeout_seconds": 15.0,
                "max_retries": 0,
                "temperature": 0.1,
                "max_concurrency": 2,
            }
        },
        "export": {
            "blank_lines_short_answer": 6,
            "blank_lines_essay": 12,
            "chrome_timeout_seconds": 45,
            "katex_asset_dir": str(_REAL_KATEX_DIR),
            "reference_docx_path": str(ref_docx_path),
        },
    }

    yaml_path = tmp_path / "settings.yaml"
    yaml_path.write_text(yaml.safe_dump(yaml_payload, allow_unicode=True), encoding="utf-8")

    loader = ConfigLoader(yaml_path, db, secrets)
    router = LLMRouter(loader)
    diagram_manager = DiagramManager(loader, db)
    exporter = DocumentExporter(loader, db)
    return loader, db, router, diagram_manager, exporter


async def test_local_ocr_http_plugin_switch_and_error_isolation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    httpx_mock: HTTPXMock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Review Focus #5：VLM/OCR 动态热切换、多引擎适配、凭据脱敏与失败绝不损坏既有缓存。"""
    _clear_env_vars(monkeypatch)
    loader, db, router, _dm, _exporter = _build_test_env(tmp_path)

    # 导入 2 页扫描版测试教材并建 1 个单元
    pdf_bytes = _build_scan_pdf_bytes(page_count=2)
    source = LocalPdfSource(loader, db)
    textbook = source.import_uploaded_pdf(
        filename="scan_2pages.pdf",
        content=pdf_bytes,
        metadata={
            "title": "扫描测试教材",
            "stage": "junior",
            "grade": "8",
            "term": "上册",
            "subject": "物理",
        },
    )
    textbook_id = textbook["id"]
    extractor = TocExtractor(loader, db, router)
    units = extractor.save_units(
        textbook_id,
        [TocNode(level="unit", title="第一单元 声现象", start_page=1, end_page=2)],
    )
    unit_id = units[0]["id"]

    # 使用工厂函数装配支持动态热切换的 ConfiguredImageParser
    configured_parser = create_configured_image_parser(loader, router)
    assert isinstance(configured_parser, ConfiguredImageParser)
    assert configured_parser.parser_type == "vlm"
    hybrid_parser = HybridUnitParser(loader, db, configured_parser)

    # 1. 在 provider="vlm" 下先解析第 1 页写入缓存
    vlm_page1_md = "## 第一页 VLM 原始缓存\n\n声音是由物体振动产生的。"
    httpx_mock.add_response(
        url="https://mock-llm.invalid/v1/chat/completions",
        method="POST",
        status_code=200,
        json={
            "model": "mock-model",
            "choices": [
                {
                    "message": {
                        "content": json.dumps(
                            {
                                "markdown_content": vlm_page1_md,
                                "has_figures": True,
                                "quality_flag": "ok",
                            },
                            ensure_ascii=False,
                        )
                    }
                }
            ],
            "usage": {"prompt_tokens": 100, "completion_tokens": 50, "total_tokens": 150},
        },
    )
    p1_record = await hybrid_parser.reparse_single_page(textbook_id, 1, mode="vlm")
    assert p1_record["parser_type"] == "vlm"
    assert vlm_page1_md in p1_record["markdown_content"]

    # 2. 动态切换为 provider="ocr"（MinerU 本地服务），无需重建解析器即刻生效
    secret_ocr_token = "ocr-secret-token-tj-2026-xyz"
    loader.update_web_settings(
        {
            "parser": {
                "provider": "ocr",
                "ocr": {
                    "engine_type": "mineru",
                    "endpoint_url": "http://127.0.0.1:18080/file_parse",
                    "timeout_seconds": 25.0,
                    "api_token": secret_ocr_token,
                },
            }
        }
    )
    assert configured_parser.parser_type == "ocr"

    # Mock MinerU 风格响应解析第 2 页（通过 parse_unit：第 1 页命中缓存，第 2 页走 OCR）
    httpx_mock.add_response(
        url="http://127.0.0.1:18080/file_parse",
        method="POST",
        status_code=200,
        json={
            "backend": "pipeline",
            "results": {
                "page_2.png": {
                    "md_content": "## 第 2 页 MinerU OCR\n\n声速公式：$v = \\frac{s}{t}$"
                }
            },
        },
    )
    parse_summary = await hybrid_parser.parse_unit(unit_id)
    assert parse_summary["cache_hits"] == 1
    assert parse_summary["image_pages_parsed"] == 1

    pages = hybrid_parser.get_unit_parsed_pages(unit_id)
    assert [p["page_no"] for p in pages] == [1, 2]
    assert pages[0]["parser_type"] == "vlm"
    assert pages[0]["markdown_content"] == vlm_page1_md
    assert pages[1]["parser_type"] == "ocr"
    assert "MinerU OCR" in pages[1]["markdown_content"]
    assert r"v = \frac{s}{t}" in pages[1]["markdown_content"]

    # 验证请求确实携带了 Authorization Bearer 令牌
    ocr_req = httpx_mock.get_requests()[-1]
    assert ocr_req.headers.get("Authorization") == f"Bearer {secret_ocr_token}"

    # 3. 模拟 OCR 服务返回 HTTP 503 且响应体故意回显明文 api_token，强刷第 1 页
    caplog.set_level(logging.DEBUG)
    httpx_mock.add_response(
        url="http://127.0.0.1:18080/file_parse",
        method="POST",
        status_code=503,
        text=f"Upstream MinerU overloaded; rejected credential Bearer {secret_ocr_token} at node-1",
    )
    with pytest.raises(OcrPluginError) as exc_info:
        await hybrid_parser.reparse_single_page(textbook_id, 1, mode="vlm")

    err_msg = str(exc_info.value)
    assert isinstance(exc_info.value, RuntimeError)
    assert "503" in err_msg
    assert secret_ocr_token not in err_msg
    assert "[REDACTED]" in err_msg
    assert secret_ocr_token not in caplog.text

    # 断言第 1 页原有 VLM 缓存 100% 完好未受损
    pages_after_fail = hybrid_parser.get_unit_parsed_pages(unit_id)
    assert pages_after_fail[0]["parser_type"] == "vlm"
    assert pages_after_fail[0]["markdown_content"] == vlm_page1_md

    # 4. 切回 provider="vlm"，第 1 页缓存依然完整可用
    loader.update_web_settings({"parser": {"provider": "vlm"}})
    assert configured_parser.parser_type == "vlm"
    re_check = await hybrid_parser.parse_unit(unit_id)
    assert re_check["cache_hits"] == 2
    assert re_check["pages"][0]["markdown_content"] == vlm_page1_md

    # 5. 验证 PaddleOCR 引擎响应适配与其余异常边界（缺 endpoint_url / 超时 / 无效响应体 / 回环代理隔离）
    loader.update_web_settings(
        {
            "parser": {
                "provider": "ocr",
                "ocr": {
                    "engine_type": "paddleocr",
                    "endpoint_url": "http://localhost:18866/predict/ocr_system",
                },
            }
        }
    )
    httpx_mock.add_response(
        url="http://localhost:18866/predict/ocr_system",
        method="POST",
        status_code=200,
        json={
            "results": [
                [{"text": "第一行：响度与振幅有关", "confidence": 0.98}],
                [{"text": "第二行：音调与频率有关", "confidence": 0.97}],
            ]
        },
    )
    ocr_only_parser = LocalOcrHttpParser(loader)
    paddle_res = await ocr_only_parser.parse_page_image(
        _create_raster_png_bytes(100, 100), 1, {"subject": "物理"}
    )
    assert "响度与振幅有关" in paddle_res.markdown_content
    assert "音调与频率有关" in paddle_res.markdown_content

    # 验证响应体缺失有效文本字段抛出 OcrPluginError
    httpx_mock.add_response(
        url="http://localhost:18866/predict/ocr_system",
        method="POST",
        status_code=200,
        json={"status": "ok", "data": {}},
    )
    with pytest.raises(OcrPluginError, match="有效"):
        await ocr_only_parser.parse_page_image(_create_raster_png_bytes(100, 100), 1, {})

    # 验证网络超时抛出 OcrPluginError
    httpx_mock.add_exception(
        httpx.ReadTimeout("simulated timeout"),
        url="http://localhost:18866/predict/ocr_system",
    )
    with pytest.raises(OcrPluginError, match="超时|网络"):
        await ocr_only_parser.parse_page_image(_create_raster_png_bytes(100, 100), 1, {})

    # 验证宿主机设置失效 SOCKS 代理时，自建回环客户端自动 trust_env=False 仍正常连通（不触发 ImportError/ProxyError）
    monkeypatch.setenv("ALL_PROXY", "socks5://127.0.0.1:65530")
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:65530")
    httpx_mock.add_response(
        url="http://localhost:18866/predict/ocr_system",
        method="POST",
        status_code=200,
        json={"text": "回环直连成功"},
    )
    loopback_res = await ocr_only_parser.parse_page_image(
        _create_raster_png_bytes(80, 80), 1, {}
    )
    assert "回环直连成功" in loopback_res.markdown_content

    # 验证未配置 endpoint_url 时立即抛出清晰中文 OcrPluginError
    loader.update_web_settings({"parser": {"ocr": {"endpoint_url": ""}}})
    with pytest.raises(OcrPluginError, match="endpoint_url"):
        await ocr_only_parser.parse_page_image(_create_raster_png_bytes(80, 80), 1, {})


async def test_ocr_loopback_trust_env_and_url_credential_redaction(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    httpx_mock: HTTPXMock,
) -> None:
    """验证回环地址自动设置 trust_env=False、URL 凭据与 query token 脱敏以及 generic 引擎兼容。"""
    _clear_env_vars(monkeypatch)
    loader, _db, _router, _dm, _exporter = _build_test_env(tmp_path)

    observed_trust_envs: list[bool | None] = []
    orig_async_client = httpx.AsyncClient

    def _spy_async_client(*args: Any, **kwargs: Any) -> httpx.AsyncClient:
        observed_trust_envs.append(kwargs.get("trust_env"))
        return orig_async_client(*args, **kwargs)

    monkeypatch.setattr("app.parser.ocr_plugins.httpx.AsyncClient", _spy_async_client)

    url_user = "ocr_user"
    url_pass = "super_url_pass_999"
    query_tok = "query_secret_abc_777"
    loader.update_web_settings(
        {
            "parser": {
                "provider": "ocr",
                "ocr": {
                    "engine_type": "generic",
                    "endpoint_url": f"http://{url_user}:{url_pass}@127.0.0.1:18090/ocr?token={query_tok}",
                    "api_token": "header_tok_xyz_111",
                },
            }
        }
    )

    ocr_parser = LocalOcrHttpParser(loader)
    httpx_mock.add_response(
        url=f"http://{url_user}:{url_pass}@127.0.0.1:18090/ocr?token={query_tok}",
        method="POST",
        status_code=502,
        text=f"Auth failed for user={url_user} pass={url_pass} token={query_tok} header_tok_xyz_111",
    )
    with pytest.raises(OcrPluginError) as exc_info:
        await ocr_parser.parse_page_image(_create_raster_png_bytes(80, 80), 1, {"subject": "化学"})

    assert observed_trust_envs == [False]
    msg = str(exc_info.value)
    for secret in (url_user, url_pass, query_tok, "header_tok_xyz_111"):
        assert secret not in msg
    assert "[REDACTED]" in msg

    # 切为非回环远程地址，验证不强行覆写 trust_env
    loader.update_web_settings(
        {"parser": {"ocr": {"endpoint_url": "https://ocr-lan.invalid:8443/parse"}}}
    )
    httpx_mock.add_response(
        url="https://ocr-lan.invalid:8443/parse",
        method="POST",
        status_code=200,
        json={"data": {"markdown": r"通用引擎识别结果：$\ce{H2O}$"}},
    )
    res = await ocr_parser.parse_page_image(_create_raster_png_bytes(80, 80), 2, {})
    assert observed_trust_envs == [False, None]
    assert "通用引擎识别结果" in res.markdown_content


async def test_ocr_malformed_urls_http_errors_and_encoded_token_redaction(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    httpx_mock: HTTPXMock,
) -> None:
    """Fix Round 1：验证畸形 URL、非 http(s) scheme、InvalidURL/TooManyRedirects/401/403 与编解码凭据脱敏。"""
    _clear_env_vars(monkeypatch)
    loader, _db, _router, _dm, _exporter = _build_test_env(tmp_path)
    ocr_parser = LocalOcrHttpParser(loader)
    png = _create_raster_png_bytes(60, 60)

    # 1. 畸形 IPv6 URL（urlsplit 抛 ValueError）与非 http/https scheme（如 file://）均应抛中文 OcrPluginError
    for bad_url in ("http://[::1", "file:///etc/passwd"):
        loader.update_web_settings(
            {
                "parser": {
                    "provider": "ocr",
                    "ocr": {
                        "engine_type": "generic",
                        "endpoint_url": bad_url,
                        "api_token": "secret_bad_url_tok",
                    },
                }
            }
        )
        with pytest.raises(OcrPluginError) as exc_info:
            await ocr_parser.parse_page_image(png, 1, {})
        assert "secret_bad_url_tok" not in str(exc_info.value)

    # 2. httpx.InvalidURL 与 httpx.TooManyRedirects 均统一转为中文 OcrPluginError 且脱敏
    special_token = "tok/abc+123=xyz"
    encoded_query_secret = "sec%2Fret%2B9"
    decoded_query_secret = "sec/ret+9"
    endpoint = f"http://127.0.0.1:9001/ocr?token={encoded_query_secret}"
    loader.update_web_settings(
        {
            "parser": {
                "provider": "ocr",
                "ocr": {
                    "engine_type": "generic",
                    "endpoint_url": endpoint,
                    "api_token": special_token,
                },
            }
        }
    )

    httpx_mock.add_exception(
        httpx.InvalidURL(f"Invalid URL containing {special_token} and {encoded_query_secret}"),
        url=endpoint,
    )
    with pytest.raises(OcrPluginError) as invalid_exc:
        await ocr_parser.parse_page_image(png, 1, {})
    assert special_token not in str(invalid_exc.value)
    assert encoded_query_secret not in str(invalid_exc.value)
    assert "[REDACTED]" in str(invalid_exc.value)

    httpx_mock.add_exception(
        httpx.TooManyRedirects(f"Exceeded max redirects with {decoded_query_secret}"),
        url=endpoint,
    )
    with pytest.raises(OcrPluginError) as redir_exc:
        await ocr_parser.parse_page_image(png, 1, {})
    assert decoded_query_secret not in str(redir_exc.value)
    assert "[REDACTED]" in str(redir_exc.value)

    # 3. HTTP 401 / 403 响应体同时回显编码态与解码态令牌，必须 100% 脱敏为 [REDACTED]
    from urllib.parse import quote, quote_plus

    encoded_api_tok = quote(special_token, safe="")
    plus_api_tok = quote_plus(special_token)
    for status_code in (401, 403):
        httpx_mock.add_response(
            url=endpoint,
            method="POST",
            status_code=status_code,
            text=(
                f"Denied raw={special_token} q={encoded_api_tok} qp={plus_api_tok} "
                f"uraw={decoded_query_secret} uenc={encoded_query_secret}"
            ),
        )
        with pytest.raises(OcrPluginError) as auth_exc:
            await ocr_parser.parse_page_image(png, 1, {})
        err_str = str(auth_exc.value)
        assert str(status_code) in err_str
        for leaked in (
            special_token,
            encoded_api_tok,
            plus_api_tok,
            decoded_query_secret,
            encoded_query_secret,
        ):
            assert leaked not in err_str
        assert "[REDACTED]" in err_str


def test_topic_review_plain_md_and_unsafe_figure_isolation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """验证无配图专题导出单个 .md 文件，且越界配图路径在导出阶段被安全拦截并写入告警。"""
    _clear_env_vars(monkeypatch)
    loader, db, router, _dm, exporter = _build_test_env(tmp_path)
    engine = KnowledgeEngine(db, router)
    payload = _sample_topic_review_payload()

    review_id = "tr-plain-sec-001"
    with db.connect() as conn:
        conn.execute(
            """
            INSERT INTO topic_review_guides (
                id, title, stage, grade, subject, unit_ids_json,
                sections_json, is_user_edited, version, previous_snapshot_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, 0, 1, NULL)
            """,
            (
                review_id,
                "无图与配图安全边界专题",
                "junior",
                "八年级",
                "物理",
                "[]",
                json.dumps(payload, ensure_ascii=False),
            ),
        )

    # 1. 无配图导出单个 .md
    plain_art = exporter.export_topic_review(review_id, "md")
    assert plain_art.file_path.suffix == ".md"
    assert plain_art.media_type.startswith("text/markdown")
    assert "无图与配图安全边界专题" in plain_art.file_path.read_text(encoding="utf-8")

    # 2. 挂接越界配图路径，导出应自动拦截该图并记录 warnings，绝不泄露或崩溃
    outside_secret = tmp_path / "secret_note.png"
    outside_secret.write_bytes(_create_raster_png_bytes(40, 40))
    with db.connect() as conn:
        conn.execute(
            """
            INSERT INTO figure_assets (
                id, owner_type, owner_id, source_type, file_path,
                svg_content, caption, width_percent, crop_meta_json
            ) VALUES (?, 'knowledge', ?, 'upload', ?, '', '越界图', 50, '{}')
            """,
            ("fig-evil-tr-1", review_id, str(outside_secret)),
        )

    blocked_art = exporter.export_topic_review(review_id, "md")
    assert blocked_art.file_path.suffix == ".md"
    assert any("越界" in w for w in blocked_art.warnings)
    assert engine.get_topic_review(review_id) is not None


def _seed_cross_book_units(db: DatabaseManager) -> dict[str, str]:
    """构建两本初中数学教材、一本初中英语教材与一本高中数学教材，覆盖已修订讲义与已解析文本页。"""
    tb_math_7a = "tb-math-7a"
    tb_math_7b = "tb-math-7b"
    tb_eng_7a = "tb-eng-7a"
    tb_math_senior = "tb-math-senior"

    u_math_7a = "u-math-7a-1"
    u_math_7b = "u-math-7b-1"
    u_eng_7a = "u-eng-7a-1"
    u_math_senior = "u-math-senior-1"

    guide_7a_secs = KnowledgeSections(
        mindmap_mermaid="mindmap\n  root((一元一次方程))\n    移项法则\n    去分母",
        core_points=[
            {
                "title": "一元一次方程同解变形",
                "summary": "等式两边同乘最简公分母时不能漏乘常数项。",
                "detail_md": "解方程 $2x - 1 = 5$ 时先移项再合并同类项。",
                "page_refs": [12],
            }
        ],
        key_difficulties=[
            {
                "title": "教师已修订特色重点：含参一元一次方程整数解问题",
                "difficulty_analysis": "需先化为 $ax=b$ 再分类讨论系数整除性。",
                "breakthrough_method": "先分离参数，再枚举约数。",
                "page_refs": [15],
            }
        ],
        common_pitfalls=[],
        worked_examples=[],
        tianjin_exam_tips=["天津七年级期中常结合实际应用题考查列方程。"],
    )

    with db.connect() as conn:
        books = [
            (
                tb_math_7a,
                "人教版数学七年级上册",
                "junior",
                "7",
                "上册",
                "数学",
                "人教版",
                "2024",
                "local",
                "/tmp/math7a.pdf",
                "sha-m7a",
                120,
                "confirmed",
            ),
            (
                tb_math_7b,
                "人教版数学七年级下册",
                "junior",
                "7",
                "下册",
                "数学",
                "人教版",
                "2024",
                "local",
                "/tmp/math7b.pdf",
                "sha-m7b",
                120,
                "confirmed",
            ),
            (
                tb_eng_7a,
                "外研版英语七年级上册",
                "junior",
                "7",
                "上册",
                "英语",
                "外研版",
                "2024",
                "local",
                "/tmp/eng7a.pdf",
                "sha-e7a",
                100,
                "confirmed",
            ),
            (
                tb_math_senior,
                "人教A版高中数学必修一",
                "senior",
                "高一",
                "上册",
                "数学",
                "人教A版",
                "2024",
                "local",
                "/tmp/math_s1.pdf",
                "sha-ms1",
                140,
                "confirmed",
            ),
        ]
        conn.executemany(
            """
            INSERT INTO textbooks (
                id, title, stage, grade, term, subject, publisher_version, edition_year,
                source_type, file_path, sha256, page_count, toc_status
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            books,
        )
        units = [
            (u_math_7a, tb_math_7a, None, "unit", "第三章 一元一次方程", 1, 10, 20, "parsed"),
            (u_math_7b, tb_math_7b, None, "unit", "第八章 二元一次方程组", 1, 5, 18, "parsed"),
            (u_eng_7a, tb_eng_7a, None, "unit", "Module 1 My Classmates", 1, 2, 10, "parsed"),
            (u_math_senior, tb_math_senior, None, "unit", "第一章 集合与常用逻辑用语", 1, 1, 15, "parsed"),
        ]
        conn.executemany(
            """
            INSERT INTO textbook_units (
                id, textbook_id, parent_id, level, title, sort_order, start_page, end_page, parse_status
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            units,
        )
        # 七上数学插入已修订讲义
        conn.execute(
            """
            INSERT INTO knowledge_guides (
                id, textbook_id, unit_id, granularity, sections_json, is_user_edited, version
            ) VALUES (?, ?, ?, 'unit', ?, 1, 2)
            """,
            ("guide-m7a", tb_math_7a, u_math_7a, guide_7a_secs.model_dump_json()),
        )
        # 七下数学仅插入 parsed_pages，验证自动回退摘要聚合
        conn.execute(
            """
            INSERT INTO parsed_pages (
                id, textbook_id, page_no, parser_type, markdown_content, has_figures, quality_flag
            ) VALUES (?, ?, 6, 'text', ?, 0, 'ok')
            """,
            (
                "page-m7b-6",
                tb_math_7b,
                "### 8.2 消元解二元一次方程组\n核心思想为代入消元法与加减消元法，解形如 $\\begin{cases} x+y=5 \\\\ x-y=1 \\end{cases}$ 的方程组。",
            ),
        )

    return {
        "u_math_7a": u_math_7a,
        "u_math_7b": u_math_7b,
        "u_eng_7a": u_eng_7a,
        "u_math_senior": u_math_senior,
    }


def _sample_topic_review_payload() -> dict[str, Any]:
    """构造跨单元总复习专题讲义标准 JSON 载荷。"""
    return {
        "mindmap_mermaid": (
            "flowchart TD\n"
            '    root["一次方程专题总复习"] --> A["一元一次方程"]\n'
            '    root --> B["二元一次方程组"]\n'
            '    A --> C["消元转化思想"]\n'
            '    B --> C'
        ),
        "cross_unit_themes": [
            {
                "title": "专题一：从一元到二元的方程转化与消元思想",
                "summary": r"将二元一次方程组通过代入或加减消元转化为一元一次方程求解，如 $x+y=5$。",
                "unit_titles": ["第三章 一元一次方程", "第八章 二元一次方程组"],
                "core_ideas": ["等式性质同解变形", "消元降维思想"],
            }
        ],
        "key_connections": [
            {
                "title": "含参方程整数解与消元法的综合衔接",
                "from_topic": "含参一元一次方程",
                "to_topic": "含参方程组同解问题",
                "connection": r"先消元得到单一参数方程 $ax=b$，再结合整数整除性讨论参数取值。",
            }
        ],
        "high_freq_pitfalls": [
            {
                "title": "去分母漏乘常数项与移项未变号对比",
                "misconception": "方程两边同乘公分母时仅乘含未知数项，或加减消元时符号相减出错。",
                "correction": "用括号包住分子整体乘公分母；加减消元先明确两式相加还是相减。",
            }
        ],
        "exam_sprint_strategy": [
            {
                "title": "三轮冲刺计划：基础保分—题型归类—压轴建模",
                "phase": "考前两周",
                "action_plan": "每日限时训练 3 道解方程与 1 道实际应用建模题，核对步骤规范。",
            }
        ],
        "tianjin_exam_tips": [
            "天津七年级期末解答题常以方案选择与分段计费形式考查方程建模能力。",
            "务必在作答末尾检验解是否符合实际生活意义（如人数为正整数）。",
        ],
    }


async def test_topic_review_cross_unit_generate_edit_rollback_and_export(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    httpx_mock: HTTPXMock,
) -> None:
    """跨册两单元生成总复习专题、跨学科/跨学段校验、修订回滚以及三格式导出验证。"""
    _clear_env_vars(monkeypatch)
    loader, db, router, diagram_manager, exporter = _build_test_env(tmp_path)
    ids = _seed_cross_book_units(db)
    engine = KnowledgeEngine(db, router)

    # 1. 参数与跨学科 / 跨学段校验必须立即抛出 ValueError
    with pytest.raises(ValueError, match="unit_ids"):
        await engine.generate_topic_review("空专题", "junior", "7", "数学", [])

    with pytest.raises(ValueError, match="学科"):
        await engine.generate_topic_review(
            "跨学科混选",
            "junior",
            "7",
            "数学",
            [ids["u_math_7a"], ids["u_eng_7a"]],
        )

    with pytest.raises(ValueError, match="学段"):
        await engine.generate_topic_review(
            "跨学段混选",
            "junior",
            "7",
            "数学",
            [ids["u_math_7a"], ids["u_math_senior"]],
        )

    # 2. 跨两本同段同科教材（七上 + 七下数学）正常生成专题讲义
    #    同时验证 TopicReviewSections 对恶意 Mermaid 标签的自动安全回退
    bad_svg_mermaid_payload = {
        **_sample_topic_review_payload(),
        "mindmap_mermaid": "mindmap\n  root((方程))<script>alert(1)</script>\n  消元法",
    }
    httpx_mock.add_response(
        url="https://mock-llm.invalid/v1/chat/completions",
        method="POST",
        status_code=200,
        json={
            "model": "mock-model",
            "choices": [
                {
                    "message": {
                        "role": "assistant",
                        "content": json.dumps(bad_svg_mermaid_payload, ensure_ascii=False),
                    }
                }
            ],
            "usage": {"prompt_tokens": 220, "completion_tokens": 360, "total_tokens": 580},
        },
    )

    created = await engine.generate_topic_review(
        title="七年级数学一次方程跨册总复习专题",
        stage="junior",
        grade="七年级",
        subject="数学",
        unit_ids=[ids["u_math_7a"], ids["u_math_7b"]],
    )
    review_id = created["id"]
    assert created["title"] == "七年级数学一次方程跨册总复习专题"
    assert created["stage"] == "junior"
    assert created["subject"] == "数学"
    assert created["unit_ids"] == [ids["u_math_7a"], ids["u_math_7b"]]
    assert created["version"] == 1
    assert created["is_user_edited"] is False
    assert created["has_previous_snapshot"] is False
    assert created["token_usage"]["total_tokens"] == 580
    # 恶意 <script> Mermaid 已回退为安全 flowchart TD
    assert created["sections"]["mindmap_mermaid"].startswith("flowchart TD")
    assert "<script" not in created["sections"]["mindmap_mermaid"].lower()

    # 检查发往大模型的上下文确实包含已修订讲义亮点与第二单元回退摘要
    req_body = json.loads(httpx_mock.get_requests()[-1].content.decode("utf-8"))
    prompt_text = req_body["messages"][1]["content"]
    assert "含参一元一次方程整数解问题" in prompt_text
    assert "代入消元法与加减消元法" in prompt_text

    # 3. 列表与单条查询
    listed = engine.list_topic_reviews(stage="junior", subject="数学")
    assert [item["id"] for item in listed] == [review_id]
    assert engine.list_topic_reviews(stage="senior", subject="数学") == []
    fetched = engine.get_topic_review(review_id)
    assert fetched is not None
    assert fetched["id"] == review_id

    # 4. 在线修订递增 version 并保存单步快照，随后精确回滚
    clean_payload = _sample_topic_review_payload()
    edited_sections = TopicReviewSections.model_validate(
        {
            **clean_payload,
            "exam_sprint_strategy": [
                {
                    "title": "教研修订冲刺策略：重点攻克含参方程分类讨论",
                    "phase": "考前一周",
                    "action_plan": "精练 5 道含参同解大题。",
                }
            ],
        }
    )
    updated = engine.update_topic_review(
        review_id,
        edited_sections,
        title="七年级数学一次方程期中冲刺专题（修订版）",
    )
    assert updated["version"] == 2
    assert updated["is_user_edited"] is True
    assert updated["has_previous_snapshot"] is True
    assert updated["title"] == "七年级数学一次方程期中冲刺专题（修订版）"
    assert (
        updated["sections"]["exam_sprint_strategy"][0]["title"]
        == "教研修订冲刺策略：重点攻克含参方程分类讨论"
    )

    rolled_back = engine.rollback_topic_review(review_id)
    assert rolled_back["is_user_edited"] is False
    assert rolled_back["has_previous_snapshot"] is False
    assert rolled_back["title"] == "七年级数学一次方程跨册总复习专题"
    assert (
        rolled_back["sections"]["exam_sprint_strategy"][0]["title"]
        == "三轮冲刺计划：基础保分—题型归类—压轴建模"
    )
    with pytest.raises(ValueError, match="快照"):
        engine.rollback_topic_review(review_id)

    # 先更新一次使之具有完整合法 flowchart mermaid 与挂接经消毒 SVG 配图，再验三格式导出
    diagram_manager.attach_svg_figure(
        "knowledge",
        review_id,
        '<svg xmlns="http://www.w3.org/2000/svg" width="120" height="80" viewBox="0 0 120 80" onload="evil()"><script>alert(1)</script><line x1="10" y1="60" x2="110" y2="20" stroke="#2563eb" stroke-width="2"/></svg>',
        caption="方程消元转化示意图",
        width_percent=50,
    )
    engine.update_topic_review(review_id, TopicReviewSections.model_validate(clean_payload))

    # 5. 三格式导出验证（.md/.zip、真实 Pandoc .docx、真实 Chrome .pdf）
    md_art = exporter.export_topic_review(review_id, "md")
    assert isinstance(md_art, ExportArtifact)
    assert md_art.file_path.is_file()
    assert md_art.file_path.suffix == ".zip"
    with zipfile.ZipFile(md_art.file_path) as zf:
        md_names = [n for n in zf.namelist() if n.endswith(".md")]
        svg_names = [n for n in zf.namelist() if n.startswith("assets/") and n.endswith(".svg")]
        assert len(md_names) == 1
        assert len(svg_names) == 1
        md_text = zf.read(md_names[0]).decode("utf-8")
        svg_text = zf.read(svg_names[0]).decode("utf-8")
        assert "```mermaid" in md_text
        assert "专题一：从一元到二元的方程转化与消元思想" in md_text
        assert "天津七年级期末解答题" in md_text
        assert "<script" not in svg_text.lower()
        assert "onload" not in svg_text.lower()

    docx_art = exporter.export_topic_review(review_id, "docx")
    assert docx_art.file_path.is_file()
    assert docx_art.file_path.suffix == ".docx"
    with zipfile.ZipFile(docx_art.file_path) as zf:
        doc_xml = zf.read("word/document.xml").decode("utf-8")
        assert "<m:oMath" in doc_xml
        assert "专题一：从一元到二元的方程转化与消元思想" in doc_xml
        assert any(n.startswith("word/media/") and n.endswith(".png") for n in zf.namelist())
        for raw_key in ("unit_titles", "from_topic", "to_topic", "action_plan", "misconception"):
            assert raw_key not in doc_xml

    pdf_art = exporter.export_topic_review(review_id, "pdf")
    assert pdf_art.file_path.is_file()
    assert pdf_art.file_path.suffix == ".pdf"
    with pymupdf.open(pdf_art.file_path) as pdf_doc:
        assert pdf_doc.page_count >= 1
        pdf_text = "\n".join(p.get_text("text") for p in pdf_doc)
        pdf_fonts = {f[3] for p in pdf_doc for f in p.get_fonts()}
    assert "七年级数学一次方程跨册总复习专题" in pdf_text
    assert "跨单元核心专题串联" in pdf_text
    assert "天津考情" in pdf_text
    assert "file:///" not in pdf_text
    assert any("KaTeX" in font_name for font_name in pdf_fonts)

    # 非法导出格式与不存在专题 ID 拦截
    with pytest.raises(ExporterError):
        exporter.export_topic_review(review_id, "txt")  # type: ignore[arg-type]
    with pytest.raises(ExporterError, match="不存在"):
        exporter.export_topic_review("non-existent-review", "md")

    # 6. 删除专题讲义
    assert engine.delete_topic_review(review_id) is True
    assert engine.get_topic_review(review_id) is None
    assert engine.delete_topic_review(review_id) is False
