"""LearnEasy v2 离线 KaTeX A4 PDF 导出与印刷 HTML 渲染服务（涵盖讲义、难点、试卷与错题巩固卷）。"""

from __future__ import annotations

import re
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from jinja2 import Environment, FileSystemLoader, select_autoescape

from app.core.config import ConfigLoader
from app.infra.chrome_pdf import (
    PdfRenderError,
    detect_chrome_binary,
    is_electron_print_bridge_available,
    render_html_to_a4_pdf,
)
from app.infra.latex_renderer import parse_mermaid_tree, render_markdown_for_html
from app.infra.qr_generator import build_offline_answer_text, generate_qr_svg
from app.infra.svg_sanitizer import safe_sanitize_svg
from app.services.exam_service import _fmt_score, build_exam_sections

_TEMPLATES_DIR = Path(__file__).resolve().parent.parent / "templates"


@dataclass(slots=True)
class ExportedPdf:
    file_path: Path
    download_name: str


def _safe_filename(raw: str) -> str:
    cleaned = re.sub(r"[^\w\u4e00-\u9fff\-]+", "_", (raw or "").strip()).strip("_")
    return (cleaned or "learneasy_export")[:70]


def _safe_svg_inline(raw: str) -> str:
    return safe_sanitize_svg(raw)


class ExportService:
    """使用离线 KaTeX + 本机无头 Chrome 将四类学习产物渲染为高清 A4 印刷 PDF。"""

    def __init__(self, config_loader: ConfigLoader) -> None:
        self._config_loader = config_loader
        self._jinja = Environment(
            loader=FileSystemLoader(str(_TEMPLATES_DIR)),
            autoescape=select_autoescape(enabled_extensions=("html", "xml"), default=True),
        )

    def _render_pdf(self, template_name: str, context: dict[str, Any], filename_stem: str) -> ExportedPdf:
        settings = self._config_loader.load()
        use_electron_bridge = is_electron_print_bridge_available()
        chrome_bin = "" if use_electron_bridge else (detect_chrome_binary(settings.tools.chrome_bin) or "")
        if not use_electron_bridge and not chrome_bin:
            raise PdfRenderError("未检测到本机 google-chrome / chromium，无法生成离线 PDF（可直接用浏览器打印）")

        katex_dir = self._config_loader.resolve_path(settings.paths.katex_dir)
        export_dir = self._config_loader.resolve_path(settings.paths.exports_dir)
        export_dir.mkdir(parents=True, exist_ok=True)
        print_css = (_TEMPLATES_DIR / "print_base.css").read_text(encoding="utf-8")

        template = self._jinja.get_template(template_name)
        html_str = template.render(
            **context,
            katex_base_uri=katex_dir.resolve().as_uri().rstrip("/"),
            print_css=print_css,
        )
        safe_stem = _safe_filename(filename_stem)
        out_path = (export_dir / f"{safe_stem}_{uuid.uuid4().hex[:8]}.pdf").resolve()
        render_html_to_a4_pdf(
            chrome_bin=chrome_bin,
            html_content=html_str,
            output_pdf_path=out_path,
            timeout_seconds=settings.tools.chrome_timeout_seconds,
        )
        return ExportedPdf(file_path=out_path, download_name=f"{safe_stem}.pdf")

    def _resolve_upload_uri(self, rel_url: str) -> str:
        if not rel_url or not rel_url.startswith("/uploads/"):
            return ""
        settings = self._config_loader.load()
        uploads_dir = self._config_loader.resolve_path(settings.paths.uploads_dir)
        rel_sub = rel_url[len("/uploads/"):].lstrip("/")
        candidate = (uploads_dir / rel_sub).resolve()
        if candidate.is_file() and candidate.is_relative_to(uploads_dir.resolve()):
            return candidate.as_uri()
        return ""

    def export_knowledge_pdf(self, guide: dict[str, Any], book_title: str = "") -> ExportedPdf:
        ctx = {
            "title": guide["title"],
            "book_title": book_title,
            "summary_html": render_markdown_for_html(guide.get("summary_md") or ""),
            "concepts": [
                {
                    "title": c.get("title", ""),
                    "importance": c.get("importance", "core"),
                    "detail_html": render_markdown_for_html(c.get("detail_md") or ""),
                    "svg_content": _safe_svg_inline(c.get("svg_content") or ""),
                }
                for c in (guide.get("concepts") or [])
            ],
            "formulas": [
                {
                    "name": f.get("name", ""),
                    "formula_html": render_markdown_for_html(f.get("formula_md") or ""),
                    "usage_html": render_markdown_for_html(f.get("usage_md") or ""),
                }
                for f in (guide.get("formulas") or [])
            ],
            "mindmap_tree": parse_mermaid_tree(guide.get("mindmap_mermaid") or ""),
            "pitfalls": [
                {
                    "title": p.get("title", ""),
                    "wrong_html": render_markdown_for_html(p.get("wrong_md") or ""),
                    "right_html": render_markdown_for_html(p.get("right_md") or ""),
                }
                for p in (guide.get("pitfalls") or [])
            ],
            "examples": [
                {
                    "title": e.get("title", ""),
                    "problem_html": render_markdown_for_html(e.get("problem_md") or ""),
                    "svg_content": _safe_svg_inline(e.get("svg_content") or ""),
                    "solution_html": render_markdown_for_html(e.get("solution_md") or ""),
                    "takeaway_html": render_markdown_for_html(e.get("takeaway_md") or ""),
                }
                for e in (guide.get("examples") or [])
            ],
        }
        return self._render_pdf("knowledge_a4.html", ctx, guide["title"])

    def export_breakthrough_pdf(self, guide: dict[str, Any], book_title: str = "") -> ExportedPdf:
        ctx = {
            "title": guide["title"],
            "book_title": book_title,
            "targeted_weak_points": bool(guide.get("targeted_weak_points")),
            "models": [
                {
                    "title": m.get("title", ""),
                    "difficulty": m.get("difficulty", "medium"),
                    "knowledge_point": m.get("knowledge_point", ""),
                    "pattern_html": render_markdown_for_html(m.get("pattern_md") or ""),
                    "key_idea_html": render_markdown_for_html(m.get("key_idea_md") or ""),
                    "svg_content": _safe_svg_inline(m.get("svg_content") or ""),
                }
                for m in (guide.get("models") or [])
            ],
            "methods": [
                {
                    "title": m.get("title", ""),
                    "steps_html": render_markdown_for_html(m.get("steps_md") or ""),
                    "applicable_html": render_markdown_for_html(m.get("applicable_md") or ""),
                }
                for m in (guide.get("methods") or [])
            ],
            "traps": [
                {
                    "title": t.get("title", ""),
                    "trap_html": render_markdown_for_html(t.get("trap_md") or ""),
                    "avoid_html": render_markdown_for_html(t.get("avoid_md") or ""),
                }
                for t in (guide.get("traps") or [])
            ],
            "multi_solutions": [
                {
                    "title": ms.get("title", ""),
                    "problem_html": render_markdown_for_html(ms.get("problem_md") or ""),
                    "svg_content": _safe_svg_inline(ms.get("svg_content") or ""),
                    "solutions": [
                        {
                            "method_name": s.get("method_name", ""),
                            "solution_html": render_markdown_for_html(s.get("solution_md") or ""),
                        }
                        for s in (ms.get("solutions") or [])
                    ],
                }
                for ms in (guide.get("multi_solutions") or [])
            ],
            "practices": [
                {
                    "idx": idx,
                    "difficulty": p.get("difficulty", "medium"),
                    "knowledge_point": p.get("knowledge_point", ""),
                    "stem_html": render_markdown_for_html(p.get("stem_md") or ""),
                    "options_html": [render_markdown_for_html(o) for o in (p.get("options") or [])],
                    "answer_html": render_markdown_for_html(p.get("answer_md") or ""),
                    "analysis_html": render_markdown_for_html(p.get("analysis_md") or ""),
                    "svg_content": _safe_svg_inline(p.get("svg_content") or ""),
                }
                for idx, p in enumerate(guide.get("practices") or [], start=1)
            ],
        }
        return self._render_pdf("breakthrough_a4.html", ctx, guide["title"])

    def export_exam_pdf(
        self,
        exam: dict[str, Any],
        *,
        variant: str = "student",
        qr_bundle: dict[str, Any] | None = None,
    ) -> ExportedPdf:
        is_answer = variant == "answer"
        raw_sections = exam.get("sections") or build_exam_sections(exam.get("questions") or [])
        sections: list[dict[str, Any]] = []
        for raw_sec in raw_sections:
            sec_qs: list[dict[str, Any]] = []
            for q in raw_sec.get("questions") or []:
                q_type = str(q.get("question_type") or "")
                blank_lines = (
                    0
                    if (q.get("options") or is_answer)
                    else (6 if any(k in q_type for k in ("short", "calc", "solve", "free", "essay", "exp", "draw")) else 3)
                )
                sec_qs.append(
                    {
                        "question_no": q.get("question_no"),
                        "score": _fmt_score(float(q.get("score") or 0.0)),
                        "knowledge_point": q.get("knowledge_point", ""),
                        "stem_html": render_markdown_for_html(q.get("stem_md") or ""),
                        "options_html": [render_markdown_for_html(o) for o in (q.get("options") or [])],
                        "answer_html": render_markdown_for_html(q.get("answer_md") or ""),
                        "analysis_html": render_markdown_for_html(q.get("analysis_md") or ""),
                        "svg_content": _safe_svg_inline(q.get("svg_content") or ""),
                        "image_uri": self._resolve_upload_uri(q.get("image_path") or ""),
                        "blank_lines": blank_lines,
                    }
                )
            sections.append({"title": raw_sec.get("title") or "一、综合题", "questions": sec_qs})

        qr = qr_bundle or exam.get("qr") or {}
        suffix = "完整答案解析卷" if is_answer else "学生测试卷"
        ctx = {
            "title": exam["title"],
            "is_answer": is_answer,
            "total_score": _fmt_score(float(exam.get("total_score", 100))),
            "duration_minutes": exam.get("duration_minutes", 60),
            "sections": sections,
            "qr": qr,
        }
        return self._render_pdf("exam_a4.html", ctx, f"{exam['title']}_{suffix}")

    def export_mistakes_sheet_pdf(
        self,
        *,
        title: str,
        mistakes: list[dict[str, Any]],
        include_answers: bool = False,
    ) -> ExportedPdf:
        """导出「错题巩固卷」A4 PDF（支持附带离线简明答案二维码）。"""
        offline_text = build_offline_answer_text(title, mistakes)
        qr_svg = generate_qr_svg(offline_text, scale=3)
        items: list[dict[str, Any]] = []
        for idx, m in enumerate(mistakes, start=1):
            items.append(
                {
                    "idx": idx,
                    "knowledge_point": m.get("knowledge_point", ""),
                    "error_reason": m.get("error_reason", ""),
                    "stem_html": render_markdown_for_html(m.get("stem_md") or ""),
                    "options_html": [render_markdown_for_html(o) for o in (m.get("options") or [])],
                    "answer_html": render_markdown_for_html(m.get("correct_answer_md") or ""),
                    "analysis_html": render_markdown_for_html(m.get("analysis_md") or ""),
                    "svg_content": _safe_svg_inline(m.get("svg_content") or ""),
                    "image_uri": self._resolve_upload_uri(m.get("image_path") or ""),
                }
            )
        ctx = {
            "title": title,
            "include_answers": include_answers,
            "items": items,
            "offline_qr_svg": qr_svg,
        }
        suffix = "含解析" if include_answers else "巩固练习"
        return self._render_pdf("mistakes_a4.html", ctx, f"{title}_{suffix}")
