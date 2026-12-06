"""全局「拍照讲解」服务（本地上传/剪贴板/摄像头/手机扫码直传 + 单题启发讲解追问 + 整页试卷批改）。"""

from __future__ import annotations

import json
import secrets
import uuid
from pathlib import Path
from typing import Any

from app.ai.prompts import PHOTO_PAGE_GRADE_SYSTEM, PHOTO_SINGLE_EXPLAIN_SYSTEM
from app.ai.service import AIService
from app.core.config import ConfigLoader
from app.core.database import DatabaseManager
from app.core.network import resolve_mobile_base_url
from app.infra.qr_generator import generate_qr_data_uri, generate_qr_svg
from app.services.mistake_service import MistakeService

_MIME_BY_EXT = {
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".webp": "image/webp",
    ".gif": "image/gif",
}


class PhotoService:
    """管理拍照讲解会话生命周期、手机扫码直传、视觉 AI 讲解/批改、多轮追问与错题一键入库。"""

    def __init__(
        self,
        config_loader: ConfigLoader,
        db: DatabaseManager,
        ai: AIService,
        mistakes: MistakeService,
    ) -> None:
        self._config_loader = config_loader
        self._db = db
        self._ai = ai
        self._mistakes = mistakes

    def _photos_dir(self) -> Path:
        settings = self._config_loader.load()
        d = self._config_loader.resolve_path(settings.paths.uploads_dir) / "photos"
        d.mkdir(parents=True, exist_ok=True)
        return d

    def _hydrate(self, row: Any) -> dict[str, Any]:
        d = dict(row)
        try:
            d["result"] = json.loads(d.pop("result_json", "{}") or "{}")
        except Exception:
            d["result"] = {}
        try:
            d["chat_history"] = json.loads(d.pop("chat_history_json", "[]") or "[]")
        except Exception:
            d["chat_history"] = []

        settings = self._config_loader.load()
        base_url, _ = resolve_mobile_base_url(settings)
        snap_url = f"{base_url}/m/snap/{d['session_token']}"
        d["mobile_snap_url"] = snap_url
        d["mobile_snap_qr_svg"] = generate_qr_svg(snap_url, scale=4)
        d["mobile_snap_qr_data_uri"] = generate_qr_data_uri(snap_url, scale=4)
        return d

    def create_session(
        self,
        *,
        student_id: str,
        textbook_id: str | None = None,
        chapter_id: str | None = None,
        mode: str = "single",
        explain_style: str = "socratic",
    ) -> dict[str, Any]:
        self._db.run_migrations()
        clean_mode = "page_grade" if mode == "page_grade" else "single"
        clean_style = "direct" if explain_style == "direct" else "socratic"
        sid = f"ph_{uuid.uuid4().hex[:10]}"
        token = secrets.token_urlsafe(12)
        with self._db.connect() as conn:
            conn.execute(
                """
                INSERT INTO photo_sessions (
                    id, student_id, textbook_id, chapter_id, session_token, mode, explain_style, status
                ) VALUES (?, ?, ?, ?, ?, ?, ?, 'waiting_upload')
                """,
                (sid, student_id, textbook_id or None, chapter_id or None, token, clean_mode, clean_style),
            )
            row = conn.execute("SELECT * FROM photo_sessions WHERE id = ?", (sid,)).fetchone()
        return self._hydrate(row)

    def get_session(self, session_id: str) -> dict[str, Any]:
        self._db.run_migrations()
        with self._db.connect() as conn:
            row = conn.execute("SELECT * FROM photo_sessions WHERE id = ?", (session_id,)).fetchone()
        if row is None:
            raise KeyError(f"拍照会话不存在: {session_id}")
        return self._hydrate(row)

    def get_session_by_token(self, session_token: str) -> dict[str, Any]:
        self._db.run_migrations()
        with self._db.connect() as conn:
            row = conn.execute("SELECT * FROM photo_sessions WHERE session_token = ?", (session_token.strip(),)).fetchone()
        if row is None:
            raise KeyError("无效或已过期的扫码拍照会话")
        return self._hydrate(row)

    def list_sessions(self, student_id: str, limit: int = 20) -> list[dict[str, Any]]:
        self._db.run_migrations()
        with self._db.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM photo_sessions WHERE student_id = ? ORDER BY created_at DESC LIMIT ?",
                (student_id, limit),
            ).fetchall()
        return [self._hydrate(r) for r in rows]

    def attach_image(
        self,
        session_id: str,
        image_bytes: bytes,
        filename: str,
        *,
        mode: str | None = None,
        explain_style: str | None = None,
    ) -> dict[str, Any]:
        if not image_bytes:
            raise ValueError("图片内容不能为空")
        ext = Path(filename or "photo.jpg").suffix.lower()
        if ext not in _MIME_BY_EXT:
            ext = ".jpg"
        dest = self._photos_dir() / f"{session_id}_{uuid.uuid4().hex[:6]}{ext}"
        dest.write_bytes(image_bytes)
        rel_url = f"/uploads/photos/{dest.name}"

        sets = ["image_path = ?", "status = 'uploaded'", "error_message = ''", "updated_at = datetime('now')"]
        params: list[Any] = [rel_url]
        if mode in ("single", "page_grade"):
            sets.append("mode = ?")
            params.append(mode)
        if explain_style in ("socratic", "direct"):
            sets.append("explain_style = ?")
            params.append(explain_style)
        params.append(session_id)

        with self._db.connect() as conn:
            conn.execute(f"UPDATE photo_sessions SET {', '.join(sets)} WHERE id = ?", params)
        return self.get_session(session_id)

    def _read_session_image(self, session: dict[str, Any]) -> tuple[bytes, str]:
        rel = str(session.get("image_path") or "").strip()
        if not rel:
            raise ValueError("请先上传或拍摄题目图片")
        filename = Path(rel).name
        disk_path = self._photos_dir() / filename
        if not disk_path.is_file():
            raise FileNotFoundError("会话关联的图片文件不存在")
        mime = _MIME_BY_EXT.get(disk_path.suffix.lower(), "image/jpeg")
        return disk_path.read_bytes(), mime

    async def analyze_session(
        self,
        session_id: str,
        *,
        mode: str | None = None,
        explain_style: str | None = None,
    ) -> dict[str, Any]:
        """调用视觉 AI 对图片执行单题精讲或整页试卷批改判错。"""
        session = self.get_session(session_id)
        active_mode = mode if mode in ("single", "page_grade") else session["mode"]
        active_style = explain_style if explain_style in ("socratic", "direct") else session["explain_style"]
        img_bytes, mime = self._read_session_image(session)

        with self._db.connect() as conn:
            conn.execute(
                "UPDATE photo_sessions SET mode = ?, explain_style = ?, status = 'analyzing', error_message = '', updated_at = datetime('now') WHERE id = ?",
                (active_mode, active_style, session_id),
            )

        try:
            if active_mode == "page_grade":
                result = await self._ai.complete_json(
                    PHOTO_PAGE_GRADE_SYSTEM,
                    "请仔细识别这张整页已作答试卷/作业图片，逐题核对学生答案并标出所有错题。",
                    role="strong_vision",
                    images=[(img_bytes, mime)],
                    temperature=0.15,
                    thinking_budget=512,
                )
            else:
                result = await self._ai.complete_json(
                    PHOTO_SINGLE_EXPLAIN_SYSTEM,
                    "请识别图片中的错题或题目，先给出循序渐进的启发式思路提示，再给出准确答案，并务必在 methods 中提供 2~3 种不同思路的详细分步讲解（如常规通法 + 画图/巧算/逆向法），最后给出避坑总结。",
                    role="strong_vision",
                    images=[(img_bytes, mime)],
                    temperature=0.2,
                    thinking_budget=1024,
                )

            with self._db.connect() as conn:
                conn.execute(
                    "UPDATE photo_sessions SET status = 'done', result_json = ?, updated_at = datetime('now') WHERE id = ?",
                    (json.dumps(result, ensure_ascii=False), session_id),
                )
            return self.get_session(session_id)
        except Exception as exc:
            with self._db.connect() as conn:
                conn.execute(
                    "UPDATE photo_sessions SET status = 'failed', error_message = ?, updated_at = datetime('now') WHERE id = ?",
                    (str(exc), session_id),
                )
            raise

    async def follow_up_chat(self, session_id: str, question_text: str) -> dict[str, Any]:
        """围绕当前拍题讲解进行多轮追问答疑。"""
        q_clean = (question_text or "").strip()
        if not q_clean:
            raise ValueError("追问内容不能为空")
        session = self.get_session(session_id)
        res = session.get("result") or {}
        history = list(session.get("chat_history") or [])

        context_prompt = (
            "你正在为中小学生解答一道刚拍下来的题目，请用耐心、通俗、循序渐进的语言回答追问（公式用 $...$）。\n"
            f"原题：{res.get('recognized_stem_md') or res.get('page_summary') or ''}\n"
            f"参考解析：{res.get('analysis_md') or ''}\n"
            f"参考答案：{res.get('answer_md') or ''}"
        )
        messages: list[dict[str, Any]] = [{"role": "system", "content": context_prompt}]
        for turn in history[-8:]:
            messages.append({"role": turn.get("role", "user"), "content": turn.get("content", "")})
        messages.append({"role": "user", "content": q_clean})

        reply = await self._ai.complete(messages, role="text", temperature=0.35, thinking_budget=256)
        history.append({"role": "user", "content": q_clean})
        history.append({"role": "assistant", "content": reply})

        with self._db.connect() as conn:
            conn.execute(
                "UPDATE photo_sessions SET chat_history_json = ?, updated_at = datetime('now') WHERE id = ?",
                (json.dumps(history, ensure_ascii=False), session_id),
            )
        return self.get_session(session_id)

    def save_to_mistakes(
        self,
        session_id: str,
        *,
        selected_indices: list[int] | None = None,
        error_reason: str = "思路卡壳",
        knowledge_point_override: str = "",
    ) -> list[dict[str, Any]]:
        """将单题讲解结果或整页试卷批改确认的错题一键收录进错题本（保留原图）。"""
        session = self.get_session(session_id)
        res = session.get("result") or {}
        created: list[dict[str, Any]] = []

        if session["mode"] == "page_grade":
            items = res.get("items") if isinstance(res.get("items"), list) else []
            target_indices = (
                selected_indices
                if selected_indices is not None
                else [i for i, it in enumerate(items) if isinstance(it, dict) and not it.get("is_correct", True)]
            )
            for idx in target_indices:
                if 0 <= idx < len(items) and isinstance(items[idx], dict):
                    it = items[idx]
                    m = self._mistakes.add_mistake(
                        student_id=session["student_id"],
                        textbook_id=session.get("textbook_id"),
                        chapter_id=session.get("chapter_id"),
                        source_type="photo_page",
                        source_ref_id=f"ph:{session_id}:item:{idx}",
                        knowledge_point=str(it.get("knowledge_point") or "试卷批改错题").strip(),
                        stem_md=str(it.get("recognized_stem_md") or f"第 {it.get('question_no', idx + 1)} 题").strip(),
                        correct_answer_md=str(it.get("correct_answer_md") or "").strip(),
                        analysis_md=str(it.get("analysis_md") or "").strip(),
                        student_answer_md=str(it.get("student_answer_md") or "").strip(),
                        error_reason=str(it.get("error_reason") or error_reason or "计算失误").strip(),
                        image_path=session.get("image_path") or "",
                    )
                    created.append(m)
        else:
            stem = str(res.get("recognized_stem_md") or "").strip()
            if not stem:
                raise ValueError("尚未完成识图讲解，无法收录错题")
            analysis_parts = [str(res.get("analysis_md") or "").strip()]
            raw_methods = res.get("methods") if isinstance(res.get("methods"), list) else []
            for m_item in raw_methods:
                if isinstance(m_item, dict) and m_item.get("steps_md"):
                    m_name = str(m_item.get("method_name") or "解法").strip()
                    analysis_parts.append(f"\n\n**{m_name}**\n{str(m_item.get('steps_md')).strip()}")
            full_analysis = "".join(p for p in analysis_parts if p).strip()
            m = self._mistakes.add_mistake(
                student_id=session["student_id"],
                textbook_id=session.get("textbook_id"),
                chapter_id=session.get("chapter_id"),
                source_type="photo_single",
                source_ref_id=f"ph:{session_id}:single",
                knowledge_point=knowledge_point_override.strip() or str(res.get("knowledge_point") or "拍题知识点").strip(),
                stem_md=stem,
                correct_answer_md=str(res.get("answer_md") or "").strip(),
                analysis_md=full_analysis,
                error_reason=error_reason or "思路卡壳",
                image_path=session.get("image_path") or "",
            )
            created.append(m)
        return created
