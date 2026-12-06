"""国家中小学智慧教育平台目录解析、版本筛选与 PDF 下载链接提取回归测试。"""

from __future__ import annotations

import json
from pathlib import Path

from app.core.config import ConfigLoader
from app.core.database import DatabaseManager
from app.infra.zxx_client import ZxxCatalogClient, _extract_pdf_url, _extract_pdf_urls, _parse_catalog_metadata


def test_extract_pdf_urls_skips_txt_and_thumbnails() -> None:
    payload = {
        "ti_items": [
            {
                "ti_file_flag": "ebook_mapping",
                "ti_format": "txt",
                "ti_storages": ["https://r1-ndr-private.ykt.cbern.com.cn/pkg/ebook_mapping_123.txt"],
            },
            {
                "ti_file_flag": "hot_zone",
                "ti_format": "txt",
                "ti_storages": ["https://r1-ndr-private.ykt.cbern.com.cn/pkg/hot_zone_123.txt"],
            },
            {
                "ti_file_flag": "image",
                "ti_format": "folder",
                "ti_storages": ["https://r1-ndr-private.ykt.cbern.com.cn/t/image"],
            },
            {
                "ti_file_flag": "source",
                "ti_format": "pdf",
                "ti_storages": [
                    "https://r1-ndr-private.ykt.cbern.com.cn/pkg/math_g1.pdf",
                    "https://r2-ndr-private.ykt.cbern.com.cn/pkg/math_g1.pdf",
                ],
            },
            {
                "ti_file_flag": "thumbnail_1",
                "ti_format": "jpg",
                "ti_storages": ["https://r1-ndr-private.ykt.cbern.com.cn/t/image/1.jpg"],
            },
        ]
    }
    urls = _extract_pdf_urls(payload)
    assert urls == [
        "https://r1-ndr-private.ykt.cbern.com.cn/pkg/math_g1.pdf",
        "https://r2-ndr-private.ykt.cbern.com.cn/pkg/math_g1.pdf",
    ]
    assert _extract_pdf_url(payload) == "https://r1-ndr-private.ykt.cbern.com.cn/pkg/math_g1.pdf"


def test_parse_catalog_metadata_prevents_grade1_misclassification() -> None:
    # 1. 高一年级不得被误标为一年级
    m_high = _parse_catalog_metadata("普通中学教科书·法语 必修III上册", ["电子教材", "高中", "高一年级", "法语", "外研社版"])
    assert m_high["stage"] == "senior"
    assert m_high["grade"] == "高一"
    assert m_high["publisher"] == "外研社版"

    # 2. 英语（一年级起点）六年级下册必须识别为六年级与北京版
    m_g6 = _parse_catalog_metadata(
        "义务教育教科书·英语（一年级起点）六年级下册",
        ["电子教材", "教材", "北京版", "下册", "六年级", "小学", "英语"],
    )
    assert m_g6["stage"] == "primary"
    assert m_g6["grade"] == "六年级"
    assert m_g6["publisher"] == "北京版"
    assert m_g6["subject"] == "英语"

    # 3. 特殊教育独立归类到 special
    m_sp = _parse_catalog_metadata(
        "盲校义务教育实验教科书 数学 一年级 上册",
        ["上册", "盲校", "一年级", "小学", "特殊教育", "数学"],
    )
    assert m_sp["stage"] == "special"
    assert m_sp["grade"] == "一年级"

    # 4. 苏教版与带主编后缀版本规范化
    m_su = _parse_catalog_metadata(
        "（根据2022年版课程标准修订）义务教育教科书•数学一年级上册",
        ["电子教材", "教材", "苏教版", "上册", "一年级", "小学", "数学"],
    )
    assert m_su == {"stage": "primary", "grade": "一年级", "term": "上册", "subject": "数学", "publisher": "苏教版"}

    m_ren = _parse_catalog_metadata(
        "义务教育教科书·英语三年级上册",
        ["人教版（主编：吴欣）", "上册", "三年级", "小学", "英语"],
    )
    assert m_ren["publisher"] == "人教版"


def test_catalog_filters_and_multiword_search(tmp_path: Path) -> None:
    cfg_file = tmp_path / "settings.yaml"
    cfg_file.write_text(
        f"""
paths:
  data_dir: "{tmp_path / 'data'}"
  db_path: "{tmp_path / 'data' / 'zxx_test.db'}"
  secrets_path: "{tmp_path / 'data' / 'secrets.json'}"
  uploads_dir: "{tmp_path / 'data' / 'uploads'}"
  exports_dir: "{tmp_path / 'data' / 'exports'}"
""",
        encoding="utf-8",
    )
    loader = ConfigLoader(config_path=cfg_file)
    db = DatabaseManager(tmp_path / "data" / "zxx_test.db")
    db.run_migrations()

    # 插入未规范化的旧缓存数据，验证自动回填清洗 + 分面筛选 + 多词搜索 + 常规主科排序置顶
    sample_rows = [
        ("id_sp", "盲校义务教育实验教科书 数学 一年级 上册", "primary", "一年级", "上册", "数学", "", json.dumps(["盲校", "特殊教育", "一年级", "小学", "数学", "上册"], ensure_ascii=False)),
        ("id_rj", "（根据2022年版课程标准修订）义务教育教科书 · 数学一年级上册", "primary", "一年级", "上册", "数学", "", json.dumps(["人教版", "一年级", "小学", "数学", "上册"], ensure_ascii=False)),
        ("id_sj", "（根据2022年版课程标准修订）义务教育教科书 · 数学一年级下册", "primary", "一年级", "下册", "数学", "", json.dumps(["苏教版", "一年级", "小学", "数学", "下册"], ensure_ascii=False)),
        ("id_bj", "（根据2022年版课程标准修订）义务教育教科书 · 数学一年级上册", "primary", "一年级", "上册", "数学", "", json.dumps(["北京版", "一年级", "小学", "数学", "上册"], ensure_ascii=False)),
    ]
    with db.connect() as conn:
        conn.executemany(
            """
            INSERT INTO platform_catalog_cache (
                content_id, title, stage, grade, term, subject, publisher, tag_paths_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            sample_rows,
        )

    client = ZxxCatalogClient(loader, db)
    filters = client.get_catalog_filters(stage="primary", grade="一年级")
    pub_values = [p["value"] for p in filters["publishers"]]
    assert pub_values == ["人教版", "苏教版", "北京版"]

    res_all = client.search_catalog_with_total(stage="primary", grade="一年级")
    assert res_all["total"] == 3
    assert [it["publisher"] for it in res_all["items"]] == ["人教版", "苏教版", "北京版"]

    res_kw = client.search_catalog_with_total(keyword="苏教 一年级 数学")
    assert res_kw["total"] == 1
    assert res_kw["items"][0]["content_id"] == "id_sj"


def test_download_pdf_recovers_from_ssl_error_across_storage_nodes(tmp_path: Path, monkeypatch) -> None:
    import asyncio
    import ssl
    import httpx
    from app.core.config import ConfigLoader
    from app.core.database import DatabaseManager
    from app.infra.zxx_client import ZxxCatalogClient

    cfg_path = tmp_path / "settings.yaml"
    cfg_path.write_text(
        f"""
paths:
  data_dir: "{tmp_path / 'data'}"
  db_path: "{tmp_path / 'data' / 'ssl_test.db'}"
  secrets_path: "{tmp_path / 'data' / 'secrets.json'}"
zxx_platform:
  detail_url_template: "https://s-file-1.ykt.cbern.com.cn/detail/{{content_id}}.json"
""",
        encoding="utf-8",
    )
    loader = ConfigLoader(config_path=cfg_path)
    loader.secrets_store.save({"zxx_platform.cookie": "sid=test_cookie_val"})
    db = DatabaseManager(tmp_path / "data" / "ssl_test.db")
    db.run_migrations()
    client = ZxxCatalogClient(loader, db)

    detail_payload = {
        "title": "英语 九年级上册",
        "ti_items": [
            {
                "ti_file_flag": "source",
                "ti_format": "pdf",
                "ti_storages": [
                    "https://r1-ndr-private.ykt.cbern.com.cn/a.pdf",
                    "https://r2-ndr-private.ykt.cbern.com.cn/a.pdf",
                ],
            }
        ],
    }
    visited: list[str] = []

    class FakeStreamResp:
        def __init__(self, url: str) -> None:
            self.url = url
            self.status_code = 200

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

        async def aiter_bytes(self, chunk_size: int = 131072):
            if "r1-" in self.url:
                raise ssl.SSLError("[SSL: DECRYPTION_FAILED_OR_BAD_RECORD_MAC] bad record mac")
            yield b"%PDF-1.7\nhello fltrp grade 9"

    class FakeAsyncClient:
        def __init__(self, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

        async def get(self, url: str, headers=None):
            visited.append(url)
            return httpx.Response(200, json=detail_payload)

        def stream(self, method: str, url: str, headers=None):
            visited.append(url)
            return FakeStreamResp(url)

    monkeypatch.setattr(httpx, "AsyncClient", FakeAsyncClient)

    data, meta = asyncio.run(client.download_pdf_bytes("cid-fltrp-9"))
    assert data.startswith(b"%PDF-1.7")
    assert meta["title"] == "英语 九年级上册"
    assert any("r1-" in u for u in visited)
    assert any("r2-" in u for u in visited)
