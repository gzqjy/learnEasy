"""轻量化多学生档案管理服务（默认开箱即用单个学习者，支持家庭多孩子隔离切换）。"""

from __future__ import annotations

import uuid
from typing import Any

from app.core.database import DatabaseManager

AVATAR_COLORS = ("#4f46e5", "#0ea5e9", "#10b981", "#f59e0b", "#ec4899", "#8b5cf6")


class StudentService:
    """管理学生档案 CRUD，并确保系统始终存在至少一个可用默认学习者档案。"""

    def __init__(self, db: DatabaseManager) -> None:
        self._db = db

    def ensure_default_student(self) -> dict[str, Any]:
        self._db.run_migrations()
        with self._db.connect() as conn:
            row = conn.execute("SELECT * FROM students ORDER BY created_at ASC LIMIT 1").fetchone()
            if row is not None:
                return dict(row)
            sid = f"stu_{uuid.uuid4().hex[:10]}"
            conn.execute(
                """
                INSERT INTO students (id, name, stage, grade, avatar_color)
                VALUES (?, ?, ?, ?, ?)
                """,
                (sid, "默认学习者", "junior", "七年级", AVATAR_COLORS[0]),
            )
            created = conn.execute("SELECT * FROM students WHERE id = ?", (sid,)).fetchone()
            return dict(created)

    def list_students(self) -> list[dict[str, Any]]:
        self.ensure_default_student()
        with self._db.connect() as conn:
            rows = conn.execute("SELECT * FROM students ORDER BY created_at ASC").fetchall()
        return [dict(r) for r in rows]

    def get_student(self, student_id: str | None) -> dict[str, Any]:
        if not student_id:
            return self.ensure_default_student()
        self._db.run_migrations()
        with self._db.connect() as conn:
            row = conn.execute("SELECT * FROM students WHERE id = ?", (student_id,)).fetchone()
        if row is None:
            return self.ensure_default_student()
        return dict(row)

    def create_student(
        self,
        *,
        name: str,
        stage: str = "junior",
        grade: str = "",
        avatar_color: str = "",
        default_textbook_id: str | None = None,
    ) -> dict[str, Any]:
        clean_name = (name or "").strip()
        if not clean_name:
            raise ValueError("学生姓名不能为空")
        self._db.run_migrations()
        existing_count = len(self.list_students())
        color = (avatar_color or "").strip() or AVATAR_COLORS[existing_count % len(AVATAR_COLORS)]
        sid = f"stu_{uuid.uuid4().hex[:10]}"
        with self._db.connect() as conn:
            conn.execute(
                """
                INSERT INTO students (id, name, stage, grade, avatar_color, default_textbook_id)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (sid, clean_name, stage or "junior", grade.strip(), color, default_textbook_id),
            )
            row = conn.execute("SELECT * FROM students WHERE id = ?", (sid,)).fetchone()
        return dict(row)

    def update_student(self, student_id: str, updates: dict[str, Any]) -> dict[str, Any]:
        self._db.run_migrations()
        allowed = ("name", "stage", "grade", "avatar_color", "default_textbook_id")
        fields: list[str] = []
        values: list[Any] = []
        for k in allowed:
            if k in updates and updates[k] is not None:
                val = updates[k].strip() if isinstance(updates[k], str) else updates[k]
                if k == "name" and not val:
                    raise ValueError("学生姓名不能为空")
                fields.append(f"{k} = ?")
                values.append(val)
        if not fields:
            return self.get_student(student_id)
        values.append(student_id)
        with self._db.connect() as conn:
            conn.execute(
                f"UPDATE students SET {', '.join(fields)}, updated_at = datetime('now') WHERE id = ?",
                values,
            )
            row = conn.execute("SELECT * FROM students WHERE id = ?", (student_id,)).fetchone()
        if row is None:
            raise KeyError(f"学生档案不存在: {student_id}")
        return dict(row)

    def delete_student(self, student_id: str) -> None:
        all_students = self.list_students()
        if len(all_students) <= 1:
            raise ValueError("至少需要保留一个学生档案")
        fallback_sid = next((s["id"] for s in all_students if s["id"] != student_id), "")
        with self._db.connect() as conn:
            if fallback_sid:
                # 若存在关联该学生的运行中/排队中教材流水线，先无缝转交给剩余学生，避免中途触发外键失败
                conn.execute(
                    "UPDATE textbook_pipeline_jobs SET student_id = ? WHERE student_id = ? AND status IN ('queued', 'running')",
                    (fallback_sid, student_id),
                )
            conn.execute("DELETE FROM students WHERE id = ?", (student_id,))
