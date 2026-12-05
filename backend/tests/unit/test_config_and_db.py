"""Task 1 单元测试：四级配置优先级、0600 凭据存储脱敏与 SQLite 15 表迁移器。"""

from __future__ import annotations

import io
import json
import logging
import os
import sqlite3
import stat
import threading
from pathlib import Path

import pytest
import yaml

from app.config.loader import ConfigLoader
from app.config.secrets_store import SecretMaskingFilter, SecretsStore
from app.db.connection import DatabaseManager
from app.db.migrations import MIGRATIONS


EXPECTED_TABLE_COLUMNS: dict[str, set[str]] = {
    "platform_catalog_cache": {
        "content_id", "title", "stage", "grade", "term", "subject",
        "publisher_version", "tag_paths_json", "preview_url", "download_meta_json", "synced_at",
    },
    "textbooks": {
        "id", "title", "stage", "grade", "term", "subject", "publisher_version",
        "edition_year", "source_type", "zxx_content_id", "file_path", "sha256",
        "page_count", "toc_status", "created_at",
    },
    "textbook_units": {
        "id", "textbook_id", "parent_id", "level", "title", "sort_order",
        "start_page", "end_page", "parse_status",
    },
    "parsed_pages": {
        "id", "textbook_id", "page_no", "parser_type", "markdown_content",
        "has_figures", "quality_flag", "updated_at",
    },
    "knowledge_guides": {
        "id", "textbook_id", "unit_id", "granularity", "sections_json",
        "is_user_edited", "version", "previous_snapshot_json", "updated_at",
    },
    "exams": {
        "id", "title", "stage", "grade", "subject", "exam_type", "primary_textbook_id",
        "blueprint_json", "spec_table_json", "total_score", "duration_minutes",
        "audit_enabled", "status", "created_at",
    },
    "exam_source_units": {"id", "exam_id", "textbook_id", "unit_id", "sort_order"},
    "exam_question_groups": {
        "id", "exam_id", "section_index", "section_title", "group_type",
        "title", "material_md", "listening_script_md", "sort_order",
    },
    "exam_questions": {
        "id", "exam_id", "group_id", "section_index", "section_title", "question_no",
        "question_type", "score", "difficulty", "knowledge_tags_json", "stem_md",
        "options_json", "answer_md", "analysis_md", "scoring_rubric_md",
        "figure_status", "figure_hint", "audit_status", "audit_notes",
        "source_bank_id", "sort_order",
    },
    "figure_assets": {
        "id", "owner_type", "owner_id", "source_type", "file_path", "svg_content",
        "caption", "width_percent", "crop_meta_json", "created_at",
    },
    "question_bank": {
        "id", "stage", "grade", "subject", "publisher_version", "unit_tag",
        "source_origin", "exam_year", "district", "question_type", "difficulty",
        "content_json", "content_hash", "used_count", "created_at",
    },
    "background_tasks": {
        "id", "parent_task_id", "task_type", "target_id", "status", "stage_name",
        "total_steps", "completed_steps", "current_message", "checkpoint_json",
        "token_usage_json", "error_message", "created_at", "updated_at",
    },
    "app_settings": {"key", "value_json", "updated_at"},
    "tianjin_version_overrides": {
        "id", "stage", "grade", "term", "subject", "district", "publisher_version",
        "edition_year", "override_json", "updated_at",
    },
    "custom_exam_blueprints": {
        "id", "base_blueprint_key", "name", "stage", "subject", "exam_type",
        "blueprint_json", "is_active", "updated_at",
    },
    "topic_review_guides": {
        "id", "title", "stage", "grade", "subject", "unit_ids_json",
        "sections_json", "is_user_edited", "version", "previous_snapshot_json",
        "created_at", "updated_at",
    },
}

EXPECTED_TABLES = set(EXPECTED_TABLE_COLUMNS.keys())


def test_four_tier_config_priority_and_env_lock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """验证环境变量 > Web 持久化层 > settings.yaml > 基础安全回退值，并标记锁定字段。"""
    # 清理可能干扰测试的环境变量
    for key in list(os.environ.keys()):
        if key.startswith("LEARNEASY_"):
            monkeypatch.delenv(key, raising=False)

    db = DatabaseManager(tmp_path / "learneasy.db")
    db.run_migrations()
    secrets = SecretsStore(tmp_path / "secrets.json")
    missing_yaml = tmp_path / "nonexistent.yaml"

    # Tier 4: 仅依赖基础安全回退值
    loader_fallback = ConfigLoader(missing_yaml, db, secrets)
    fallback_settings = loader_fallback.load()
    assert fallback_settings.server.host == "127.0.0.1"
    assert fallback_settings.server.port == 8000
    assert fallback_settings.tools.pandoc_bin == "auto"
    assert fallback_settings.locked_fields == set()

    # Tier 3: settings.yaml 覆盖基础回退值
    yaml_path = tmp_path / "settings.yaml"
    yaml_data = {
        "server": {"host": "0.0.0.0", "port": 8100},
        "parser": {"toc_scan_pages": 15, "render_dpi": 200},
        "llm": {
            "default": {
                "base_url": "https://example.invalid/v1",
                "model": "test-model-yaml",
                "timeout_seconds": 45.0,
                "max_retries": 4,
                "temperature": 0.3,
                "max_concurrency": 3,
            }
        },
        "export": {
            "blank_lines_short_answer": 8,
            "blank_lines_essay": 16,
            "chrome_timeout_seconds": 60,
        },
    }
    yaml_path.write_text(yaml.safe_dump(yaml_data, allow_unicode=True), encoding="utf-8")

    loader = ConfigLoader(yaml_path, db, secrets)
    yaml_settings = loader.load()
    assert yaml_settings.server.host == "0.0.0.0"
    assert yaml_settings.server.port == 8100
    assert yaml_settings.parser.toc_scan_pages == 15
    assert yaml_settings.llm.default.model == "test-model-yaml"

    # Tier 2: Web 持久化层覆盖 settings.yaml（未修改的同级字段仍保留 yaml 值）
    web_settings = loader.update_web_settings(
        {
            "server": {"port": 8200},
            "parser": {"render_dpi": 240},
        }
    )
    assert web_settings.server.port == 8200
    assert web_settings.server.host == "0.0.0.0"
    assert web_settings.parser.render_dpi == 240
    assert web_settings.parser.toc_scan_pages == 15

    # Tier 1: 环境变量 LEARNEASY_SERVER__PORT 覆盖 Web 持久化层并加入 locked_fields
    monkeypatch.setenv("LEARNEASY_SERVER__PORT", "9300")
    monkeypatch.setenv("LEARNEASY_LIVE_TEST", "0")  # 非配置开关类环境变量不应干扰加载

    env_settings = loader.load()
    assert env_settings.server.port == 9300
    assert "server.port" in env_settings.locked_fields
    assert "server.host" not in env_settings.locked_fields

    # 被环境变量锁定的字段不允许被 Web 修改覆盖
    after_attempt = loader.update_web_settings({"server": {"port": 8888, "host": "127.0.0.1"}})
    assert after_attempt.server.port == 9300
    assert after_attempt.server.host == "127.0.0.1"
    assert "server.port" in after_attempt.locked_fields

    masked_view = loader.to_masked_dict(env_settings)
    assert "server.port" in masked_view["locked_fields"]
    assert masked_view["locked_by_env"]["server.port"] is True

    # 验证仓库默认 configs/settings.yaml 可被完整加载
    repo_root = Path(__file__).resolve().parents[3]
    repo_yaml = repo_root / "configs" / "settings.yaml"
    assert repo_yaml.exists()
    monkeypatch.delenv("LEARNEASY_SERVER__PORT", raising=False)
    repo_loader = ConfigLoader(repo_yaml, db, secrets)
    repo_settings = repo_loader.load()
    assert repo_settings.zxx_platform.version_url != ""
    assert repo_settings.zxx_platform.catalog_base_url != ""
    assert repo_settings.export.chrome_timeout_seconds == 45


def test_secrets_store_enforces_0600_and_masks_values(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """验证 0600 权限凭据存储、SQLite 零明文留存、配置脱敏输出与日志脱敏过滤器。"""
    db = DatabaseManager(tmp_path / "learneasy.db")
    db.run_migrations()
    secrets_path = tmp_path / "nested" / "secrets.json"
    secrets = SecretsStore(secrets_path)
    yaml_path = tmp_path / "settings.yaml"
    yaml_path.write_text("server:\n  port: 8000\n", encoding="utf-8")

    loader = ConfigLoader(yaml_path, db, secrets)

    secret_api_key = "sk-learneasy-secret-token-998877"
    secret_cookie = "ZXX_SESSION_COOKIE_ABCDEF_123456"

    secrets.save(
        {
            "llm.default.api_key": secret_api_key,
            "zxx.cookie": secret_cookie,
        }
    )

    # 验证文件存在且权限严格为 0600
    assert secrets_path.exists()
    mode = stat.S_IMODE(os.stat(secrets_path).st_mode)
    assert mode == 0o600

    # 验证通过 update_web_settings 传入敏感字段也会分流到 secrets.json 而不入 SQLite
    extra_secret = "xnd-auth-secret-55667788"
    loader.update_web_settings(
        {
            "server": {"port": 8088},
            "zxx_platform": {"x_nd_auth": extra_secret},
        }
    )

    with db.connect() as conn:
        rows = conn.execute("SELECT key, value_json FROM app_settings").fetchall()
    db_dump = json.dumps({row["key"]: row["value_json"] for row in rows}, ensure_ascii=False)
    assert secret_api_key not in db_dump
    assert secret_cookie not in db_dump
    assert extra_secret not in db_dump
    assert "server.port" in db_dump

    # 验证加载后内存视图有明文，但脱敏视图绝对不出现任何明文
    settings = loader.load()
    assert settings.llm.default.api_key == secret_api_key
    assert settings.zxx_platform.cookie == secret_cookie
    assert settings.zxx_platform.x_nd_auth == extra_secret

    masked = loader.to_masked_dict(settings)
    masked_json = json.dumps(masked, ensure_ascii=False)
    assert secret_api_key not in masked_json
    assert secret_cookie not in masked_json
    assert extra_secret not in masked_json
    assert masked["llm"]["default"]["api_key"] == SecretsStore.mask_secret(secret_api_key)
    assert masked["zxx_platform"]["cookie"] == SecretsStore.mask_secret(secret_cookie)
    assert masked["zxx_platform"]["x_nd_auth"] == SecretsStore.mask_secret(extra_secret)

    # 验证 SecretMaskingFilter 对格式化日志与参数化日志均有效脱敏
    log_stream = io.StringIO()
    handler = logging.StreamHandler(log_stream)
    handler.addFilter(SecretMaskingFilter(secrets))
    logger = logging.getLogger("test_secret_masking_logger")
    logger.setLevel(logging.INFO)
    logger.propagate = False
    logger.handlers.clear()
    logger.addHandler(handler)

    logger.info("请求鉴权失败: api_key=%s cookie=%s", secret_api_key, secret_cookie)
    logger.info(f"备用头信息: {extra_secret}")

    # 验证 logger.exception / exc_info 与 stack_info 堆栈内的凭据同样被脱敏
    try:
        raise RuntimeError(f"上游接口鉴权异常: key={secret_api_key}, token={extra_secret}")
    except RuntimeError:
        logger.exception("调用异常堆栈追踪", stack_info=True)

    # 验证高速等长替换凭据（甚至在 stat 签名固定不变的极端场景下）SecretMaskingFilter 仍实时脱敏
    equal_len_secret = "sk-learneasy-secret-token-112233"
    assert len(equal_len_secret) == len(secret_api_key)
    monkeypatch.setattr(SecretsStore, "_stat_signature", staticmethod(lambda _p: (999, 1000, 128)))
    secrets.save({"llm.default.api_key": equal_len_secret})
    logger.info("等长替换后的新密钥日志: %s", equal_len_secret)

    # 验证带凭据的 stack_info 也能被就地脱敏
    stack_record = logger.makeRecord(
        logger.name,
        logging.ERROR,
        __file__,
        100,
        "发生调用栈告警",
        (),
        None,
        sinfo=f'Stack trace:\n  call_upstream(token="{equal_len_secret}")',
    )
    logger.handle(stack_record)

    log_output = log_stream.getvalue()
    assert secret_api_key not in log_output
    assert secret_cookie not in log_output
    assert extra_secret not in log_output
    assert equal_len_secret not in log_output
    assert SecretsStore.mask_secret(secret_api_key) in log_output
    assert SecretsStore.mask_secret(secret_cookie) in log_output
    assert SecretsStore.mask_secret(equal_len_secret) in log_output
    assert "RuntimeError" in log_output
    assert "call_upstream" in log_output

    monkeypatch.undo()

    # 验证 delete_key 删除凭据且保持 0600 权限
    secrets.delete_key("zxx.cookie")
    assert "zxx.cookie" not in secrets.load()
    assert stat.S_IMODE(os.stat(secrets_path).st_mode) == 0o600


def test_migrations_create_all_15_tables_with_wal_and_fk(tmp_path: Path) -> None:
    """验证 SQLite 16 张表（含 V002 专题表）迁移幂等性、WAL 模式、外键约束及关键唯一索引。"""
    db = DatabaseManager(tmp_path / "schema_test.db")

    first_applied = db.run_migrations()
    assert first_applied >= 1

    # 重复执行应保持幂等
    second_applied = db.run_migrations()
    assert second_applied == 0

    with db.connect() as conn:
        journal_mode = conn.execute("PRAGMA journal_mode;").fetchone()[0]
        foreign_keys = conn.execute("PRAGMA foreign_keys;").fetchone()[0]
        busy_timeout = conn.execute("PRAGMA busy_timeout;").fetchone()[0]
        assert str(journal_mode).lower() == "wal"
        assert int(foreign_keys) == 1
        assert int(busy_timeout) == 30000

        table_rows = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
        ).fetchall()
        actual_tables = {row[0] for row in table_rows}
        # 精确包含全部 16 张核心业务表（一期 15 张 + V002 新增 topic_review_guides；排除 _schema_migrations）
        business_tables = actual_tables - {"_schema_migrations"}
        assert business_tables == EXPECTED_TABLES

        # 逐表核对全部关键字段是否存在
        for table_name, expected_cols in EXPECTED_TABLE_COLUMNS.items():
            cols_info = conn.execute(f"PRAGMA table_info({table_name});").fetchall()
            actual_cols = {row["name"] for row in cols_info}
            assert expected_cols.issubset(actual_cols), f"{table_name} 缺少字段: {expected_cols - actual_cols}"

        # 验证外键约束与唯一索引真正生效
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                """
                INSERT INTO textbook_units (id, textbook_id, level, title, sort_order, start_page, end_page)
                VALUES ('u1', 'nonexistent_tb', 'unit', '第一单元', 1, 1, 5)
                """
            )

        conn.execute(
            """
            INSERT INTO textbooks (id, title, stage, subject, source_type, file_path, sha256, page_count)
            VALUES ('tb1', '小学数学', 'primary', '数学', 'local', '/tmp/a.pdf', 'hash_abc', 10)
            """
        )
        conn.execute(
            """
            INSERT INTO parsed_pages (id, textbook_id, page_no, parser_type, markdown_content)
            VALUES ('pp1', 'tb1', 1, 'text', '# 第一页')
            """
        )
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                """
                INSERT INTO parsed_pages (id, textbook_id, page_no, parser_type, markdown_content)
                VALUES ('pp2', 'tb1', 1, 'vlm', '# 重复页')
                """
            )


def test_resolve_tool_binary_and_invalid_updates(tmp_path: Path) -> None:
    """验证工具二进制自动/显式路径探测，以及非法配置修改拒绝。"""
    custom_bin = tmp_path / "mock_tool"
    custom_bin.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    os.chmod(custom_bin, 0o755)

    assert ConfigLoader.resolve_tool_binary(str(custom_bin), []) == str(custom_bin)
    assert ConfigLoader.resolve_tool_binary("auto", ["nonexistent_bin_999", "python3"]) is not None
    assert ConfigLoader.resolve_tool_binary("auto", ["nonexistent_bin_999"]) is None

    db = DatabaseManager(tmp_path / "learneasy.db")
    db.run_migrations()
    secrets = SecretsStore(tmp_path / "secrets.json")
    loader = ConfigLoader(tmp_path / "missing.yaml", db, secrets)

    with pytest.raises(ValueError, match="未知的配置字段路径"):
        loader.update_web_settings({"unknown_section": {"foo": 1}})

    with pytest.raises(ValueError, match="校验失败"):
        loader.update_web_settings({"server": {"port": 99999}})

    # 验证仓库 configs/settings.yaml 不含任何非空默认密钥
    repo_root = Path(__file__).resolve().parents[3]
    repo_loader = ConfigLoader(repo_root / "configs" / "settings.yaml", db, secrets)
    repo_settings = repo_loader.load()
    assert repo_settings.llm.default.api_key == ""
    assert repo_settings.zxx_platform.cookie == ""
    assert repo_settings.zxx_platform.x_nd_auth == ""
    assert repo_settings.zxx_platform.access_token == ""
    assert repo_settings.zxx_platform.mac_key == ""


def test_update_web_settings_atomicity_and_concurrent_migrations(tmp_path: Path) -> None:
    """验证混合更新校验失败时不破坏现有 0600 凭据原子性，及并发迁移幂等无冲突。"""
    db = DatabaseManager(tmp_path / "concurrent.db")
    secrets = SecretsStore(tmp_path / "secrets.json")
    secrets.save({"zxx.cookie": "OLD_COOKIE_KEEP_SAFE_12345"})
    loader = ConfigLoader(tmp_path / "missing.yaml", db, secrets)

    # 混合更新中同时传入敏感键覆盖（或别名键）与非法端口，应整体拒绝且不误删原凭据
    with pytest.raises(ValueError, match="校验失败"):
        loader.update_web_settings(
            {
                "zxx_platform": {"cookie": "NEW_COOKIE_SHOULD_NOT_WRITE_99"},
                "server": {"port": 70000},
            }
        )
    assert secrets.load().get("zxx.cookie") == "OLD_COOKIE_KEEP_SAFE_12345"
    assert "zxx_platform.cookie" not in secrets.load()

    # 多线程并发调用 run_migrations()，应全部成功无冲突，且有且仅有一个线程应用迁移 1 次
    concurrent_db_path = tmp_path / "race_migrations.db"
    results: list[int] = []
    errors: list[BaseException] = []
    barrier = threading.Barrier(6)

    def _worker() -> None:
        local_db = DatabaseManager(concurrent_db_path)
        try:
            barrier.wait()
            results.append(local_db.run_migrations())
        except BaseException as exc:
            errors.append(exc)

    threads = [threading.Thread(target=_worker) for _ in range(6)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    expected_total_migrations = len(MIGRATIONS)
    assert errors == []
    assert sum(results) == expected_total_migrations
    assert sorted(results) == [0, 0, 0, 0, 0, expected_total_migrations]
