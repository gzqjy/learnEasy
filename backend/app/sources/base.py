"""教材获取通道公共异常模型、安全脱敏工具、元数据标准化与 PDF 校验去重落盘基座。"""

from __future__ import annotations

import hashlib
import os
import re
import sqlite3
import tempfile
import uuid
from pathlib import Path
from typing import Any, Literal
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import pymupdf

from app.config.loader import resolve_config_relative_path
from app.config.models import AppSettings
from app.config.secrets_store import SecretsStore
from app.db.connection import DatabaseManager

SourceErrorCode = Literal[
    "AUTH_MISSING",
    "AUTH_EXPIRED",
    "CAPTCHA_OR_FORBIDDEN",
    "PROTOCOL_CHANGED",
    "INVALID_PDF",
    "NETWORK_ERROR",
]

DEFAULT_LOCAL_FALLBACK_HINT = (
    "请先在浏览器打开官方预览链接完成登录与教材查看/下载，或改用本地 PDF 导入通道（上传或目录扫描）入库。"
)

_SENSITIVE_QUERY_KEYS: frozenset[str] = frozenset(
    {"cookie", "x_nd_auth", "access_token", "mac_key", "token", "auth", "key"}
)
_HEADER_SECRET_RE = re.compile(
    r"(?i)((?:Cookie|X-ND-AUTH|Authorization)\s*[:=]\s*)([^\r\n;]+(?:;[^\r\n]+)?)"
)
_MAC_PARAM_RE = re.compile(r'(?i)(MAC\s+id=")([^"]*)(",nonce="[^"]*",mac=")([^"]*)(")')
_UNSAFE_FILENAME_RE = re.compile(r"[^\w\u4e00-\u9fff.-]+")

# 学科常见别名标准化映射
_SUBJECT_ALIASES: dict[str, str] = {
    "生物学": "生物",
    "道法": "道德与法治",
    "思政": "思想政治",
    "政治": "思想政治",
}

# 中文年级与数字年级双向标准化映射
_CHINESE_GRADE_TO_NUM: dict[str, str] = {
    "一年级": "1",
    "二年级": "2",
    "三年级": "3",
    "四年级": "4",
    "五年级": "5",
    "六年级": "6",
    "七年级": "7",
    "八年级": "8",
    "九年级": "9",
    "初一": "7",
    "初二": "8",
    "初三": "9",
}


class SourceAccessError(RuntimeError):
    """教材获取通道标准化异常，承载错误码、官方预览指引与本地导入降级提示。"""

    def __init__(
        self,
        code: SourceErrorCode,
        message: str,
        preview_url: str | None = None,
        fallback_hint: str = "",
    ) -> None:
        super().__init__(message)
        self.code: SourceErrorCode = code
        self.message: str = message
        self.preview_url: str | None = preview_url
        self.fallback_hint: str = fallback_hint


def sanitize_url(url: str) -> str:
    """对 URL 查询参数中可能携带的敏感凭据键执行脱敏掩码。"""
    if not url or "?" not in url:
        return url
    try:
        parts = urlsplit(url)
        pairs = parse_qsl(parts.query, keep_blank_values=True)
        masked_pairs = [
            (
                key,
                SecretsStore.mask_secret(val) if key.lower() in _SENSITIVE_QUERY_KEYS and val else val,
            )
            for key, val in pairs
        ]
        return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(masked_pairs), parts.fragment))
    except Exception:
        return url


def sanitize_secret_text(text: str, *secrets: str) -> str:
    """对错误文本或响应摘要中的 Cookie、Token、MAC 签名及密钥明文执行全面掩码脱敏。"""
    if not text:
        return ""
    sanitized = text
    unique_secrets = sorted(
        {s.strip() for s in secrets if s and s.strip()},
        key=len,
        reverse=True,
    )
    for secret in unique_secrets:
        masked = SecretsStore.mask_secret(secret)
        if len(secret) >= 4:
            sanitized = sanitized.replace(secret, masked)

    def _mask_mac(match: re.Match[str]) -> str:
        return (
            f"{match.group(1)}{SecretsStore.mask_secret(match.group(2))}"
            f"{match.group(3)}{SecretsStore.mask_secret(match.group(4))}{match.group(5)}"
        )

    sanitized = _MAC_PARAM_RE.sub(_mask_mac, sanitized)

    def _mask_header_line(match: re.Match[str]) -> str:
        return f"{match.group(1)}{SecretsStore.mask_secret(match.group(2).strip())}"

    return _HEADER_SECRET_RE.sub(_mask_header_line, sanitized)


def is_loopback_endpoint(url: str) -> bool:
    """判断目标 URL 是否为本机回环地址，以便绕开系统代理直接访问。"""
    try:
        host = (urlsplit(url).hostname or "").strip().lower()
    except Exception:
        return False
    return host in {"127.0.0.1", "localhost", "::1"}


def normalize_subject(raw_subject: str | None) -> str:
    """将学科名称规范化，兼容“生物学/生物”“道法/道德与法治”等常见别名。"""
    cleaned = (raw_subject or "").strip()
    return _SUBJECT_ALIASES.get(cleaned, cleaned)


def normalize_grade(raw_grade: str | None) -> str:
    """将年级表述规范化为统一比对键（例如“三年级”与“3”统一归一化为“3”）。"""
    cleaned = (raw_grade or "").strip()
    if not cleaned:
        return ""
    if cleaned in _CHINESE_GRADE_TO_NUM:
        return _CHINESE_GRADE_TO_NUM[cleaned]
    if cleaned.endswith("年级") and cleaned[:-2].isdigit():
        return cleaned[:-2]
    return cleaned


def validate_pdf_bytes(
    content: bytes,
    *,
    preview_url: str | None = None,
    fallback_hint: str = "",
) -> int:
    """校验 PDF 魔数 `%PDF-` 与 PyMuPDF 可读性，返回总页数；失败抛出 SourceAccessError(INVALID_PDF)。"""
    if not content:
        raise SourceAccessError(
            code="INVALID_PDF",
            message="PDF 文件字节流为空，无法解析入库。",
            preview_url=preview_url,
            fallback_hint=fallback_hint,
        )

    header_probe = content[:1024]
    stripped_head = header_probe.lstrip(b"\xef\xbb\xbf\r\n\t ")
    if not stripped_head.startswith(b"%PDF-") and b"%PDF-" not in header_probe:
        raise SourceAccessError(
            code="INVALID_PDF",
            message="文件内容缺少有效的 %PDF- 文件头标识，不是合法的 PDF 文档。",
            preview_url=preview_url,
            fallback_hint=fallback_hint,
        )

    try:
        with pymupdf.open(stream=content, filetype="pdf") as doc:
            if not doc.is_pdf:
                raise SourceAccessError(
                    code="INVALID_PDF",
                    message="文件内容未能被识别为有效 PDF 文档结构。",
                    preview_url=preview_url,
                    fallback_hint=fallback_hint,
                )
            if doc.needs_pass:
                raise SourceAccessError(
                    code="INVALID_PDF",
                    message="PDF 文档受密码加密保护，请先解除密码后再导入。",
                    preview_url=preview_url,
                    fallback_hint=fallback_hint,
                )
            page_count = int(doc.page_count)
            if page_count <= 0:
                raise SourceAccessError(
                    code="INVALID_PDF",
                    message="PDF 文档页数为 0，无法入库。",
                    preview_url=preview_url,
                    fallback_hint=fallback_hint,
                )
            # 抽样读取首页，确保页面交叉引用树完整可用
            doc.load_page(0)
            return page_count
    except SourceAccessError:
        raise
    except Exception as exc:
        raise SourceAccessError(
            code="INVALID_PDF",
            message=f"PDF 文件结构损坏或无法通过 PyMuPDF 解析: {exc}",
            preview_url=preview_url,
            fallback_hint=fallback_hint,
        ) from exc


def _sanitize_pdf_stem(filename: str) -> str:
    """将原始文件名清洗为安全的磁盘文件名主干，消除路径穿越与非法字符。"""
    base_name = Path((filename or "").replace("\\", "/")).name
    stem = Path(base_name).stem.strip()
    cleaned = _UNSAFE_FILENAME_RE.sub("_", stem).strip("._-")
    if not cleaned:
        return "textbook"
    return cleaned[:60]


def _write_bytes_atomic(target_path: Path, content: bytes) -> None:
    """通过同目录临时文件 + fsync + os.replace 原子写入 PDF 字节到磁盘。"""
    target_path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=".pdf_",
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


def _row_to_textbook_dict(row: sqlite3.Row, *, deduplicated: bool) -> dict[str, Any]:
    """将 textbooks 数据库查询行转换为统一业务字典。"""
    return {
        "id": str(row["id"]),
        "title": str(row["title"]),
        "stage": str(row["stage"]),
        "grade": str(row["grade"]),
        "term": str(row["term"]),
        "subject": str(row["subject"]),
        "publisher_version": str(row["publisher_version"]),
        "edition_year": str(row["edition_year"]),
        "source_type": str(row["source_type"]),
        "zxx_content_id": str(row["zxx_content_id"]) if row["zxx_content_id"] is not None else None,
        "file_path": str(row["file_path"]),
        "sha256": str(row["sha256"]),
        "page_count": int(row["page_count"]),
        "toc_status": str(row["toc_status"]),
        "created_at": str(row["created_at"]),
        "deduplicated": deduplicated,
    }


def ingest_pdf_bytes(
    *,
    settings: AppSettings,
    db: DatabaseManager,
    filename: str,
    content: bytes,
    source_type: Literal["zxx", "local"],
    metadata: dict[str, Any] | None = None,
    zxx_content_id: str | None = None,
    preview_url: str | None = None,
    fallback_hint: str = "",
    config_path: Path | str | None = None,
) -> dict[str, Any]:
    """校验 PDF 合法性、执行 SHA-256 去重、原子落盘至 data_dir/textbooks 并写入 textbooks 表。"""
    page_count = validate_pdf_bytes(
        content,
        preview_url=preview_url,
        fallback_hint=fallback_hint,
    )
    sha256 = hashlib.sha256(content).hexdigest()

    db.run_migrations()

    # 先按 SHA-256 查重；若已存在则不落盘重复副本
    with db.connect() as conn:
        existing = conn.execute(
            "SELECT * FROM textbooks WHERE sha256 = ?",
            (sha256,),
        ).fetchone()
    if existing is not None:
        existing_path = Path(str(existing["file_path"]))
        if not existing_path.is_file():
            _write_bytes_atomic(existing_path, content)
        return _row_to_textbook_dict(existing, deduplicated=True)

    meta = metadata or {}
    safe_stem = _sanitize_pdf_stem(filename)
    title = str(meta.get("title") or "").strip() or Path((filename or "").replace("\\", "/")).stem.strip() or safe_stem
    stage = str(meta.get("stage") or "").strip()
    grade = str(meta.get("grade") or "").strip()
    term = str(meta.get("term") or "").strip()
    subject = str(meta.get("subject") or "").strip()
    publisher_version = str(meta.get("publisher_version") or "").strip()
    edition_year = str(meta.get("edition_year") or "").strip()

    textbooks_dir = (
        resolve_config_relative_path(settings.paths.data_dir, config_path, must_exist=False)
        / "textbooks"
    )
    textbooks_dir.mkdir(parents=True, exist_ok=True)
    target_path = (textbooks_dir / f"{sha256[:16]}_{safe_stem}.pdf").resolve()
    if target_path.parent != textbooks_dir.resolve():
        raise ValueError("非法的目标教材存储路径")

    _write_bytes_atomic(target_path, content)
    textbook_id = uuid.uuid4().hex

    try:
        with db.connect() as conn:
            conn.execute(
                """
                INSERT INTO textbooks (
                    id, title, stage, grade, term, subject, publisher_version, edition_year,
                    source_type, zxx_content_id, file_path, sha256, page_count, toc_status
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending')
                """,
                (
                    textbook_id,
                    title,
                    stage,
                    grade,
                    term,
                    subject,
                    publisher_version,
                    edition_year,
                    source_type,
                    zxx_content_id,
                    str(target_path),
                    sha256,
                    page_count,
                ),
            )
            inserted = conn.execute(
                "SELECT * FROM textbooks WHERE id = ?",
                (textbook_id,),
            ).fetchone()
    except sqlite3.IntegrityError:
        # 并发写入相同 SHA-256 时回查已有记录并清理冗余新建文件
        with db.connect() as conn:
            existing_concurrent = conn.execute(
                "SELECT * FROM textbooks WHERE sha256 = ?",
                (sha256,),
            ).fetchone()
        if existing_concurrent is not None:
            if str(existing_concurrent["file_path"]) != str(target_path) and target_path.exists():
                target_path.unlink(missing_ok=True)
            return _row_to_textbook_dict(existing_concurrent, deduplicated=True)
        raise

    assert inserted is not None
    return _row_to_textbook_dict(inserted, deduplicated=False)
