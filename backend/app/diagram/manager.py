"""配图资产管理器：魔数校验、安全 UUID 防穿越写盘、SVG 自动消毒入库与关联删改查。"""

from __future__ import annotations

import json
import os
import sqlite3
import tempfile
import uuid
from pathlib import Path
from typing import Any, Literal

from app.config.loader import ConfigLoader, resolve_config_relative_path
from app.db.connection import DatabaseManager
from app.diagram.sanitizer import sanitize_svg

FigureOwnerType = Literal["question", "question_group", "knowledge"]
_VALID_OWNER_TYPES: frozenset[str] = frozenset({"question", "question_group", "knowledge"})

_PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
_JPEG_MAGIC = b"\xff\xd8\xff"
_GIF_MAGICS = (b"GIF87a", b"GIF89a")


def _validate_owner(owner_type: str, owner_id: str) -> tuple[FigureOwnerType, str]:
    """校验配图归属类型与归属对象 ID。"""
    clean_type = (owner_type or "").strip()
    if clean_type not in _VALID_OWNER_TYPES:
        raise ValueError(
            f"非法的配图归属类型 owner_type='{owner_type}'，仅支持 {sorted(_VALID_OWNER_TYPES)}"
        )
    clean_id = (owner_id or "").strip()
    if not clean_id:
        raise ValueError("配图归属对象 owner_id 不能为空")
    return clean_type, clean_id  # type: ignore[return-value]


def _validate_width_percent(width_percent: int) -> int:
    """严格校验配图版面宽度占比必须落在 [10, 100] 整数区间。"""
    if isinstance(width_percent, bool) or not isinstance(width_percent, int):
        raise ValueError(f"width_percent 必须为整数，当前类型: {type(width_percent).__name__}")
    if width_percent < 10 or width_percent > 100:
        raise ValueError(f"width_percent 必须在 10 至 100 之间，当前为: {width_percent}")
    return width_percent


def _detect_image_extension(content: bytes) -> str:
    """根据二进制文件头魔数识别并校验合法图片格式（PNG/JPEG/WEBP/GIF），返回安全扩展名。"""
    if not isinstance(content, (bytes, bytearray)) or not content:
        raise ValueError("上传图片字节内容为空，无法通过魔数校验")

    raw = bytes(content)
    if raw.startswith(_PNG_MAGIC):
        return ".png"
    if raw.startswith(_JPEG_MAGIC) and len(raw) >= 4:
        return ".jpg"
    if raw.startswith(_GIF_MAGICS):
        return ".gif"
    if len(raw) >= 12 and raw[:4] == b"RIFF" and raw[8:12] == b"WEBP":
        return ".webp"

    raise ValueError("图片魔数校验失败，仅支持 PNG、JPEG、WEBP、GIF 格式的真实图像文件")


def _write_bytes_atomic(target_path: Path, content: bytes) -> None:
    """使用同目录临时文件 + fsync + os.replace 原子写入图像字节到磁盘。"""
    target_path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=".fig_",
        suffix=".tmp",
        dir=str(target_path.parent),
    )
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, target_path)
    except Exception:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)
        raise


def _row_to_figure_dict(row: sqlite3.Row) -> dict[str, Any]:
    """将 figure_assets 查询行转换为标准业务字典。"""
    try:
        crop_meta = json.loads(str(row["crop_meta_json"] or "{}"))
        if not isinstance(crop_meta, dict):
            crop_meta = {}
    except ValueError:
        crop_meta = {}

    return {
        "id": str(row["id"]),
        "owner_type": str(row["owner_type"]),
        "owner_id": str(row["owner_id"]),
        "source_type": str(row["source_type"]),
        "file_path": str(row["file_path"]),
        "svg_content": str(row["svg_content"]),
        "caption": str(row["caption"]),
        "width_percent": int(row["width_percent"]),
        "crop_meta": crop_meta,
        "created_at": str(row["created_at"]),
    }


class DiagramManager:
    """统一管理题目、共享材料题组与知识点讲义的上传图片及消毒 SVG 配图资产。"""

    def __init__(self, config_loader: ConfigLoader, db: DatabaseManager) -> None:
        self._config_loader = config_loader
        self._db = db

    def _resolve_figures_dir(self) -> Path:
        """从运行时配置动态解析配图落盘根目录（data_dir/figures），严禁硬编码路径。"""
        settings = self._config_loader.load()
        data_dir = resolve_config_relative_path(
            settings.paths.data_dir, self._config_loader.config_path, must_exist=False
        )
        return (data_dir / "figures").resolve()

    def attach_uploaded_image(
        self,
        owner_type: FigureOwnerType,
        owner_id: str,
        filename: str,
        content: bytes,
        caption: str = "",
        width_percent: int = 60,
    ) -> dict[str, Any]:
        """校验图片魔数与宽度比例，以安全 UUID 文件名原子落盘并写入 figure_assets。"""
        valid_owner_type, valid_owner_id = _validate_owner(owner_type, owner_id)
        valid_width = _validate_width_percent(width_percent)
        if not filename or not str(filename).strip() or "\x00" in str(filename):
            raise ValueError("上传图片文件名不能为空且不能包含非法控制字符")

        ext = _detect_image_extension(content)
        clean_caption = (caption or "").strip()

        figures_dir = self._resolve_figures_dir()
        figures_dir.mkdir(parents=True, exist_ok=True)

        asset_id = uuid.uuid4().hex
        safe_filename = f"{asset_id}{ext}"
        target_path = (figures_dir / safe_filename).resolve()
        if target_path.parent != figures_dir or not target_path.is_relative_to(figures_dir):
            raise ValueError("非法的配图目标存储路径，已阻止潜在路径穿越")

        _write_bytes_atomic(target_path, content)

        try:
            with self._db.connect() as conn:
                conn.execute("BEGIN IMMEDIATE;")
                conn.execute(
                    """
                    INSERT INTO figure_assets (
                        id, owner_type, owner_id, source_type, file_path,
                        svg_content, caption, width_percent, crop_meta_json
                    ) VALUES (?, ?, ?, 'upload', ?, '', ?, ?, '{}')
                    """,
                    (
                        asset_id,
                        valid_owner_type,
                        valid_owner_id,
                        str(target_path),
                        clean_caption,
                        valid_width,
                    ),
                )
                row = conn.execute(
                    "SELECT * FROM figure_assets WHERE id = ?",
                    (asset_id,),
                ).fetchone()
        except Exception:
            if target_path.exists():
                target_path.unlink(missing_ok=True)
            raise

        assert row is not None
        return _row_to_figure_dict(row)

    def attach_svg_figure(
        self,
        owner_type: FigureOwnerType,
        owner_id: str,
        raw_svg: str,
        caption: str = "",
        width_percent: int = 60,
    ) -> dict[str, Any]:
        """经 XML DOM 白名单消毒后将矢量 SVG 配图绑定写入 figure_assets。"""
        valid_owner_type, valid_owner_id = _validate_owner(owner_type, owner_id)
        valid_width = _validate_width_percent(width_percent)
        clean_caption = (caption or "").strip()
        clean_svg = sanitize_svg(raw_svg)

        asset_id = uuid.uuid4().hex
        with self._db.connect() as conn:
            conn.execute("BEGIN IMMEDIATE;")
            conn.execute(
                """
                INSERT INTO figure_assets (
                    id, owner_type, owner_id, source_type, file_path,
                    svg_content, caption, width_percent, crop_meta_json
                ) VALUES (?, ?, ?, 'svg', '', ?, ?, ?, '{}')
                """,
                (
                    asset_id,
                    valid_owner_type,
                    valid_owner_id,
                    clean_svg,
                    clean_caption,
                    valid_width,
                ),
            )
            row = conn.execute(
                "SELECT * FROM figure_assets WHERE id = ?",
                (asset_id,),
            ).fetchone()

        assert row is not None
        return _row_to_figure_dict(row)

    def list_figures(self, owner_type: str, owner_id: str) -> list[dict[str, Any]]:
        """按归属类型与对象 ID 查询全部关联配图列表（按创建顺序返回）。"""
        valid_owner_type, valid_owner_id = _validate_owner(owner_type, owner_id)
        with self._db.connect() as conn:
            rows = conn.execute(
                """
                SELECT * FROM figure_assets
                WHERE owner_type = ? AND owner_id = ?
                ORDER BY created_at ASC, rowid ASC
                """,
                (valid_owner_type, valid_owner_id),
            ).fetchall()
        return [_row_to_figure_dict(row) for row in rows]

    def get_figure(self, asset_id: str) -> dict[str, Any] | None:
        """按配图资产主键 ID 查询单条记录，不存在返回 None。"""
        clean_id = (asset_id or "").strip()
        if not clean_id:
            raise ValueError("配图资产 ID 不能为空")
        with self._db.connect() as conn:
            row = conn.execute(
                "SELECT * FROM figure_assets WHERE id = ?",
                (clean_id,),
            ).fetchone()
        if row is None:
            return None
        return _row_to_figure_dict(row)

    def delete_figure(self, asset_id: str) -> bool:
        """删除配图资产数据库记录并安全清理对应的本地磁盘文件（若存在）。"""
        clean_id = (asset_id or "").strip()
        if not clean_id:
            raise ValueError("配图资产 ID 不能为空")

        with self._db.connect() as conn:
            conn.execute("BEGIN IMMEDIATE;")
            row = conn.execute(
                "SELECT file_path FROM figure_assets WHERE id = ?",
                (clean_id,),
            ).fetchone()
            if row is None:
                return False
            file_path_str = str(row["file_path"] or "").strip()
            conn.execute(
                "DELETE FROM figure_assets WHERE id = ?",
                (clean_id,),
            )

        if file_path_str:
            figures_dir = self._resolve_figures_dir()
            candidate = Path(file_path_str).resolve()
            if candidate.is_relative_to(figures_dir) and candidate.is_file():
                candidate.unlink(missing_ok=True)

        return True
