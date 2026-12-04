"""Task 5 单元测试：双通道教材获取（zxx.edu.cn 目录同步与双模式合规凭据拉取 + 本地 PDF 导入去重）。"""

from __future__ import annotations

import base64
import hashlib
import hmac
import logging
import os
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import pymupdf
import httpx
import pytest
import yaml
from pytest_httpx import HTTPXMock

from app.config.loader import ConfigLoader
from app.config.secrets_store import SecretMaskingFilter, SecretsStore
from app.db.connection import DatabaseManager
from app.sources import (
    LocalPdfSource,
    SourceAccessError,
    ZxxPlatformSource,
    build_zxx_auth_headers,
)
from app.tianjin.registry import TianjinRegistry

REPO_ROOT = Path(__file__).resolve().parents[3]
VERSIONS_YAML = REPO_ROOT / "configs" / "tianjin" / "textbook_versions.yaml"
BLUEPRINTS_YAML = REPO_ROOT / "configs" / "tianjin" / "exam_blueprints.yaml"


def _clear_env_vars(monkeypatch: pytest.MonkeyPatch) -> None:
    """清理测试环境中的 LEARNEASY_* 与系统代理变量，避免宿主机代理或环境变量干扰离线单测。"""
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


def _create_sample_pdf_bytes(page_count: int = 3, label: str = "LearnEasy") -> bytes:
    """使用 PyMuPDF 程序化构造指定页数的有效 PDF 字节流。"""
    doc = pymupdf.open()
    try:
        for idx in range(1, page_count + 1):
            page = doc.new_page(width=595, height=842)
            page.insert_text((72, 100), f"{label} - Page {idx}", fontsize=16)
        return doc.tobytes()
    finally:
        doc.close()


def _build_test_context(
    tmp_path: Path,
    *,
    zxx_platform_cfg: dict[str, Any] | None = None,
    secrets_map: dict[str, str] | None = None,
) -> tuple[ConfigLoader, DatabaseManager, SecretsStore, TianjinRegistry]:
    """构建测试专用的 ConfigLoader、DatabaseManager、SecretsStore 与 TianjinRegistry。"""
    data_dir = tmp_path / "data"
    local_import_dir = data_dir / "local_imports"
    export_dir = data_dir / "exports"
    data_dir.mkdir(parents=True, exist_ok=True)
    local_import_dir.mkdir(parents=True, exist_ok=True)
    export_dir.mkdir(parents=True, exist_ok=True)

    db = DatabaseManager(data_dir / "learneasy_test.db")
    db.run_migrations()

    secrets = SecretsStore(data_dir / "secrets.json")
    if secrets_map:
        secrets.save(secrets_map)

    default_zxx_cfg: dict[str, Any] = {
        "version_url": "https://mock-platform.invalid/catalog/version.json",
        "catalog_base_url": "https://mock-platform.invalid/catalog/parts",
        "detail_url_template": "https://mock-platform.invalid/resources/{content_id}/detail.json",
        "pdf_url_template": "https://mock-cdn.invalid/assets/{content_id}.pkg/pdf.pdf",
        "preview_url_template": "https://mock-web.invalid/detail?contentId={content_id}",
        "timeout_seconds": 15.0,
        "user_agent": "LearnEasy-Test-Agent/1.0",
    }
    if zxx_platform_cfg:
        default_zxx_cfg.update(zxx_platform_cfg)

    yaml_path = tmp_path / "settings.yaml"
    yaml_payload = {
        "paths": {
            "data_dir": str(data_dir),
            "db_path": str(data_dir / "learneasy_test.db"),
            "secrets_path": str(data_dir / "secrets.json"),
            "tianjin_config_dir": str(REPO_ROOT / "configs" / "tianjin"),
            "local_import_dir": str(local_import_dir),
            "export_dir": str(export_dir),
        },
        "zxx_platform": default_zxx_cfg,
    }
    yaml_path.write_text(yaml.safe_dump(yaml_payload, allow_unicode=True), encoding="utf-8")

    loader = ConfigLoader(yaml_path, db, secrets)
    registry = TianjinRegistry(VERSIONS_YAML, BLUEPRINTS_YAML, db)
    return loader, db, secrets, registry


async def test_zxx_sync_catalog_and_tianjin_matching(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    httpx_mock: HTTPXMock,
) -> None:
    """验证分片目录同步入库 SQLite、天津主流版本高亮推荐与区县覆盖匹配。"""
    _clear_env_vars(monkeypatch)
    loader, db, _, registry = _build_test_context(tmp_path)
    source = ZxxPlatformSource(loader, db, registry)

    # 1. Mock version_url 返回逗号分隔的两个分片地址（1 个完整 URL + 1 个相对分片文件名）
    httpx_mock.add_response(
        url="https://mock-platform.invalid/catalog/version.json",
        method="GET",
        status_code=200,
        json={
            "module": "tch_material",
            "module_version": 20260401,
            "urls": "https://mock-platform.invalid/catalog/parts/part_100.json,part_101.json",
        },
    )

    # 分片 1：含天津主流人教精通版小学英语、非天津 PEP 版小学英语、小学人教数学
    httpx_mock.add_response(
        url="https://mock-platform.invalid/catalog/parts/part_100.json",
        method="GET",
        status_code=200,
        json=[
            {
                "id": "eng-pep-3a",
                "title": "义务教育教科书·英语（PEP）（三年级起点）三年级上册",
                "tag_list": [
                    {"tag_name": "小学"},
                    {"tag_name": "英语"},
                    {"tag_name": "三年级"},
                    {"tag_name": "上册"},
                    {"tag_name": "人教PEP版"},
                    {"tag_name": "人民教育出版社"},
                ],
                "tag_paths": ["zxx/小学/英语/人教PEP版/三年级/上册"],
            },
            {
                "id": "eng-jingtong-3a",
                "title": "义务教育教科书·英语（精通）（三年级起点）三年级上册",
                "tag_list": [
                    {"tag_name": "小学"},
                    {"tag_name": "英语"},
                    {"tag_name": "三年级"},
                    {"tag_name": "上册"},
                    {"tag_name": "人教精通版"},
                    {"tag_name": "人民教育出版社"},
                ],
                "tag_paths": ["zxx/小学/英语/人教精通版/三年级/上册"],
                "custom_properties": {"edition_year": "2024"},
            },
            {
                "id": "math-rjb-3a",
                "title": "义务教育教科书·数学 三年级上册",
                "tag_list": [
                    {"tag_name": "小学"},
                    {"tag_name": "数学"},
                    {"tag_name": "三年级"},
                    {"tag_name": "上册"},
                    {"tag_name": "人教版"},
                ],
                "tag_paths": ["zxx/小学/数学/人教版/三年级/上册"],
            },
        ],
    )

    # 分片 2：含小学科学（教科版 vs 人教鄂教版，验证区县切换）及高中数学（人教A版 vs 人教B版）
    httpx_mock.add_response(
        url="https://mock-platform.invalid/catalog/parts/part_101.json",
        method="GET",
        status_code=200,
        json={
            "items": [
                {
                    "content_id": "sci-jk-3a",
                    "global_title": {"zh-CN": "义务教育教科书·科学 三年级上册（教科版）"},
                    "tag_paths": ["zxx/小学/科学/教科版/三年级/上册"],
                },
                {
                    "content_id": "sci-rjej-3a",
                    "title": "义务教育教科书·科学 三年级上册（人教鄂教版）",
                    "tag_paths": ["zxx/小学/科学/人教鄂教版/三年级/上册"],
                },
                {
                    "content_id": "hs-math-rja-1",
                    "title": "普通高中教科书·数学 必修 第一册（A版）",
                    "tag_paths": ["zxx/高中/数学/人教A版/必修第一册"],
                },
                {
                    "content_id": "hs-math-rjb-1",
                    "title": "普通高中教科书·数学 必修 第一册（B版）",
                    "tag_paths": ["zxx/高中/数学/人教B版/必修第一册"],
                },
            ]
        },
    )

    sync_summary = await source.sync_catalog()
    assert sync_summary["synced_count"] == 7
    assert sync_summary["part_count"] == 2

    # 校验 SQLite platform_catalog_cache 已完整写入
    with db.connect() as conn:
        rows = conn.execute("SELECT * FROM platform_catalog_cache").fetchall()
    assert len(rows) == 7

    # 2. 检索小学英语：应自动将人教精通版排在首位并标为 tianjin_recommended=True
    eng_results = source.search_catalog(stage="primary", subject="英语")
    assert len(eng_results) == 2
    top_item = eng_results[0]
    second_item = eng_results[1]

    assert top_item["content_id"] == "eng-jingtong-3a"
    assert top_item["publisher_version"] == "人教精通版"
    assert top_item["tianjin_recommended"] is True
    assert top_item["match_score"] > second_item["match_score"]
    assert top_item["preview_url"] == "https://mock-web.invalid/detail?contentId=eng-jingtong-3a"

    assert second_item["content_id"] == "eng-pep-3a"
    assert second_item["tianjin_recommended"] is False

    # 3. only_tianjin_matched=True 仅返回推荐项；同时验证数字年级 "3"、学期 "上册" 与关键词 "精通" 过滤
    only_matched_eng = source.search_catalog(
        stage="primary",
        grade="3",
        term="上册",
        subject="英语",
        keyword="精通",
        only_tianjin_matched=True,
    )
    assert [item["content_id"] for item in only_matched_eng] == ["eng-jingtong-3a"]

    # 4. 高中数学：人教A版推荐，人教B版不推荐
    hs_math = source.search_catalog(stage="senior", subject="数学")
    assert hs_math[0]["content_id"] == "hs-math-rja-1"
    assert hs_math[0]["tianjin_recommended"] is True
    assert hs_math[1]["content_id"] == "hs-math-rjb-1"
    assert hs_math[1]["tianjin_recommended"] is False

    # 5. 验证区县配置生效：default 推荐教科版科学，binhai 推荐人教鄂教版科学
    sci_default = source.search_catalog(stage="primary", subject="科学", district="default")
    assert sci_default[0]["content_id"] == "sci-jk-3a"
    assert sci_default[0]["tianjin_recommended"] is True
    assert sci_default[1]["tianjin_recommended"] is False

    sci_binhai = source.search_catalog(stage="primary", subject="科学", district="binhai")
    assert sci_binhai[0]["content_id"] == "sci-rjej-3a"
    assert sci_binhai[0]["tianjin_recommended"] is True
    assert sci_binhai[1]["tianjin_recommended"] is False

    # 6. 验证异常协议响应抛出 PROTOCOL_CHANGED
    httpx_mock.add_response(
        url="https://mock-platform.invalid/catalog/version.json",
        method="GET",
        status_code=200,
        json={"unexpected_key": "missing_urls"},
    )
    with pytest.raises(SourceAccessError) as exc_info:
        await source.sync_catalog()
    assert exc_info.value.code == "PROTOCOL_CHANGED"


def test_zxx_auth_static_passthrough_and_mac_header_generation() -> None:
    """验证静态 Cookie / X-ND-AUTH 透传与 access_token + mac_key 标准 HMAC-SHA256 MAC 头生成。"""
    target_url = "https://mock-cdn.invalid/assets/book-01.pkg/pdf.pdf?version=2"

    # 1. 未配置凭据时返回空字典
    assert build_zxx_auth_headers(target_url, "GET", {}) == {}
    assert build_zxx_auth_headers(target_url, "GET", {"zxx.access_token": "only-token"}) == {}

    # 2. 静态 Cookie 与 X-ND-AUTH 透传（兼容别名与规范键名）
    static_headers = build_zxx_auth_headers(
        target_url,
        "GET",
        {
            "zxx.cookie": "sid=abc123; session=xyz",
            "zxx_platform.x_nd_auth": "ND-STATIC-TOKEN-VALUE",
        },
    )
    assert static_headers == {
        "Cookie": "sid=abc123; session=xyz",
        "X-ND-AUTH": "ND-STATIC-TOKEN-VALUE",
    }

    # 3. access_token + mac_key 构造标准 HMAC-SHA256 X-ND-AUTH 头，并可独立复算验证
    fixed_nonce = "1733280000000:a1b2c3d4"
    access_token = "nd-user-token-998877"
    mac_key = "nd-secret-mac-key-554433"
    mac_headers = build_zxx_auth_headers(
        target_url,
        "get",
        {
            "zxx.access_token": access_token,
            "zxx.mac_key": mac_key,
        },
        nonce=fixed_nonce,
    )
    assert set(mac_headers.keys()) == {"X-ND-AUTH"}
    header_val = mac_headers["X-ND-AUTH"]
    assert header_val.startswith("MAC ")

    # 解析 MAC id="...",nonce="...",mac="..."
    parsed_parts: dict[str, str] = {}
    for segment in header_val[4:].split(","):
        key, raw_val = segment.strip().split("=", 1)
        parsed_parts[key.strip()] = raw_val.strip().strip('"')

    assert parsed_parts["id"] == access_token
    assert parsed_parts["nonce"] == fixed_nonce

    # 独立按规范复算 HMAC-SHA256
    url_parts = urlsplit(target_url)
    request_uri = f"{url_parts.path}?{url_parts.query}"
    canonical = f"{fixed_nonce}\nGET\n{request_uri}\n{url_parts.netloc}\n"
    expected_mac = base64.b64encode(
        hmac.new(mac_key.encode("utf-8"), canonical.encode("utf-8"), hashlib.sha256).digest()
    ).decode("ascii")
    assert parsed_parts["mac"] == expected_mac

    # 不指定 nonce 时应自动生成非空 nonce 并包含时间戳与随机串
    auto_headers = build_zxx_auth_headers(
        target_url,
        "GET",
        {"zxx.access_token": access_token, "zxx.mac_key": mac_key},
    )
    assert auto_headers["X-ND-AUTH"].startswith(f'MAC id="{access_token}",nonce="')


async def test_zxx_download_graceful_degradation_on_401_403_and_missing_auth(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    httpx_mock: HTTPXMock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """验证缺凭据/401/403/验证码HTML/非PDF 优雅降级抛出对应 SourceAccessError 且无凭据泄露，以及有效 PDF 成功入库。"""
    _clear_env_vars(monkeypatch)
    # 模拟宿主机代理环境变量，确保对本地回环测试端点也使用直连
    monkeypatch.setenv("ALL_PROXY", "socks5://127.0.0.1:10809")

    loader, db, secrets, registry = _build_test_context(
        tmp_path,
        zxx_platform_cfg={
            "pdf_url_template": "http://127.0.0.1:18080/assets/{content_id}.pkg/pdf.pdf",
            "preview_url_template": "https://mock-web.invalid/detail?contentId={content_id}",
        },
    )
    source = ZxxPlatformSource(loader, db, registry)

    # 先写入一条目录缓存记录，用于验证元数据自动继承
    with db.connect() as conn:
        conn.execute(
            """
            INSERT INTO platform_catalog_cache (
                content_id, title, stage, grade, term, subject, publisher_version,
                tag_paths_json, preview_url, download_meta_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "book-tj-001",
                "小学英语三年级上册（人教精通版）",
                "primary",
                "3",
                "上册",
                "英语",
                "人教精通版",
                '["小学", "英语", "三年级", "上册", "人教精通版"]',
                "https://mock-web.invalid/detail?contentId=book-tj-001",
                "{}",
            ),
        )

    # 1. 凭据缺失 -> 立即抛出 AUTH_MISSING，不发请求
    with pytest.raises(SourceAccessError) as exc_missing:
        await source.download_textbook("book-tj-001")
    assert exc_missing.value.code == "AUTH_MISSING"
    assert exc_missing.value.preview_url == "https://mock-web.invalid/detail?contentId=book-tj-001"
    assert "本地" in exc_missing.value.fallback_hint
    assert len(httpx_mock.get_requests()) == 0

    # 2. 配置静态 Cookie，模拟 HTTP 401 且服务端回显凭据 -> AUTH_EXPIRED 且严禁明文泄露
    secret_cookie = "SESSION=ultra_secret_cookie_99887766"
    secrets.save({"zxx.cookie": secret_cookie})

    root_logger = logging.getLogger()
    mask_filter = SecretMaskingFilter(secrets)
    root_logger.addFilter(mask_filter)
    try:
        with caplog.at_level(logging.WARNING):
            httpx_mock.add_response(
                url="http://127.0.0.1:18080/assets/book-tj-001.pkg/pdf.pdf",
                method="GET",
                status_code=401,
                text=f"Unauthorized for Cookie: {secret_cookie}",
            )
            with pytest.raises(SourceAccessError) as exc_401:
                await source.download_textbook("book-tj-001")
        assert exc_401.value.code == "AUTH_EXPIRED"
        assert exc_401.value.preview_url == "https://mock-web.invalid/detail?contentId=book-tj-001"
        assert "本地" in exc_401.value.fallback_hint
        assert secret_cookie not in exc_401.value.message
        assert secret_cookie not in caplog.text

        # 3. HTTP 403 -> CAPTCHA_OR_FORBIDDEN
        httpx_mock.add_response(
            url="http://127.0.0.1:18080/assets/book-tj-001.pkg/pdf.pdf",
            method="GET",
            status_code=403,
            text=f"Forbidden token {secret_cookie}",
        )
        with pytest.raises(SourceAccessError) as exc_403:
            await source.download_textbook("book-tj-001")
        assert exc_403.value.code == "CAPTCHA_OR_FORBIDDEN"
        assert exc_403.value.preview_url == "https://mock-web.invalid/detail?contentId=book-tj-001"
        assert secret_cookie not in exc_403.value.message

        # 4. HTTP 200 返回 HTML 验证码拦截页 -> CAPTCHA_OR_FORBIDDEN
        httpx_mock.add_response(
            url="http://127.0.0.1:18080/assets/book-tj-001.pkg/pdf.pdf",
            method="GET",
            status_code=200,
            headers={"Content-Type": "text/html; charset=utf-8"},
            text="<!DOCTYPE html><html><body>请先完成人机验证码验证</body></html>",
        )
        with pytest.raises(SourceAccessError) as exc_captcha:
            await source.download_textbook("book-tj-001")
        assert exc_captcha.value.code == "CAPTCHA_OR_FORBIDDEN"
        assert exc_captcha.value.preview_url == "https://mock-web.invalid/detail?contentId=book-tj-001"
        assert "本地" in exc_captcha.value.fallback_hint

        # 5. HTTP 200 但响应非有效 PDF 字节 -> INVALID_PDF
        httpx_mock.add_response(
            url="http://127.0.0.1:18080/assets/book-tj-001.pkg/pdf.pdf",
            method="GET",
            status_code=200,
            headers={"Content-Type": "application/pdf"},
            content=b"NOT_A_VALID_PDF_STREAM",
        )
        with pytest.raises(SourceAccessError) as exc_bad_pdf:
            await source.download_textbook("book-tj-001")
        assert exc_bad_pdf.value.code == "INVALID_PDF"

        # 6. 改用 MAC 认证模式（清除 cookie，配置 access_token + mac_key），先验证 MAC 回显 401 脱敏
        secret_token = "ak_live_mac_token_112233"
        secret_mac_key = "sk_live_mac_key_445566"
        secrets.save(
            {"zxx.access_token": secret_token, "zxx.mac_key": secret_mac_key},
            delete_keys={"zxx.cookie"},
        )
        with caplog.at_level(logging.WARNING):
            httpx_mock.add_response(
                url="http://127.0.0.1:18080/assets/book-tj-001.pkg/pdf.pdf",
                method="GET",
                status_code=401,
                text=f'Invalid signature for MAC id="{secret_token}", key={secret_mac_key}',
            )
            with pytest.raises(SourceAccessError) as exc_mac_401:
                await source.download_textbook("book-tj-001")
        assert exc_mac_401.value.code == "AUTH_EXPIRED"
        assert secret_token not in exc_mac_401.value.message
        assert secret_mac_key not in exc_mac_401.value.message
        assert secret_token not in caplog.text
        assert secret_mac_key not in caplog.text

        valid_pdf_bytes = _create_sample_pdf_bytes(page_count=2, label="Zxx Textbook")

        httpx_mock.add_response(
            url="http://127.0.0.1:18080/assets/book-tj-001.pkg/pdf.pdf",
            method="GET",
            status_code=200,
            headers={"Content-Type": "application/pdf"},
            content=valid_pdf_bytes,
        )
        saved = await source.download_textbook("book-tj-001")
        assert saved["source_type"] == "zxx"
        assert saved["zxx_content_id"] == "book-tj-001"
        assert saved["title"] == "小学英语三年级上册（人教精通版）"
        assert saved["stage"] == "primary"
        assert saved["subject"] == "英语"
        assert saved["publisher_version"] == "人教精通版"
        assert saved["page_count"] == 2
        assert saved["deduplicated"] is False
        assert Path(saved["file_path"]).is_file()

        # 验证发出的请求头确实携带标准 MAC X-ND-AUTH，且无 Cookie
        last_req = httpx_mock.get_requests()[-1]
        assert last_req.headers["X-ND-AUTH"].startswith(f'MAC id="{secret_token}",nonce="')
        assert "cookie" not in {k.lower() for k in last_req.headers.keys()}

        # 再次下载同一文件 -> SHA-256 去重返回同一 id 且磁盘无副本
        httpx_mock.add_response(
            url="http://127.0.0.1:18080/assets/book-tj-001.pkg/pdf.pdf",
            method="GET",
            status_code=200,
            headers={"Content-Type": "application/pdf"},
            content=valid_pdf_bytes,
        )
        dup = await source.download_textbook("book-tj-001")
        assert dup["id"] == saved["id"]
        assert dup["deduplicated"] is True
        assert list((tmp_path / "data" / "textbooks").glob("*.pdf")) == [Path(saved["file_path"])]
    finally:
        root_logger.removeFilter(mask_filter)


def test_local_pdf_import_and_sha256_deduplication(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """验证本地 PDF 导入、PyMuPDF 页数校验、SHA-256 去重、损坏字节拒收与目录扫描批量入库。"""
    _clear_env_vars(monkeypatch)
    loader, db, _, _ = _build_test_context(tmp_path)
    local_source = LocalPdfSource(loader, db)

    pdf_3_pages = _create_sample_pdf_bytes(page_count=3, label="Tianjin English")
    expected_sha256 = hashlib.sha256(pdf_3_pages).hexdigest()

    # 1. 首次上传入库
    first = local_source.import_uploaded_pdf(
        filename="tj_primary_english_3a.pdf",
        content=pdf_3_pages,
        metadata={
            "title": "天津小学英语三年级上册",
            "stage": "primary",
            "grade": "3",
            "term": "上册",
            "subject": "英语",
            "publisher_version": "人教精通版",
            "edition_year": "2024",
        },
    )
    assert first["source_type"] == "local"
    assert first["zxx_content_id"] is None
    assert first["page_count"] == 3
    assert first["sha256"] == expected_sha256
    assert first["deduplicated"] is False
    assert first["toc_status"] == "pending"
    assert Path(first["file_path"]).is_file()

    # 2. 相同字节流换名再次导入 -> 返回同一记录 id 且磁盘不重复存放文件
    second = local_source.import_uploaded_pdf(
        filename="renamed_copy.pdf",
        content=pdf_3_pages,
        metadata={"title": "重复副本", "stage": "primary", "subject": "英语"},
    )
    assert second["id"] == first["id"]
    assert second["deduplicated"] is True
    assert second["file_path"] == first["file_path"]
    stored_files = list((tmp_path / "data" / "textbooks").glob("*.pdf"))
    assert len(stored_files) == 1

    # 3. 损坏的非 PDF 字节与伪造 PDF 头字节 -> 均抛出 SourceAccessError(code="INVALID_PDF")
    for bad_payload in (b"not a pdf at all", b"%PDF-1.7\ncorrupted-body-without-xref"):
        with pytest.raises(SourceAccessError) as exc_invalid:
            local_source.import_uploaded_pdf("broken.pdf", bad_payload, {"title": "坏文件"})
        assert exc_invalid.value.code == "INVALID_PDF"

    # 4. 扫描配置目录 settings.paths.local_import_dir：包含 1 个新 PDF、1 个重复 PDF、1 个损坏 PDF、1 个非 PDF 文本
    scan_dir = tmp_path / "data" / "local_imports"
    sub_dir = scan_dir / "math"
    sub_dir.mkdir(parents=True, exist_ok=True)

    new_pdf_bytes = _create_sample_pdf_bytes(page_count=4, label="Junior Math")
    (sub_dir / "junior_math_7a.pdf").write_bytes(new_pdf_bytes)
    (scan_dir / "duplicate_english.pdf").write_bytes(pdf_3_pages)
    (scan_dir / "corrupted.pdf").write_bytes(b"corrupted-binary-data")
    (scan_dir / "readme.txt").write_text("should be ignored", encoding="utf-8")

    scan_result = local_source.scan_local_directory()
    assert len(scan_result["imported"]) == 1
    assert len(scan_result["skipped_duplicates"]) == 1
    assert len(scan_result["failed"]) == 1

    imported_record = scan_result["imported"][0]
    assert imported_record["page_count"] == 4
    assert imported_record["title"] == "junior_math_7a"
    assert imported_record["deduplicated"] is False

    # 确认数据库中此时总共只有 2 本唯一教材
    with db.connect() as conn:
        count = conn.execute("SELECT COUNT(*) AS cnt FROM textbooks").fetchone()["cnt"]
    assert count == 2

    # 5. 验证路径穿越文件名被安全剥离，绝不越界写入 data/textbooks 之外
    traversal_pdf = _create_sample_pdf_bytes(page_count=1, label="Safe Path")
    safe_record = local_source.import_uploaded_pdf(
        filename="../../outside/../../evil_book.pdf",
        content=traversal_pdf,
        metadata={"stage": "primary", "subject": "语文"},
    )
    stored_path = Path(safe_record["file_path"]).resolve()
    assert stored_path.parent == (tmp_path / "data" / "textbooks").resolve()
    assert stored_path.is_file()

    # 6. 验证扫描不存在的目录时安全返回空统计而不报错
    missing_scan = local_source.scan_local_directory(tmp_path / "nonexistent_dir")
    assert missing_scan["imported_count"] == 0
    assert missing_scan["skipped_count"] == 0
    assert missing_scan["failed_count"] == 0
    assert missing_scan["total_scanned"] == 0


async def test_zxx_detail_fallback_and_zero_hardcoded_platform_urls(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    httpx_mock: HTTPXMock,
) -> None:
    """验证 detail_url_template 解析 ti_items 下载 PDF 路径，以及源码零硬编码平台域名。"""
    _clear_env_vars(monkeypatch)
    loader, db, _, registry = _build_test_context(
        tmp_path,
        zxx_platform_cfg={
            "detail_url_template": "https://mock-platform.invalid/resources/{content_id}/detail.json",
            "pdf_url_template": "",
            "preview_url_template": "https://mock-web.invalid/detail?contentId={content_id}",
        },
        secrets_map={"zxx.x_nd_auth": "STATIC_ND_TOKEN_ABC"},
    )
    source = ZxxPlatformSource(loader, db, registry)

    httpx_mock.add_response(
        url="https://mock-platform.invalid/resources/res-detail-01/detail.json",
        method="GET",
        status_code=200,
        json={
            "id": "res-detail-01",
            "title": "初中数学七年级上册",
            "ti_items": [
                {
                    "ti_format": "pdf",
                    "ti_storages": ["https://mock-cdn.invalid/files/math-7a.pdf"],
                }
            ],
        },
    )
    httpx_mock.add_response(
        url="https://mock-cdn.invalid/files/math-7a.pdf",
        method="GET",
        status_code=200,
        headers={"Content-Type": "application/pdf"},
        content=_create_sample_pdf_bytes(page_count=5, label="Math 7A"),
    )

    result = await source.download_textbook(
        "res-detail-01",
        metadata_override={"stage": "junior", "grade": "7", "term": "上册", "subject": "数学"},
    )
    assert result["page_count"] == 5
    assert result["stage"] == "junior"
    assert result["subject"] == "数学"
    assert result["title"] == "初中数学七年级上册"

    # 校验 sources 目录下源码不包含硬编码平台域名
    sources_dir = REPO_ROOT / "backend" / "app" / "sources"
    for py_file in sources_dir.glob("*.py"):
        content = py_file.read_text(encoding="utf-8")
        for forbidden in ("zxx.edu.cn", "smartedu.cn", "ykt.cbern.com.cn"):
            assert forbidden not in content, f"{py_file.name} 不应硬编码 {forbidden}"


async def test_end_to_end_local_http_server_with_mac_verification_and_env_override(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """功能测试：真实读取 configs/settings.yaml + ENV 覆写，走通本地真实 HTTP 桩服务（含代理隔离与 MAC 验签）及跨通道去重。"""
    import json as json_mod
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    _clear_env_vars(monkeypatch)
    # 模拟宿主机存在不可用 SOCKS 代理，验证回环 HTTP 请求不经代理直连
    monkeypatch.setenv("ALL_PROXY", "socks5://127.0.0.1:10809")

    expected_token = "e2e-ak-token-001"
    expected_mac_key = "e2e-sk-mac-key-002"
    pdf_bytes = _create_sample_pdf_bytes(page_count=4, label="Real Loopback PDF")

    class _ZxxStubHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:
            return

        def _send_json(self, status: int, data: object) -> None:
            raw = json_mod.dumps(data, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def _verify_mac_header(self) -> bool:
            auth = self.headers.get("X-ND-AUTH", "")
            if not auth.startswith("MAC "):
                return False
            attrs: dict[str, str] = {}
            for seg in auth[4:].split(","):
                k, v = seg.strip().split("=", 1)
                attrs[k.strip()] = v.strip().strip('"')
            if attrs.get("id") != expected_token or not attrs.get("nonce"):
                return False
            host = self.headers.get("Host", "")
            canonical = f"{attrs['nonce']}\nGET\n{self.path}\n{host}\n"
            expected_sig = base64.b64encode(
                hmac.new(
                    expected_mac_key.encode("utf-8"),
                    canonical.encode("utf-8"),
                    hashlib.sha256,
                ).digest()
            ).decode("ascii")
            return hmac.compare_digest(attrs.get("mac", ""), expected_sig)

        def do_GET(self) -> None:
            base_url = f"http://127.0.0.1:{self.server.server_address[1]}"
            if self.path == "/zxx/version.json":
                self._send_json(200, {"urls": f"{base_url}/zxx/part_1.json"})
            elif self.path == "/zxx/part_1.json":
                self._send_json(
                    200,
                    [
                        {
                            "id": "tj-bio-7a",
                            "title": "义务教育教科书·生物学 七年级上册",
                            "tag_paths": ["zxx/初中/生物学/人教版/七年级/上册"],
                        }
                    ],
                )
            elif self.path == "/assets/tj-bio-7a.pkg/pdf.pdf":
                # 故意返回 404，验证自动回退到 detail_url_template 解析真实 ti_items 下载地址
                self._send_json(404, {"error": "not found"})
            elif self.path == "/resources/tj-bio-7a/detail.json":
                if not self._verify_mac_header():
                    self._send_json(401, {"error": "bad mac"})
                    return
                self._send_json(
                    200,
                    {
                        "id": "tj-bio-7a",
                        "title": "义务教育教科书·生物学 七年级上册",
                        "ti_items": [
                            {"ti_format": "jpg", "ti_storages": [f"{base_url}/cover.jpg"]},
                            {"ti_format": "pdf", "ti_storages": [f"{base_url}/files/bio-7a.pdf?v=1"]},
                        ],
                    },
                )
            elif self.path == "/files/bio-7a.pdf?v=1":
                if not self._verify_mac_header():
                    self._send_json(401, {"error": "bad mac"})
                    return
                self.send_response(200)
                self.send_header("Content-Type", "application/pdf")
                self.send_header("Content-Length", str(len(pdf_bytes)))
                self.end_headers()
                self.wfile.write(pdf_bytes)
            else:
                self._send_json(404, {"error": "unknown"})

    server = ThreadingHTTPServer(("127.0.0.1", 0), _ZxxStubHandler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    try:
        data_dir = tmp_path / "e2e_data"
        db = DatabaseManager(data_dir / "learneasy.db")
        db.run_migrations()
        secrets = SecretsStore(data_dir / "secrets.json")
        secrets.save(
            {"zxx.access_token": expected_token, "zxx.mac_key": expected_mac_key}
        )

        # 加载仓库真实 configs/settings.yaml 并通过 LEARNEASY_* 环境变量覆写
        repo_settings_yaml = REPO_ROOT / "configs" / "settings.yaml"
        base_url = f"http://127.0.0.1:{port}"
        monkeypatch.setenv("LEARNEASY_PATHS__DATA_DIR", str(data_dir))
        monkeypatch.setenv("LEARNEASY_PATHS__LOCAL_IMPORT_DIR", str(data_dir / "local_imports"))
        monkeypatch.setenv("LEARNEASY_ZXX_PLATFORM__VERSION_URL", f"{base_url}/zxx/version.json")
        monkeypatch.setenv("LEARNEASY_ZXX_PLATFORM__CATALOG_BASE_URL", f"{base_url}/zxx")
        monkeypatch.setenv(
            "LEARNEASY_ZXX_PLATFORM__DETAIL_URL_TEMPLATE",
            f"{base_url}/resources/{{content_id}}/detail.json",
        )
        monkeypatch.setenv(
            "LEARNEASY_ZXX_PLATFORM__PDF_URL_TEMPLATE",
            f"{base_url}/assets/{{content_id}}.pkg/pdf.pdf",
        )
        monkeypatch.setenv(
            "LEARNEASY_ZXX_PLATFORM__PREVIEW_URL_TEMPLATE",
            f"{base_url}/preview/{{content_id}}",
        )

        loader = ConfigLoader(repo_settings_yaml, db, secrets)
        registry = TianjinRegistry(VERSIONS_YAML, BLUEPRINTS_YAML, db)
        zxx_source = ZxxPlatformSource(loader, db, registry)
        local_source = LocalPdfSource(loader, db)

        # 1. 同步目录并按“生物”查询（验证“生物学”别名归一化与天津人教版匹配）
        sync_res = await zxx_source.sync_catalog()
        assert sync_res == {"synced_count": 1, "part_count": 1}

        found = zxx_source.search_catalog(stage="junior", subject="生物")
        assert len(found) == 1
        assert found[0]["content_id"] == "tj-bio-7a"
        assert found[0]["subject"] == "生物"
        assert found[0]["tianjin_recommended"] is True

        # 2. 通过真实 HTTP MAC 签名拉取（含 404 回退 detail.json 并跳过 jpg 封面精准取 pdf）
        downloaded = await zxx_source.download_textbook("tj-bio-7a")
        assert downloaded["page_count"] == 4
        assert downloaded["source_type"] == "zxx"
        assert downloaded["deduplicated"] is False
        assert Path(downloaded["file_path"]).is_file()

        # 3. 跨通道去重：再通过本地通道导入相同 PDF，应复用同一记录且不产生重复磁盘文件
        local_dup = local_source.import_uploaded_pdf(
            "bio_local.pdf",
            pdf_bytes,
            {"title": "本地重复生物", "stage": "junior", "subject": "生物"},
        )
        assert local_dup["id"] == downloaded["id"]
        assert local_dup["deduplicated"] is True
        assert len(list((data_dir / "textbooks").glob("*.pdf"))) == 1
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5.0)


async def test_zxx_detail_json_with_verify_keyword_not_blocked_as_captcha(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    httpx_mock: HTTPXMock,
) -> None:
    """验证含 verify 字段的合法 application/json 详情响应正常放行并拉取 PDF，而 HTML 验证码页仍被阻断。"""
    _clear_env_vars(monkeypatch)
    loader, db, _, registry = _build_test_context(
        tmp_path,
        zxx_platform_cfg={
            "detail_url_template": "https://mock-platform.invalid/resources/{content_id}/detail.json",
            "pdf_url_template": "",
            "preview_url_template": "https://mock-web.invalid/detail?contentId={content_id}",
        },
        secrets_map={"zxx.x_nd_auth": "STATIC_ND_TOKEN_VERIFY"},
    )
    source = ZxxPlatformSource(loader, db, registry)

    # 1. 合法 application/json 详情响应包含 "verify_status": "verified" -> 不应误判为人机验证，正常拉取 PDF
    httpx_mock.add_response(
        url="https://mock-platform.invalid/resources/res-verify-ok/detail.json",
        method="GET",
        status_code=200,
        headers={"Content-Type": "application/json; charset=utf-8"},
        json={
            "id": "res-verify-ok",
            "title": "高中数学必修第一册",
            "verify_status": "verified",
            "ti_items": [
                {
                    "ti_format": "pdf",
                    "ti_storages": ["https://mock-cdn.invalid/files/math-g10.pdf"],
                }
            ],
        },
    )
    httpx_mock.add_response(
        url="https://mock-cdn.invalid/files/math-g10.pdf",
        method="GET",
        status_code=200,
        headers={"Content-Type": "application/pdf"},
        content=_create_sample_pdf_bytes(page_count=2, label="Math G10"),
    )

    saved = await source.download_textbook(
        "res-verify-ok",
        metadata_override={"stage": "senior", "grade": "高一", "term": "必修第一册", "subject": "数学"},
    )
    assert saved["title"] == "高中数学必修第一册"
    assert saved["page_count"] == 2
    assert Path(saved["file_path"]).is_file()

    # 2. 标准 HTML 验证码拦截页 -> 依然严格抛出 CAPTCHA_OR_FORBIDDEN
    httpx_mock.add_response(
        url="https://mock-platform.invalid/resources/res-verify-html/detail.json",
        method="GET",
        status_code=200,
        headers={"Content-Type": "text/html; charset=utf-8"},
        text="<!DOCTYPE html><html><body>请完成 verify 人机验证</body></html>",
    )
    with pytest.raises(SourceAccessError) as exc_html:
        await source.download_textbook("res-verify-html")
    assert exc_html.value.code == "CAPTCHA_OR_FORBIDDEN"

    # 3. 伪装成 application/json 但响应体以 HTML 标签开头的拦截页 -> 依然抛出 CAPTCHA_OR_FORBIDDEN
    httpx_mock.add_response(
        url="https://mock-platform.invalid/resources/res-verify-spoof/detail.json",
        method="GET",
        status_code=200,
        headers={"Content-Type": "application/json; charset=utf-8"},
        text="  <html><body>WAF verify challenge</body></html>",
    )
    with pytest.raises(SourceAccessError) as exc_spoof:
        await source.download_textbook("res-verify-spoof")
    assert exc_spoof.value.code == "CAPTCHA_OR_FORBIDDEN"


@pytest.mark.asyncio
async def test_primary_english_jingtong_matching_latest_edition_ranking_and_ndrv2_detail(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    httpx_mock: HTTPXMock,
) -> None:
    """验证线上人教精通版小学英语精准匹配、最新版年度置顶排序、新课标筛选与现行 ndrv2 详情精准拉取 PDF。"""
    _clear_env_vars(monkeypatch)
    loader, db, secrets_store, registry = _build_test_context(
        tmp_path,
        zxx_platform_cfg={
            "version_url": "https://mock-platform.invalid/version/data_version.json",
            "pdf_url_template": "",
            "detail_url_template": "https://mock-platform.invalid/ndrv2/details/{content_id}.json",
        },
    )
    source = ZxxPlatformSource(loader, db, registry)

    httpx_mock.add_response(
        url="https://mock-platform.invalid/version/data_version.json",
        method="GET",
        json={"urls": "https://mock-platform.invalid/part/part_100.json"},
    )
    httpx_mock.add_response(
        url="https://mock-platform.invalid/part/part_100.json",
        method="GET",
        json=[
            {
                "id": "pe-old-pep",
                "title": "义务教育教科书·英语（PEP）四年级上册",
                "tag_paths": ["小学/英语/人教版/四年级/上册"],
            },
            {
                "id": "pe-jingtong-2024",
                "title": "（根据2022年版课程标准修订）义务教育教科书·英语（精通）四年级上册",
                "tag_paths": ["电子教材", "2024年度", "人教版（主编：苗兴伟）", "上册", "四年级", "小学", "英语"],
            },
            {
                "id": "pe-jingtong-2026",
                "title": "（根据2022年版课程标准修订）义务教育教科书·英语（精通）三年级上册",
                "tag_paths": ["电子教材", "2026年度", "人教版（主编：苗兴伟）", "上册", "三年级", "小学", "英语"],
            },
            {
                "id": "pe-jingtong-legacy",
                "title": "义务教育教科书·英语（精通）五年级上册",
                "tag_paths": ["电子教材", "人教版（主编：苗兴伟）", "上册", "五年级", "小学", "英语"],
            },
        ],
    )

    sync_res = await source.sync_catalog()
    assert sync_res["synced_count"] == 4

    # 1. 仅看天津推荐小学英语：命中全部 3 本精通版且排除 PEP 版；按 2026年度 > 2024年度 > 旧版 排序
    tj_items = source.search_catalog(stage="primary", subject="英语", only_tianjin_matched=True)
    assert [item["content_id"] for item in tj_items] == [
        "pe-jingtong-2026",
        "pe-jingtong-2024",
        "pe-jingtong-legacy",
    ]
    assert tj_items[0]["edition_badge"] == "2026年度 · 新课标"
    assert tj_items[0]["is_latest_curriculum"] is True
    assert tj_items[2]["edition_badge"] == ""
    assert tj_items[2]["is_latest_curriculum"] is False

    # 2. 叠加 only_latest_curriculum=True 仅保留最新修订版
    latest_items = source.search_catalog(
        stage="primary",
        subject="英语",
        only_tianjin_matched=True,
        only_latest_curriculum=True,
    )
    assert [item["content_id"] for item in latest_items] == [
        "pe-jingtong-2026",
        "pe-jingtong-2024",
    ]

    # 3. pdf_url_template 留空 -> 直接走现行 ndrv2 公开详情精准提取带时间戳真实 PDF 并用用户凭据下载
    secrets_store.save({"zxx.access_token": "AT_LIVE_TEST", "zxx.mac_key": "MK_LIVE_TEST"})
    httpx_mock.add_response(
        url="https://mock-platform.invalid/ndrv2/details/pe-jingtong-2026.json",
        method="GET",
        status_code=200,
        json={
            "id": "pe-jingtong-2026",
            "ti_items": [
                {
                    "ti_format": "pdf",
                    "ti_file_flag": "source",
                    "ti_storages": [
                        "https://mock-cdn.invalid/assets/pe-jingtong-2026.pkg/pdf_1772437543797.pdf"
                    ],
                }
            ],
        },
    )
    httpx_mock.add_response(
        url="https://mock-cdn.invalid/assets/pe-jingtong-2026.pkg/pdf_1772437543797.pdf",
        method="GET",
        status_code=200,
        headers={"Content-Type": "application/pdf"},
        content=_create_sample_pdf_bytes(page_count=2, label="Jingtong 2026"),
    )

    saved = await source.download_textbook("pe-jingtong-2026")
    assert saved["page_count"] == 2
    assert Path(saved["file_path"]).is_file()
