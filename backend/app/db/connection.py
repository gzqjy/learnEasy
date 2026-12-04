"""SQLite 数据库连接管理器（强制启用 WAL 模式与外键约束）。"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from app.db.migrations import apply_migrations


class DatabaseManager:
    """管理本地 SQLite 数据库连接与版本化迁移。"""

    def __init__(self, db_path: Path | str) -> None:
        self.db_path = Path(db_path)

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        """创建并配置启用 WAL 模式与外键约束的 SQLite 连接上下文。"""
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(
            str(self.db_path),
            timeout=30.0,
            check_same_thread=False,
        )
        conn.row_factory = sqlite3.Row
        try:
            # 先设置 30000ms 忙等待超时（与 timeout=30.0 对齐），再启用 WAL 与外键约束
            conn.execute("PRAGMA busy_timeout=30000;")
            conn.execute("PRAGMA journal_mode=WAL;")
            conn.execute("PRAGMA foreign_keys=ON;")
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def run_migrations(self) -> int:
        """执行全部尚未应用的顺序数据库迁移，返回本次新增应用的迁移数量。"""
        return apply_migrations(self)
