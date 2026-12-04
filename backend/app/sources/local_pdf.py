"""本地 PDF 通道适配器：单文件上传校验入库与本地配置目录批量扫描导入。"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from app.config.loader import ConfigLoader, resolve_config_relative_path
from app.db.connection import DatabaseManager
from app.sources.base import SourceAccessError, ingest_pdf_bytes


class LocalPdfSource:
    """负责本地上传 PDF 与扫描指定目录下 PDF 文件的校验、SHA-256 去重及入库管理。"""

    def __init__(self, config_loader: ConfigLoader, db: DatabaseManager) -> None:
        self._config_loader = config_loader
        self._db = db

    def import_uploaded_pdf(
        self,
        filename: str,
        content: bytes,
        metadata: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """校验上传的 PDF 字节流，执行 SHA-256 去重落盘并写入 textbooks 表。"""
        settings = self._config_loader.load()
        return ingest_pdf_bytes(
            settings=settings,
            db=self._db,
            filename=filename,
            content=content,
            source_type="local",
            metadata=metadata,
            zxx_content_id=None,
            fallback_hint="请检查文件是否为未加密、未损坏的标准 PDF 文档后重新上传。",
            config_path=self._config_loader.config_path,
        )

    def scan_local_directory(
        self,
        directory: Path | str | None = None,
        *,
        default_metadata: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """扫描指定目录或配置的 settings.paths.local_import_dir 下全部 PDF 文件并自动入库。"""
        settings = self._config_loader.load()
        target_dir = (
            Path(directory)
            if directory is not None
            else resolve_config_relative_path(
                settings.paths.local_import_dir,
                self._config_loader.config_path,
                must_exist=False,
            )
        )

        if target_dir.exists() and not target_dir.is_dir():
            raise ValueError(f"指定的本地扫描路径不是目录: {target_dir}")

        imported: list[dict[str, Any]] = []
        skipped_duplicates: list[dict[str, Any]] = []
        failed: list[dict[str, Any]] = []

        if not target_dir.exists():
            return {
                "directory": str(target_dir),
                "imported": imported,
                "skipped_duplicates": skipped_duplicates,
                "failed": failed,
                "imported_count": 0,
                "skipped_count": 0,
                "failed_count": 0,
                "total_scanned": 0,
            }

        pdf_files = sorted(
            (
                path
                for path in target_dir.rglob("*")
                if path.is_file() and path.suffix.lower() == ".pdf"
            ),
            key=lambda p: str(p),
        )

        base_meta = dict(default_metadata or {})
        for pdf_path in pdf_files:
            try:
                raw_bytes = pdf_path.read_bytes()
                file_meta = {**base_meta}
                file_meta.setdefault("title", pdf_path.stem)
                record = ingest_pdf_bytes(
                    settings=settings,
                    db=self._db,
                    filename=pdf_path.name,
                    content=raw_bytes,
                    source_type="local",
                    metadata=file_meta,
                    zxx_content_id=None,
                    fallback_hint="请确认该本地 PDF 文件完整未损坏后重试。",
                    config_path=self._config_loader.config_path,
                )
                if record["deduplicated"]:
                    skipped_duplicates.append(
                        {
                            "filename": pdf_path.name,
                            "path": str(pdf_path),
                            "textbook_id": record["id"],
                            "sha256": record["sha256"],
                        }
                    )
                else:
                    imported.append(record)
            except SourceAccessError as exc:
                failed.append(
                    {
                        "filename": pdf_path.name,
                        "path": str(pdf_path),
                        "code": exc.code,
                        "error": exc.message,
                    }
                )
            except OSError as exc:
                failed.append(
                    {
                        "filename": pdf_path.name,
                        "path": str(pdf_path),
                        "code": "IO_ERROR",
                        "error": f"读取本地 PDF 文件失败: {exc}",
                    }
                )

        return {
            "directory": str(target_dir),
            "imported": imported,
            "skipped_duplicates": skipped_duplicates,
            "failed": failed,
            "imported_count": len(imported),
            "skipped_count": len(skipped_duplicates),
            "failed_count": len(failed),
            "total_scanned": len(pdf_files),
        }
