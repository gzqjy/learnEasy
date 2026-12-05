"""SQLite 版本化迁移器：建立 LearnEasy 一期 15 张核心业务表及二期 V002 专题讲义表与索引。"""

from __future__ import annotations

import threading
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from app.db.connection import DatabaseManager

_MIGRATION_LOCKS_GUARD = threading.Lock()
_MIGRATION_LOCKS: dict[Path, threading.RLock] = {}


def _get_migration_lock(db_path: Path) -> threading.RLock:
    """按规范化数据库文件路径获取进程内迁移串行互斥锁。"""
    resolved = db_path.resolve()
    with _MIGRATION_LOCKS_GUARD:
        lock = _MIGRATION_LOCKS.get(resolved)
        if lock is None:
            lock = threading.RLock()
            _MIGRATION_LOCKS[resolved] = lock
        return lock

_CREATE_MIGRATIONS_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS _schema_migrations (
    version INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    applied_at TEXT NOT NULL DEFAULT (datetime('now'))
);
"""

# 迁移 001：初始化全部 15 张核心业务表及索引
_INITIAL_SCHEMA_STATEMENTS: list[str] = [
    # 1. 智慧教育平台公开目录缓存表
    """
    CREATE TABLE IF NOT EXISTS platform_catalog_cache (
        content_id TEXT PRIMARY KEY,
        title TEXT NOT NULL,
        stage TEXT NOT NULL DEFAULT '',
        grade TEXT NOT NULL DEFAULT '',
        term TEXT NOT NULL DEFAULT '',
        subject TEXT NOT NULL DEFAULT '',
        publisher_version TEXT NOT NULL DEFAULT '',
        tag_paths_json TEXT NOT NULL DEFAULT '[]',
        preview_url TEXT NOT NULL DEFAULT '',
        download_meta_json TEXT NOT NULL DEFAULT '{}',
        synced_at TEXT NOT NULL DEFAULT (datetime('now'))
    );
    """,
    # 2. 本地入库教材主表
    """
    CREATE TABLE IF NOT EXISTS textbooks (
        id TEXT PRIMARY KEY,
        title TEXT NOT NULL,
        stage TEXT NOT NULL,
        grade TEXT NOT NULL DEFAULT '',
        term TEXT NOT NULL DEFAULT '',
        subject TEXT NOT NULL,
        publisher_version TEXT NOT NULL DEFAULT '',
        edition_year TEXT NOT NULL DEFAULT '',
        source_type TEXT NOT NULL CHECK (source_type IN ('zxx', 'local')),
        zxx_content_id TEXT,
        file_path TEXT NOT NULL,
        sha256 TEXT NOT NULL UNIQUE,
        page_count INTEGER NOT NULL DEFAULT 0,
        toc_status TEXT NOT NULL DEFAULT 'pending',
        created_at TEXT NOT NULL DEFAULT (datetime('now'))
    );
    """,
    # 3. 教材目录树表（单元 / 课节）
    """
    CREATE TABLE IF NOT EXISTS textbook_units (
        id TEXT PRIMARY KEY,
        textbook_id TEXT NOT NULL,
        parent_id TEXT,
        level TEXT NOT NULL CHECK (level IN ('unit', 'lesson')),
        title TEXT NOT NULL,
        sort_order INTEGER NOT NULL DEFAULT 0,
        start_page INTEGER NOT NULL,
        end_page INTEGER NOT NULL,
        parse_status TEXT NOT NULL DEFAULT 'pending',
        FOREIGN KEY (textbook_id) REFERENCES textbooks(id) ON DELETE CASCADE,
        FOREIGN KEY (parent_id) REFERENCES textbook_units(id) ON DELETE CASCADE
    );
    """,
    # 4. 逐页解析缓存表（同一教材同一页码唯一）
    """
    CREATE TABLE IF NOT EXISTS parsed_pages (
        id TEXT PRIMARY KEY,
        textbook_id TEXT NOT NULL,
        page_no INTEGER NOT NULL,
        parser_type TEXT NOT NULL CHECK (parser_type IN ('text', 'vlm', 'ocr')),
        markdown_content TEXT NOT NULL DEFAULT '',
        has_figures INTEGER NOT NULL DEFAULT 0,
        quality_flag TEXT NOT NULL DEFAULT 'ok',
        updated_at TEXT NOT NULL DEFAULT (datetime('now')),
        UNIQUE (textbook_id, page_no),
        FOREIGN KEY (textbook_id) REFERENCES textbooks(id) ON DELETE CASCADE
    );
    """,
    # 5. 知识点与重难点六大板块讲义表
    """
    CREATE TABLE IF NOT EXISTS knowledge_guides (
        id TEXT PRIMARY KEY,
        textbook_id TEXT NOT NULL,
        unit_id TEXT NOT NULL,
        granularity TEXT NOT NULL DEFAULT 'unit' CHECK (granularity IN ('unit', 'lesson')),
        sections_json TEXT NOT NULL DEFAULT '{}',
        is_user_edited INTEGER NOT NULL DEFAULT 0,
        version INTEGER NOT NULL DEFAULT 1,
        previous_snapshot_json TEXT,
        updated_at TEXT NOT NULL DEFAULT (datetime('now')),
        FOREIGN KEY (textbook_id) REFERENCES textbooks(id) ON DELETE CASCADE,
        FOREIGN KEY (unit_id) REFERENCES textbook_units(id) ON DELETE CASCADE
    );
    """,
    # 6. 试卷主表
    """
    CREATE TABLE IF NOT EXISTS exams (
        id TEXT PRIMARY KEY,
        title TEXT NOT NULL,
        stage TEXT NOT NULL,
        grade TEXT NOT NULL DEFAULT '',
        subject TEXT NOT NULL,
        exam_type TEXT NOT NULL CHECK (exam_type IN ('unit', 'monthly', 'midterm', 'final')),
        primary_textbook_id TEXT,
        blueprint_json TEXT NOT NULL DEFAULT '{}',
        spec_table_json TEXT NOT NULL DEFAULT '[]',
        total_score REAL NOT NULL DEFAULT 0,
        duration_minutes INTEGER NOT NULL DEFAULT 60,
        audit_enabled INTEGER NOT NULL DEFAULT 1,
        status TEXT NOT NULL DEFAULT 'draft',
        created_at TEXT NOT NULL DEFAULT (datetime('now')),
        FOREIGN KEY (primary_textbook_id) REFERENCES textbooks(id) ON DELETE SET NULL
    );
    """,
    # 7. 试卷跨册单元关联表（同一试卷同一单元唯一）
    """
    CREATE TABLE IF NOT EXISTS exam_source_units (
        id TEXT PRIMARY KEY,
        exam_id TEXT NOT NULL,
        textbook_id TEXT NOT NULL,
        unit_id TEXT NOT NULL,
        sort_order INTEGER NOT NULL DEFAULT 0,
        UNIQUE (exam_id, unit_id),
        FOREIGN KEY (exam_id) REFERENCES exams(id) ON DELETE CASCADE,
        FOREIGN KEY (textbook_id) REFERENCES textbooks(id) ON DELETE CASCADE,
        FOREIGN KEY (unit_id) REFERENCES textbook_units(id) ON DELETE CASCADE
    );
    """,
    # 8. 共享材料题组表（阅读理解 / 完形 / 英语听力脚本 / 综合材料）
    """
    CREATE TABLE IF NOT EXISTS exam_question_groups (
        id TEXT PRIMARY KEY,
        exam_id TEXT NOT NULL,
        section_index INTEGER NOT NULL,
        section_title TEXT NOT NULL DEFAULT '',
        group_type TEXT NOT NULL DEFAULT 'material' CHECK (group_type IN ('reading', 'cloze', 'listening', 'material')),
        title TEXT NOT NULL DEFAULT '',
        material_md TEXT NOT NULL DEFAULT '',
        listening_script_md TEXT NOT NULL DEFAULT '',
        sort_order INTEGER NOT NULL DEFAULT 0,
        FOREIGN KEY (exam_id) REFERENCES exams(id) ON DELETE CASCADE
    );
    """,
    # 11. 本地题库表（先建表，供 exam_questions.source_bank_id 外键引用，二期启用）
    """
    CREATE TABLE IF NOT EXISTS question_bank (
        id TEXT PRIMARY KEY,
        stage TEXT NOT NULL,
        grade TEXT NOT NULL DEFAULT '',
        subject TEXT NOT NULL,
        publisher_version TEXT NOT NULL DEFAULT '',
        unit_tag TEXT NOT NULL DEFAULT '',
        source_origin TEXT NOT NULL DEFAULT 'ai_verified' CHECK (source_origin IN ('ai_verified', 'tj_real_exam', 'manual')),
        exam_year TEXT NOT NULL DEFAULT '',
        district TEXT NOT NULL DEFAULT '',
        question_type TEXT NOT NULL,
        difficulty TEXT NOT NULL DEFAULT 'medium',
        content_json TEXT NOT NULL DEFAULT '{}',
        content_hash TEXT NOT NULL DEFAULT '',
        used_count INTEGER NOT NULL DEFAULT 0,
        created_at TEXT NOT NULL DEFAULT (datetime('now'))
    );
    """,
    # 9. 试卷题目 / 子题表
    """
    CREATE TABLE IF NOT EXISTS exam_questions (
        id TEXT PRIMARY KEY,
        exam_id TEXT NOT NULL,
        group_id TEXT,
        section_index INTEGER NOT NULL,
        section_title TEXT NOT NULL DEFAULT '',
        question_no INTEGER NOT NULL DEFAULT 1,
        question_type TEXT NOT NULL,
        score REAL NOT NULL DEFAULT 0,
        difficulty TEXT NOT NULL DEFAULT 'medium',
        knowledge_tags_json TEXT NOT NULL DEFAULT '[]',
        stem_md TEXT NOT NULL DEFAULT '',
        options_json TEXT NOT NULL DEFAULT '[]',
        answer_md TEXT NOT NULL DEFAULT '',
        analysis_md TEXT NOT NULL DEFAULT '',
        scoring_rubric_md TEXT NOT NULL DEFAULT '',
        figure_status TEXT NOT NULL DEFAULT 'none',
        figure_hint TEXT NOT NULL DEFAULT '',
        audit_status TEXT NOT NULL DEFAULT 'pending',
        audit_notes TEXT NOT NULL DEFAULT '',
        source_bank_id TEXT,
        sort_order INTEGER NOT NULL DEFAULT 0,
        FOREIGN KEY (exam_id) REFERENCES exams(id) ON DELETE CASCADE,
        FOREIGN KEY (group_id) REFERENCES exam_question_groups(id) ON DELETE CASCADE,
        FOREIGN KEY (source_bank_id) REFERENCES question_bank(id) ON DELETE SET NULL
    );
    """,
    # 10. 配图资产库表
    """
    CREATE TABLE IF NOT EXISTS figure_assets (
        id TEXT PRIMARY KEY,
        owner_type TEXT NOT NULL CHECK (owner_type IN ('question', 'question_group', 'knowledge')),
        owner_id TEXT NOT NULL,
        source_type TEXT NOT NULL CHECK (source_type IN ('upload', 'svg', 'pdf_crop', 'script')),
        file_path TEXT NOT NULL DEFAULT '',
        svg_content TEXT NOT NULL DEFAULT '',
        caption TEXT NOT NULL DEFAULT '',
        width_percent INTEGER NOT NULL DEFAULT 60,
        crop_meta_json TEXT NOT NULL DEFAULT '{}',
        created_at TEXT NOT NULL DEFAULT (datetime('now'))
    );
    """,
    # 12. 复合异步任务与断点续跑状态表
    """
    CREATE TABLE IF NOT EXISTS background_tasks (
        id TEXT PRIMARY KEY,
        parent_task_id TEXT,
        task_type TEXT NOT NULL,
        target_id TEXT NOT NULL DEFAULT '',
        status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'running', 'paused', 'completed', 'failed', 'cancelled')),
        stage_name TEXT NOT NULL DEFAULT '',
        total_steps INTEGER NOT NULL DEFAULT 0,
        completed_steps INTEGER NOT NULL DEFAULT 0,
        current_message TEXT NOT NULL DEFAULT '',
        checkpoint_json TEXT NOT NULL DEFAULT '{}',
        token_usage_json TEXT NOT NULL DEFAULT '{}',
        error_message TEXT NOT NULL DEFAULT '',
        created_at TEXT NOT NULL DEFAULT (datetime('now')),
        updated_at TEXT NOT NULL DEFAULT (datetime('now')),
        FOREIGN KEY (parent_task_id) REFERENCES background_tasks(id) ON DELETE CASCADE
    );
    """,
    # 13. Web 运行时非敏感配置覆写表（严禁写入任何敏感凭据明文）
    """
    CREATE TABLE IF NOT EXISTS app_settings (
        key TEXT PRIMARY KEY,
        value_json TEXT NOT NULL,
        updated_at TEXT NOT NULL DEFAULT (datetime('now'))
    );
    """,
    # 14. 天津教材版本映射用户覆写表
    """
    CREATE TABLE IF NOT EXISTS tianjin_version_overrides (
        id TEXT PRIMARY KEY,
        stage TEXT NOT NULL,
        grade TEXT NOT NULL DEFAULT '',
        term TEXT NOT NULL DEFAULT '',
        subject TEXT NOT NULL,
        district TEXT NOT NULL DEFAULT 'default',
        publisher_version TEXT NOT NULL DEFAULT '',
        edition_year TEXT NOT NULL DEFAULT '',
        override_json TEXT NOT NULL DEFAULT '{}',
        updated_at TEXT NOT NULL DEFAULT (datetime('now'))
    );
    """,
    # 15. 用户自定义 / 覆写试卷蓝图表
    """
    CREATE TABLE IF NOT EXISTS custom_exam_blueprints (
        id TEXT PRIMARY KEY,
        base_blueprint_key TEXT,
        name TEXT NOT NULL,
        stage TEXT NOT NULL,
        subject TEXT NOT NULL,
        exam_type TEXT NOT NULL,
        blueprint_json TEXT NOT NULL DEFAULT '{}',
        is_active INTEGER NOT NULL DEFAULT 1,
        updated_at TEXT NOT NULL DEFAULT (datetime('now'))
    );
    """,
    # 高频查询辅助索引
    "CREATE INDEX IF NOT EXISTS idx_catalog_stage_subject ON platform_catalog_cache (stage, subject);",
    "CREATE INDEX IF NOT EXISTS idx_textbook_units_textbook ON textbook_units (textbook_id, sort_order);",
    "CREATE INDEX IF NOT EXISTS idx_parsed_pages_textbook ON parsed_pages (textbook_id, page_no);",
    "CREATE INDEX IF NOT EXISTS idx_knowledge_guides_unit ON knowledge_guides (unit_id);",
    "CREATE INDEX IF NOT EXISTS idx_exam_source_units_exam ON exam_source_units (exam_id, sort_order);",
    "CREATE INDEX IF NOT EXISTS idx_exam_question_groups_exam ON exam_question_groups (exam_id, section_index, sort_order);",
    "CREATE INDEX IF NOT EXISTS idx_exam_questions_exam ON exam_questions (exam_id, section_index, sort_order);",
    "CREATE INDEX IF NOT EXISTS idx_exam_questions_group ON exam_questions (group_id);",
    "CREATE INDEX IF NOT EXISTS idx_figure_assets_owner ON figure_assets (owner_type, owner_id);",
    "CREATE INDEX IF NOT EXISTS idx_background_tasks_parent ON background_tasks (parent_task_id);",
]

# 迁移 002：二期新增跨单元/跨册总复习专题讲义表及本地题库哈希/检索索引
_V002_PHASE2_STATEMENTS: list[str] = [
    # 16. 跨单元/跨册期中期末总复习专题讲义表
    """
    CREATE TABLE IF NOT EXISTS topic_review_guides (
        id TEXT PRIMARY KEY,
        title TEXT NOT NULL,
        stage TEXT NOT NULL,
        grade TEXT NOT NULL DEFAULT '',
        subject TEXT NOT NULL,
        unit_ids_json TEXT NOT NULL DEFAULT '[]',
        sections_json TEXT NOT NULL DEFAULT '{}',
        is_user_edited INTEGER NOT NULL DEFAULT 0,
        version INTEGER NOT NULL DEFAULT 1,
        previous_snapshot_json TEXT,
        created_at TEXT NOT NULL DEFAULT (datetime('now')),
        updated_at TEXT NOT NULL DEFAULT (datetime('now'))
    );
    """,
    "CREATE INDEX IF NOT EXISTS idx_question_bank_hash ON question_bank (content_hash);",
    "CREATE INDEX IF NOT EXISTS idx_question_bank_lookup ON question_bank (stage, subject, question_type, difficulty);",
    "CREATE INDEX IF NOT EXISTS idx_topic_review_stage_subject ON topic_review_guides (stage, subject);",
]

MIGRATIONS: list[tuple[int, str, list[str]]] = [
    (1, "001_initial_schema", _INITIAL_SCHEMA_STATEMENTS),
    (2, "002_phase2_bank_and_topic_review", _V002_PHASE2_STATEMENTS),
]


def apply_migrations(db_manager: DatabaseManager) -> int:
    """按版本号顺序幂等地应用数据库迁移脚本，通过进程内互斥锁与 BEGIN IMMEDIATE 写锁保证并发安全。"""
    lock = _get_migration_lock(db_manager.db_path)
    with lock:
        applied_count = 0
        with db_manager.connect() as conn:
            conn.execute("BEGIN IMMEDIATE;")
            conn.execute(_CREATE_MIGRATIONS_TABLE_SQL)
            rows = conn.execute("SELECT version FROM _schema_migrations").fetchall()
            applied_versions = {int(row["version"]) for row in rows}

            for version, name, statements in MIGRATIONS:
                if version in applied_versions:
                    continue
                for stmt in statements:
                    conn.execute(stmt)
                conn.execute(
                    "INSERT INTO _schema_migrations (version, name) VALUES (?, ?)",
                    (version, name),
                )
                applied_count += 1
        return applied_count
