"""LearnEasy v2 线程安全 SQLite 数据库管理器与精简 14 表版本化迁移器。"""

from __future__ import annotations

import json
import sqlite3
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

_SCHEMA_V1_STATEMENTS: list[str] = [
    """
    CREATE TABLE IF NOT EXISTS _schema_migrations (
        version INTEGER PRIMARY KEY,
        name TEXT NOT NULL,
        applied_at TEXT NOT NULL DEFAULT (datetime('now'))
    );
    """,
    # 1. 学生档案表（轻量化多学生隔离）
    """
    CREATE TABLE IF NOT EXISTS students (
        id TEXT PRIMARY KEY,
        name TEXT NOT NULL,
        stage TEXT NOT NULL DEFAULT 'junior',
        grade TEXT NOT NULL DEFAULT '',
        avatar_color TEXT NOT NULL DEFAULT '#4f46e5',
        default_textbook_id TEXT,
        created_at TEXT NOT NULL DEFAULT (datetime('now')),
        updated_at TEXT NOT NULL DEFAULT (datetime('now'))
    );
    """,
    # 2. 教材主表（本地 PDF + 智慧教育平台双通道，全国通用）
    """
    CREATE TABLE IF NOT EXISTS textbooks (
        id TEXT PRIMARY KEY,
        title TEXT NOT NULL,
        stage TEXT NOT NULL DEFAULT 'junior',
        grade TEXT NOT NULL DEFAULT '',
        term TEXT NOT NULL DEFAULT '',
        subject TEXT NOT NULL DEFAULT '数学',
        publisher TEXT NOT NULL DEFAULT '',
        source_type TEXT NOT NULL DEFAULT 'local' CHECK (source_type IN ('local', 'zxx')),
        zxx_content_id TEXT,
        file_path TEXT NOT NULL,
        sha256 TEXT NOT NULL UNIQUE,
        page_count INTEGER NOT NULL DEFAULT 0,
        toc_status TEXT NOT NULL DEFAULT 'pending',
        created_at TEXT NOT NULL DEFAULT (datetime('now'))
    );
    """,
    # 3. 教材单元与章节目录树表
    """
    CREATE TABLE IF NOT EXISTS textbook_chapters (
        id TEXT PRIMARY KEY,
        textbook_id TEXT NOT NULL,
        parent_id TEXT,
        level TEXT NOT NULL DEFAULT 'unit' CHECK (level IN ('unit', 'section')),
        title TEXT NOT NULL,
        sort_order INTEGER NOT NULL DEFAULT 0,
        start_page INTEGER NOT NULL DEFAULT 1,
        end_page INTEGER NOT NULL DEFAULT 1,
        parse_status TEXT NOT NULL DEFAULT 'pending' CHECK (parse_status IN ('pending', 'parsing', 'parsed', 'failed')),
        parsed_summary TEXT NOT NULL DEFAULT '',
        updated_at TEXT NOT NULL DEFAULT (datetime('now')),
        FOREIGN KEY (textbook_id) REFERENCES textbooks(id) ON DELETE CASCADE,
        FOREIGN KEY (parent_id) REFERENCES textbook_chapters(id) ON DELETE CASCADE
    );
    """,
    # 4. 逐页解析 Markdown 缓存（跨学生复用，节省 Token）
    """
    CREATE TABLE IF NOT EXISTS parsed_pages (
        id TEXT PRIMARY KEY,
        textbook_id TEXT NOT NULL,
        page_no INTEGER NOT NULL,
        parser_type TEXT NOT NULL DEFAULT 'text' CHECK (parser_type IN ('text', 'vlm')),
        markdown_content TEXT NOT NULL DEFAULT '',
        updated_at TEXT NOT NULL DEFAULT (datetime('now')),
        UNIQUE (textbook_id, page_no),
        FOREIGN KEY (textbook_id) REFERENCES textbooks(id) ON DELETE CASCADE
    );
    """,
    # 5. 模块 1：知识点梳理表
    """
    CREATE TABLE IF NOT EXISTS knowledge_guides (
        id TEXT PRIMARY KEY,
        student_id TEXT NOT NULL,
        textbook_id TEXT NOT NULL,
        chapter_id TEXT NOT NULL,
        title TEXT NOT NULL,
        summary_md TEXT NOT NULL DEFAULT '',
        concepts_json TEXT NOT NULL DEFAULT '[]',
        formulas_json TEXT NOT NULL DEFAULT '[]',
        mindmap_mermaid TEXT NOT NULL DEFAULT '',
        pitfalls_json TEXT NOT NULL DEFAULT '[]',
        examples_json TEXT NOT NULL DEFAULT '[]',
        mastery_map_json TEXT NOT NULL DEFAULT '{}',
        updated_at TEXT NOT NULL DEFAULT (datetime('now')),
        UNIQUE (student_id, chapter_id),
        FOREIGN KEY (student_id) REFERENCES students(id) ON DELETE CASCADE,
        FOREIGN KEY (textbook_id) REFERENCES textbooks(id) ON DELETE CASCADE,
        FOREIGN KEY (chapter_id) REFERENCES textbook_chapters(id) ON DELETE CASCADE
    );
    """,
    # 6. 模块 2：难点提高表（重难点模型、解题通法、陷阱、一题多解与互动梯度变式题）
    """
    CREATE TABLE IF NOT EXISTS breakthrough_guides (
        id TEXT PRIMARY KEY,
        student_id TEXT NOT NULL,
        textbook_id TEXT NOT NULL,
        chapter_id TEXT NOT NULL,
        title TEXT NOT NULL,
        targeted_weak_points INTEGER NOT NULL DEFAULT 0,
        models_json TEXT NOT NULL DEFAULT '[]',
        methods_json TEXT NOT NULL DEFAULT '[]',
        traps_json TEXT NOT NULL DEFAULT '[]',
        multi_solutions_json TEXT NOT NULL DEFAULT '[]',
        practices_json TEXT NOT NULL DEFAULT '[]',
        updated_at TEXT NOT NULL DEFAULT (datetime('now')),
        UNIQUE (student_id, chapter_id),
        FOREIGN KEY (student_id) REFERENCES students(id) ON DELETE CASCADE,
        FOREIGN KEY (textbook_id) REFERENCES textbooks(id) ON DELETE CASCADE,
        FOREIGN KEY (chapter_id) REFERENCES textbook_chapters(id) ON DELETE CASCADE
    );
    """,
    # 7. 模块 3：试卷主表（单元 / 月考 / 期中 / 期末）
    """
    CREATE TABLE IF NOT EXISTS exams (
        id TEXT PRIMARY KEY,
        student_id TEXT NOT NULL,
        textbook_id TEXT NOT NULL,
        title TEXT NOT NULL,
        exam_type TEXT NOT NULL CHECK (exam_type IN ('unit', 'monthly', 'midterm', 'final')),
        chapter_ids_json TEXT NOT NULL DEFAULT '[]',
        difficulty TEXT NOT NULL DEFAULT 'balanced',
        weak_point_weighted INTEGER NOT NULL DEFAULT 0,
        total_score REAL NOT NULL DEFAULT 100.0,
        duration_minutes INTEGER NOT NULL DEFAULT 60,
        qr_mode TEXT NOT NULL DEFAULT 'lan_web' CHECK (qr_mode IN ('lan_web', 'offline_text', 'both')),
        share_token TEXT NOT NULL UNIQUE,
        created_at TEXT NOT NULL DEFAULT (datetime('now')),
        FOREIGN KEY (student_id) REFERENCES students(id) ON DELETE CASCADE,
        FOREIGN KEY (textbook_id) REFERENCES textbooks(id) ON DELETE CASCADE
    );
    """,
    # 8. 试卷题目表（支持内联 SVG 与配图、标错同步回错题本）
    """
    CREATE TABLE IF NOT EXISTS exam_questions (
        id TEXT PRIMARY KEY,
        exam_id TEXT NOT NULL,
        section_title TEXT NOT NULL DEFAULT '一、选择题',
        question_no INTEGER NOT NULL DEFAULT 1,
        question_type TEXT NOT NULL DEFAULT 'single_choice',
        score REAL NOT NULL DEFAULT 5.0,
        difficulty TEXT NOT NULL DEFAULT 'medium',
        knowledge_point TEXT NOT NULL DEFAULT '',
        stem_md TEXT NOT NULL DEFAULT '',
        options_json TEXT NOT NULL DEFAULT '[]',
        answer_md TEXT NOT NULL DEFAULT '',
        analysis_md TEXT NOT NULL DEFAULT '',
        svg_content TEXT NOT NULL DEFAULT '',
        image_path TEXT NOT NULL DEFAULT '',
        is_marked_wrong INTEGER NOT NULL DEFAULT 0,
        mistake_id TEXT,
        sort_order INTEGER NOT NULL DEFAULT 0,
        FOREIGN KEY (exam_id) REFERENCES exams(id) ON DELETE CASCADE
    );
    """,
    # 9. 模块 4：错题收集表（含 FSRS 动态遗忘曲线 + 变式过关状态）
    """
    CREATE TABLE IF NOT EXISTS mistakes (
        id TEXT PRIMARY KEY,
        student_id TEXT NOT NULL,
        textbook_id TEXT,
        chapter_id TEXT,
        source_type TEXT NOT NULL DEFAULT 'manual' CHECK (
            source_type IN ('exam', 'exam_mobile', 'photo_single', 'photo_page', 'breakthrough', 'manual')
        ),
        source_ref_id TEXT NOT NULL DEFAULT '',
        knowledge_point TEXT NOT NULL DEFAULT '综合知识点',
        stem_md TEXT NOT NULL DEFAULT '',
        options_json TEXT NOT NULL DEFAULT '[]',
        correct_answer_md TEXT NOT NULL DEFAULT '',
        analysis_md TEXT NOT NULL DEFAULT '',
        student_answer_md TEXT NOT NULL DEFAULT '',
        error_reason TEXT NOT NULL DEFAULT '概念不清',
        image_path TEXT NOT NULL DEFAULT '',
        svg_content TEXT NOT NULL DEFAULT '',
        state TEXT NOT NULL DEFAULT 'new' CHECK (
            state IN ('new', 'learning', 'review', 'variant_check', 'mastered')
        ),
        fsrs_stability REAL NOT NULL DEFAULT 1.0,
        fsrs_difficulty REAL NOT NULL DEFAULT 5.0,
        fsrs_reps INTEGER NOT NULL DEFAULT 0,
        fsrs_lapses INTEGER NOT NULL DEFAULT 0,
        last_review_at TEXT,
        next_review_at TEXT NOT NULL DEFAULT (datetime('now')),
        pending_variant_json TEXT NOT NULL DEFAULT '',
        created_at TEXT NOT NULL DEFAULT (datetime('now')),
        updated_at TEXT NOT NULL DEFAULT (datetime('now')),
        FOREIGN KEY (student_id) REFERENCES students(id) ON DELETE CASCADE,
        FOREIGN KEY (textbook_id) REFERENCES textbooks(id) ON DELETE SET NULL,
        FOREIGN KEY (chapter_id) REFERENCES textbook_chapters(id) ON DELETE SET NULL
    );
    """,
    # 10. 错题复习与变式验证轨迹表
    """
    CREATE TABLE IF NOT EXISTS mistake_reviews (
        id TEXT PRIMARY KEY,
        mistake_id TEXT NOT NULL,
        student_id TEXT NOT NULL,
        review_mode TEXT NOT NULL DEFAULT 'original' CHECK (review_mode IN ('original', 'variant')),
        rating INTEGER NOT NULL CHECK (rating BETWEEN 1 AND 4),
        is_correct INTEGER NOT NULL DEFAULT 0,
        variant_question_json TEXT NOT NULL DEFAULT '',
        student_response_md TEXT NOT NULL DEFAULT '',
        stability_before REAL NOT NULL DEFAULT 1.0,
        stability_after REAL NOT NULL DEFAULT 1.0,
        difficulty_before REAL NOT NULL DEFAULT 5.0,
        difficulty_after REAL NOT NULL DEFAULT 5.0,
        reviewed_at TEXT NOT NULL DEFAULT (datetime('now')),
        FOREIGN KEY (mistake_id) REFERENCES mistakes(id) ON DELETE CASCADE,
        FOREIGN KEY (student_id) REFERENCES students(id) ON DELETE CASCADE
    );
    """,
    # 11. 知识点级掌握度聚合表（0-100%）
    """
    CREATE TABLE IF NOT EXISTS knowledge_mastery (
        id TEXT PRIMARY KEY,
        student_id TEXT NOT NULL,
        textbook_id TEXT NOT NULL DEFAULT '',
        chapter_id TEXT NOT NULL DEFAULT '',
        knowledge_point TEXT NOT NULL,
        mastery_score REAL NOT NULL DEFAULT 50.0,
        mistake_count INTEGER NOT NULL DEFAULT 0,
        mastered_count INTEGER NOT NULL DEFAULT 0,
        variant_pass_rate REAL NOT NULL DEFAULT 0.0,
        updated_at TEXT NOT NULL DEFAULT (datetime('now')),
        UNIQUE (student_id, textbook_id, knowledge_point),
        FOREIGN KEY (student_id) REFERENCES students(id) ON DELETE CASCADE
    );
    """,
    # 12. 全局拍照讲解会话表（含手机扫码直传、单题追问与整页试卷批改）
    """
    CREATE TABLE IF NOT EXISTS photo_sessions (
        id TEXT PRIMARY KEY,
        student_id TEXT NOT NULL,
        textbook_id TEXT,
        chapter_id TEXT,
        session_token TEXT NOT NULL UNIQUE,
        mode TEXT NOT NULL DEFAULT 'single' CHECK (mode IN ('single', 'page_grade')),
        explain_style TEXT NOT NULL DEFAULT 'socratic' CHECK (explain_style IN ('socratic', 'direct')),
        image_path TEXT NOT NULL DEFAULT '',
        status TEXT NOT NULL DEFAULT 'waiting_upload' CHECK (
            status IN ('waiting_upload', 'uploaded', 'analyzing', 'done', 'failed')
        ),
        result_json TEXT NOT NULL DEFAULT '{}',
        chat_history_json TEXT NOT NULL DEFAULT '[]',
        error_message TEXT NOT NULL DEFAULT '',
        created_at TEXT NOT NULL DEFAULT (datetime('now')),
        updated_at TEXT NOT NULL DEFAULT (datetime('now')),
        FOREIGN KEY (student_id) REFERENCES students(id) ON DELETE CASCADE
    );
    """,
    # 13. 非敏感系统配置表（AI 提供商配置、局域网/二维码偏好等）
    """
    CREATE TABLE IF NOT EXISTS app_settings (
        key TEXT PRIMARY KEY,
        value_json TEXT NOT NULL DEFAULT '{}',
        updated_at TEXT NOT NULL DEFAULT (datetime('now'))
    );
    """,
    # 14. 智慧教育平台公开目录本地缓存表
    """
    CREATE TABLE IF NOT EXISTS platform_catalog_cache (
        content_id TEXT PRIMARY KEY,
        title TEXT NOT NULL,
        stage TEXT NOT NULL DEFAULT '',
        grade TEXT NOT NULL DEFAULT '',
        term TEXT NOT NULL DEFAULT '',
        subject TEXT NOT NULL DEFAULT '',
        publisher TEXT NOT NULL DEFAULT '',
        tag_paths_json TEXT NOT NULL DEFAULT '[]',
        preview_url TEXT NOT NULL DEFAULT '',
        download_meta_json TEXT NOT NULL DEFAULT '{}',
        synced_at TEXT NOT NULL DEFAULT (datetime('now'))
    );
    """,
    # 15. 教材全自动流水线后台任务表（目录识别 -> 逐单元解析 -> 知识点梳理 -> 难点提高）
    """
    CREATE TABLE IF NOT EXISTS textbook_pipeline_jobs (
        id TEXT PRIMARY KEY,
        textbook_id TEXT NOT NULL,
        student_id TEXT NOT NULL,
        trigger_reason TEXT NOT NULL DEFAULT 'manual',
        mode TEXT NOT NULL DEFAULT 'incremental' CHECK (mode IN ('incremental', 'force', 'retry_failed')),
        status TEXT NOT NULL DEFAULT 'queued' CHECK (
            status IN ('queued', 'running', 'completed', 'partial_failed', 'failed', 'cancelled', 'interrupted')
        ),
        stage TEXT NOT NULL DEFAULT 'queued',
        total_units INTEGER NOT NULL DEFAULT 0,
        completed_units INTEGER NOT NULL DEFAULT 0,
        failed_units INTEGER NOT NULL DEFAULT 0,
        current_unit_id TEXT NOT NULL DEFAULT '',
        current_unit_title TEXT NOT NULL DEFAULT '',
        current_step TEXT NOT NULL DEFAULT '',
        unit_statuses_json TEXT NOT NULL DEFAULT '[]',
        error_message TEXT NOT NULL DEFAULT '',
        created_at TEXT NOT NULL DEFAULT (datetime('now')),
        updated_at TEXT NOT NULL DEFAULT (datetime('now')),
        finished_at TEXT,
        FOREIGN KEY (textbook_id) REFERENCES textbooks(id) ON DELETE CASCADE
    );
    """,
    # 常用查询索引
    "CREATE INDEX IF NOT EXISTS idx_chapters_textbook ON textbook_chapters(textbook_id, sort_order);",
    "CREATE INDEX IF NOT EXISTS idx_exams_student ON exams(student_id, created_at DESC);",
    "CREATE INDEX IF NOT EXISTS idx_exam_questions_exam ON exam_questions(exam_id, sort_order);",
    "CREATE INDEX IF NOT EXISTS idx_mistakes_student_due ON mistakes(student_id, state, next_review_at);",
    "CREATE INDEX IF NOT EXISTS idx_mistakes_student_kp ON mistakes(student_id, textbook_id, knowledge_point);",
    "CREATE INDEX IF NOT EXISTS idx_mastery_student ON knowledge_mastery(student_id, textbook_id, mastery_score);",
    "CREATE INDEX IF NOT EXISTS idx_photo_student ON photo_sessions(student_id, created_at DESC);",
    "CREATE INDEX IF NOT EXISTS idx_pipeline_jobs_textbook ON textbook_pipeline_jobs(textbook_id, created_at DESC);",
    "CREATE INDEX IF NOT EXISTS idx_pipeline_jobs_status ON textbook_pipeline_jobs(status, created_at ASC);",
]


class DatabaseManager:
    """线程安全 SQLite 连接管理与版本化 Schema 初始化。"""

    def __init__(self, db_path: Path | str) -> None:
        self.db_path = Path(db_path).expanduser().resolve()
        self._lock = threading.RLock()
        self._migrated = False

    def _open_conn(self) -> sqlite3.Connection:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self.db_path), timeout=30.0, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON;")
        conn.execute("PRAGMA journal_mode = WAL;")
        conn.execute("PRAGMA busy_timeout = 30000;")
        return conn

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        conn = self._open_conn()
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def run_migrations(self) -> None:
        with self._lock:
            if self._migrated and self.db_path.exists():
                return
            with self.connect() as conn:
                for stmt in _SCHEMA_V1_STATEMENTS:
                    conn.execute(stmt)
                conn.execute(
                    "INSERT OR IGNORE INTO _schema_migrations (version, name) VALUES (1, 'v2_clean_slate_schema')"
                )
                conn.execute(
                    "INSERT OR IGNORE INTO _schema_migrations (version, name) VALUES (2, 'add_textbook_pipeline_jobs')"
                )
                # v3 增量兼容迁移：为章节与讲义补充内容指纹列，支持教材更新时的知识点精准增删差异同步
                for tbl, col in (
                    ("textbook_chapters", "content_hash"),
                    ("knowledge_guides", "source_hash"),
                    ("breakthrough_guides", "source_hash"),
                ):
                    cols = {r[1] for r in conn.execute(f"PRAGMA table_info({tbl})").fetchall()}
                    if col not in cols:
                        conn.execute(f"ALTER TABLE {tbl} ADD COLUMN {col} TEXT NOT NULL DEFAULT ''")
                conn.execute(
                    "INSERT OR IGNORE INTO _schema_migrations (version, name) VALUES (3, 'add_content_source_hash_for_diff_sync')"
                )
                # v4 增量兼容迁移：支持自动目录质检、智慧平台 PDF 版本指纹比对与待差异同步状态
                tb_cols = {r[1] for r in conn.execute("PRAGMA table_info(textbooks)").fetchall()}
                for col, ddl in (
                    ("toc_source", "TEXT NOT NULL DEFAULT ''"),
                    ("file_md5", "TEXT NOT NULL DEFAULT ''"),
                    ("zxx_remote_version", "TEXT NOT NULL DEFAULT ''"),
                    ("pending_diff_sync", "INTEGER NOT NULL DEFAULT 0"),
                ):
                    if col not in tb_cols:
                        conn.execute(f"ALTER TABLE textbooks ADD COLUMN {col} {ddl}")
                conn.execute(
                    "INSERT OR IGNORE INTO _schema_migrations (version, name) VALUES (4, 'add_auto_toc_and_pdf_update_tracking')"
                )
                # v5 增量迁移：统一组卷与插图检测修复任务轨迹及持久化修复报告表（支持三维度任务中心分组与历史回溯）
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS task_runs (
                        id TEXT PRIMARY KEY,
                        category TEXT NOT NULL CHECK (category IN ('exam_generate', 'figure_repair')),
                        entity_type TEXT NOT NULL CHECK (entity_type IN ('exam', 'knowledge_guide', 'breakthrough_guide')),
                        entity_id TEXT NOT NULL,
                        entity_title TEXT NOT NULL DEFAULT '',
                        textbook_id TEXT NOT NULL DEFAULT '',
                        student_id TEXT NOT NULL DEFAULT '',
                        trigger_reason TEXT NOT NULL DEFAULT 'manual',
                        status TEXT NOT NULL DEFAULT 'running' CHECK (
                            status IN ('queued', 'running', 'completed', 'failed', 'interrupted', 'cancelled')
                        ),
                        summary TEXT NOT NULL DEFAULT '',
                        error_message TEXT NOT NULL DEFAULT '',
                        payload_json TEXT NOT NULL DEFAULT '{}',
                        report_json TEXT NOT NULL DEFAULT '{}',
                        created_at TEXT NOT NULL DEFAULT (datetime('now')),
                        updated_at TEXT NOT NULL DEFAULT (datetime('now')),
                        finished_at TEXT
                    );
                    """
                )
                conn.execute(
                    "CREATE INDEX IF NOT EXISTS idx_task_runs_cat_entity ON task_runs(category, entity_type, entity_id, created_at DESC);"
                )
                conn.execute(
                    "CREATE INDEX IF NOT EXISTS idx_task_runs_status ON task_runs(category, status, created_at DESC);"
                )
                conn.execute(
                    "INSERT OR IGNORE INTO _schema_migrations (version, name) VALUES (5, 'add_unified_task_runs_and_figure_reports')"
                )
            self._migrated = True

    def get_setting(self, key: str, default: Any = None) -> Any:
        self.run_migrations()
        with self.connect() as conn:
            row = conn.execute("SELECT value_json FROM app_settings WHERE key = ?", (key,)).fetchone()
        if row is None:
            return default
        try:
            return json.loads(row["value_json"])
        except Exception:
            return default

    def set_setting(self, key: str, value: Any) -> None:
        self.run_migrations()
        payload = json.dumps(value, ensure_ascii=False)
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO app_settings (key, value_json, updated_at)
                VALUES (?, ?, datetime('now'))
                ON CONFLICT(key) DO UPDATE SET
                    value_json = excluded.value_json,
                    updated_at = datetime('now')
                """,
                (key, payload),
            )
