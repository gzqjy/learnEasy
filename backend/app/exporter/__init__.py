"""三格式高保真导出引擎（Markdown / Pandoc 原生 OMML Word / Chrome 离线 KaTeX A4 PDF）。"""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any

from app.config.loader import ConfigLoader
from app.db.connection import DatabaseManager
from app.exporter.docx_exporter import (
    export_exam_docx,
    export_knowledge_docx,
    export_topic_review_docx,
)
from app.exporter.latex_utils import normalize_and_validate_latex
from app.exporter.markdown_exporter import (
    VALID_EXPORT_FORMATS,
    ExamLayout,
    ExamVariant,
    ExportArtifact,
    ExporterError,
    ExportFormat,
    export_exam_markdown,
    export_knowledge_markdown,
    export_topic_review_markdown,
    require_katex_asset_dir,
    resolve_config_relative_path,
    validate_exam_export_options,
)
from app.exporter.pdf_exporter import (
    PdfExporter,
    export_exam_pdf,
    export_knowledge_pdf,
    export_topic_review_pdf,
)
from app.exporter.reference_generator import ensure_reference_docx


def _probe_binary_version(
    bin_path: str | None,
    *,
    timeout_seconds: int | None,
) -> str | None:
    """探测外部可执行文件的第一行版本输出，探测失败安全返回 None。"""
    if not bin_path:
        return None
    try:
        proc = subprocess.run(
            [bin_path, "--version"],
            capture_output=True,
            text=True,
            check=False,
            timeout=timeout_seconds,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    output = (proc.stdout or proc.stderr or "").strip()
    if not output:
        return None
    return output.splitlines()[0].strip()


class DocumentExporter:
    """统一封装试卷（学生/教师双版本）与知识点六大板块讲义的三格式导出门面。"""

    def __init__(self, config_loader: ConfigLoader, db: DatabaseManager) -> None:
        self._config_loader = config_loader
        self._db = db

    def check_toolchain(self) -> dict[str, Any]:
        """检测本机 Pandoc、Google Chrome 及离线 KaTeX 资源包的可用性与版本信息。"""
        settings = self._config_loader.load()
        probe_timeout = settings.export.chrome_timeout_seconds

        pandoc_path = ConfigLoader.resolve_tool_binary(
            settings.tools.pandoc_bin, ["pandoc"]
        )
        pandoc_version = _probe_binary_version(pandoc_path, timeout_seconds=probe_timeout)

        chrome_path = ConfigLoader.resolve_tool_binary(
            settings.tools.chrome_bin,
            ["google-chrome", "google-chrome-stable", "chromium", "chromium-browser"],
        )
        chrome_version = _probe_binary_version(chrome_path, timeout_seconds=probe_timeout)

        katex_available = False
        katex_path_str: str | None = None
        raw_katex = (settings.export.katex_asset_dir or "").strip()
        if raw_katex:
            candidate_katex = resolve_config_relative_path(
                raw_katex, self._config_loader.config_path, must_exist=True
            )
            katex_path_str = str(candidate_katex)
            try:
                verified = require_katex_asset_dir(settings, self._config_loader.config_path)
                katex_available = True
                katex_path_str = str(verified)
            except ExporterError:
                katex_available = False

        return {
            "pandoc": {
                "available": bool(pandoc_path and pandoc_version),
                "path": pandoc_path,
                "version": pandoc_version,
            },
            "chrome": {
                "available": bool(chrome_path and chrome_version),
                "path": chrome_path,
                "version": chrome_version,
            },
            "katex": {
                "available": katex_available,
                "path": katex_path_str,
            },
        }

    def export_exam(
        self,
        exam_id: str,
        fmt: ExportFormat,
        variant: ExamVariant,
        *,
        layout: ExamLayout = "a4",
    ) -> ExportArtifact:
        """按指定格式（pdf/docx/md）、版本（student/teacher/answer_sheet）与版式（a4/a3_double）导出试卷文档。"""
        clean_fmt, clean_variant, clean_layout = validate_exam_export_options(
            fmt, variant, layout
        )

        if clean_fmt == "md":
            return export_exam_markdown(
                self._config_loader, self._db, exam_id, clean_variant  # type: ignore[arg-type]
            )
        if clean_fmt == "docx":
            return export_exam_docx(self._config_loader, self._db, exam_id, clean_variant)
        return export_exam_pdf(
            self._config_loader,
            self._db,
            exam_id,
            clean_variant,
            layout=clean_layout,  # type: ignore[arg-type]
        )

    def export_knowledge(
        self,
        guide_id: str,
        fmt: ExportFormat,
    ) -> ExportArtifact:
        """按指定格式（pdf/docx/md）导出六大板块知识点与重难点讲义。"""
        clean_fmt = (fmt or "").strip().lower()
        if clean_fmt not in VALID_EXPORT_FORMATS:
            raise ExporterError(
                f"不支持的导出格式 '{fmt}'，仅支持 pdf、docx 或 md"
            )

        if clean_fmt == "md":
            return export_knowledge_markdown(self._config_loader, self._db, guide_id)
        if clean_fmt == "docx":
            return export_knowledge_docx(self._config_loader, self._db, guide_id)
        return export_knowledge_pdf(self._config_loader, self._db, guide_id)

    def export_topic_review(
        self,
        review_id: str,
        fmt: ExportFormat,
    ) -> ExportArtifact:
        """按指定格式（pdf/docx/md）导出跨单元/跨册总复习专题讲义。"""
        clean_fmt = (fmt or "").strip().lower()
        if clean_fmt not in VALID_EXPORT_FORMATS:
            raise ExporterError(
                f"不支持的导出格式 '{fmt}'，仅支持 pdf、docx 或 md"
            )

        if clean_fmt == "md":
            return export_topic_review_markdown(self._config_loader, self._db, review_id)
        if clean_fmt == "docx":
            return export_topic_review_docx(self._config_loader, self._db, review_id)
        return export_topic_review_pdf(self._config_loader, self._db, review_id)


__all__ = [
    "DocumentExporter",
    "ExamLayout",
    "ExamVariant",
    "ExportArtifact",
    "ExportFormat",
    "ExporterError",
    "PdfExporter",
    "ensure_reference_docx",
    "normalize_and_validate_latex",
]
