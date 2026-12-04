"""基于 Jinja2 离线 KaTeX HTML 与本机 Google Chrome 无头打印的印刷级 A4 PDF 导出器。"""

from __future__ import annotations

import subprocess
import tempfile
import uuid
from pathlib import Path
from typing import Any

from jinja2 import Environment, FileSystemLoader, select_autoescape

from app.config.loader import ConfigLoader
from app.db.connection import DatabaseManager
from app.exporter.latex_utils import parse_mermaid_tree, render_markdown_for_html
from app.exporter.markdown_exporter import (
    KNOWLEDGE_STRUCTURED_FIELD_LABELS,
    ExportArtifact,
    ExporterError,
    build_exam_export_data,
    build_knowledge_export_data,
    require_blank_lines_essay,
    require_blank_lines_short_answer,
    require_chrome_timeout_seconds,
    require_export_dir,
    require_katex_asset_dir,
    resolve_question_blank_lines,
    sanitize_filename_stem,
)

_PDF_MEDIA_TYPE = "application/pdf"
_CHROME_CANDIDATES = [
    "google-chrome",
    "google-chrome-stable",
    "chromium",
    "chromium-browser",
]
_TEMPLATES_DIR = Path(__file__).resolve().parent / "templates"


def _create_jinja_env() -> Environment:
    """构建启用自动 HTML 转义的 Jinja2 模板环境。"""
    return Environment(
        loader=FileSystemLoader(str(_TEMPLATES_DIR)),
        autoescape=select_autoescape(enabled_extensions=("html", "xml"), default=True),
    )


def _prepare_html_figures(raw_figures: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """为 HTML 印刷模板转换配图模型（SVG 直接内联，位图生成 file:// 本地 URI）。"""
    prepared: list[dict[str, Any]] = []
    for fig in raw_figures:
        if fig["source_type"] == "svg":
            prepared.append(
                {
                    "source_type": "svg",
                    "svg_content": fig["svg_content"],
                    "file_uri": "",
                    "caption": fig["caption"],
                    "width_percent": fig["width_percent"],
                }
            )
        else:
            prepared.append(
                {
                    "source_type": fig["source_type"],
                    "svg_content": "",
                    "file_uri": Path(fig["file_path"]).resolve().as_uri(),
                    "caption": fig["caption"],
                    "width_percent": fig["width_percent"],
                }
            )
    return prepared


def _prepare_question_html_context(
    q: dict[str, Any],
    *,
    is_teacher: bool,
    blank_lines: int,
) -> dict[str, Any]:
    """将安全剥离后的单题结构渲染为可直接供 Jinja2 模板使用的 HTML 字段集合。"""
    return {
        "question_no": q["question_no"],
        "score_text": q["score_text"],
        "difficulty_label": q["difficulty_label"],
        "stem_html": render_markdown_for_html(q["stem_md"]),
        "options_html": [render_markdown_for_html(opt) for opt in q["options"]],
        "figures": _prepare_html_figures(q["figure_assets"]),
        "figure_status": q["figure_status"],
        "figure_hint": q["figure_hint"] if is_teacher else "",
        "blank_lines": 0 if is_teacher else blank_lines,
        # 学生卷严格置空答案/解析/评分点（Review Focus #3 双重保障）
        "answer_html": render_markdown_for_html(q["answer_md"]) if is_teacher else "",
        "analysis_html": render_markdown_for_html(q["analysis_md"]) if is_teacher else "",
        "scoring_rubric_html": render_markdown_for_html(q["scoring_rubric_md"]) if is_teacher else "",
        "knowledge_tags": list(q["knowledge_tags"]) if is_teacher else [],
    }


def _prepare_exam_html_context(
    exam_data: dict[str, Any],
    *,
    short_answer_lines: int,
    essay_lines: int,
) -> dict[str, Any]:
    """组装 A4 试卷打印 HTML 模板渲染上下文。"""
    is_teacher = bool(exam_data["is_teacher"])
    rendered_sections: list[dict[str, Any]] = []

    for sec in exam_data["sections"]:
        rendered_items: list[dict[str, Any]] = []
        for item in sec["items"]:
            if item["kind"] == "question":
                q = item["question"]
                blanks = (
                    0
                    if is_teacher
                    else resolve_question_blank_lines(
                        q["question_type"],
                        short_answer_lines=short_answer_lines,
                        essay_lines=essay_lines,
                    )
                )
                rendered_items.append(
                    {
                        "kind": "question",
                        "question": _prepare_question_html_context(
                            q, is_teacher=is_teacher, blank_lines=blanks
                        ),
                    }
                )
            else:
                grp = item["group"]
                rendered_subqs = []
                for sub_q in item["questions"]:
                    sub_blanks = (
                        0
                        if is_teacher
                        else resolve_question_blank_lines(
                            sub_q["question_type"],
                            short_answer_lines=short_answer_lines,
                            essay_lines=essay_lines,
                        )
                    )
                    rendered_subqs.append(
                        _prepare_question_html_context(
                            sub_q, is_teacher=is_teacher, blank_lines=sub_blanks
                        )
                    )
                rendered_items.append(
                    {
                        "kind": "group",
                        "group": {
                            "title": grp["title"],
                            "material_html": render_markdown_for_html(grp["material_md"]),
                            "figures": _prepare_html_figures(grp["figure_assets"]),
                            "listening_script_html": (
                                render_markdown_for_html(grp["listening_script_md"])
                                if is_teacher and grp["listening_script_md"]
                                else ""
                            ),
                        },
                        "questions": rendered_subqs,
                    }
                )

        rendered_sections.append(
            {
                "numeral": sec["numeral"],
                "section_title": sec["section_title"],
                "section_total_score_text": sec["section_total_score_text"],
                "instructions_html": render_markdown_for_html(sec["instructions"]),
                "items": rendered_items,
            }
        )

    return {
        "title": exam_data["title"],
        "stage_label": exam_data["stage_label"],
        "grade": exam_data["grade"],
        "subject": exam_data["subject"],
        "exam_type_label": exam_data["exam_type_label"],
        "total_score_text": exam_data["total_score_text"],
        "duration_minutes": exam_data["duration_minutes"],
        "variant_label": exam_data["variant_label"],
        "is_teacher": is_teacher,
        "spec_table": list(exam_data["spec_table"]) if is_teacher else [],
        "sections": rendered_sections,
    }


def _prepare_structured_cards(items: list[dict[str, Any]], default_title: str) -> list[dict[str, Any]]:
    """将重难点或易错点字典列表整理为安全渲染卡片结构。"""
    cards: list[dict[str, Any]] = []
    for item in items:
        title = str(item.get("title") or item.get("topic") or default_title).strip()
        refs = list(item.get("page_refs") or []) if isinstance(item.get("page_refs"), list) else []
        fields: list[dict[str, str]] = []
        used = {"title", "topic", "page_refs"}
        for key, label in KNOWLEDGE_STRUCTURED_FIELD_LABELS:
            val = item.get(key)
            if val not in (None, "", []):
                text = "；".join(str(v) for v in val) if isinstance(val, list) else str(val)
                fields.append({"label": label, "value_html": render_markdown_for_html(text)})
                used.add(key)
        for key, val in item.items():
            if key in used or val in (None, "", []):
                continue
            text = "；".join(str(v) for v in val) if isinstance(val, list) else str(val)
            fields.append({"label": key, "value_html": render_markdown_for_html(text)})
        cards.append({"title": title, "page_refs": refs, "fields": fields})
    return cards


def _prepare_knowledge_html_context(guide_data: dict[str, Any]) -> dict[str, Any]:
    """组装六大板块知识点讲义打印 HTML 模板上下文。"""
    secs = guide_data["sections"]
    return {
        "unit_title": guide_data["unit_title"],
        "textbook_title": guide_data["textbook_title"],
        "publisher_version": guide_data["publisher_version"],
        "stage_label": guide_data["stage_label"],
        "grade": guide_data["grade"],
        "subject": guide_data["subject"],
        "start_page": guide_data["start_page"],
        "end_page": guide_data["end_page"],
        "granularity_label": guide_data["granularity_label"],
        "version": guide_data["version"],
        "mindmap_mermaid": secs["mindmap_mermaid"],
        "mindmap_tree": parse_mermaid_tree(secs["mindmap_mermaid"]),
        "core_points": [
            {
                "title": pt["title"],
                "page_refs": pt["page_refs"],
                "summary_html": render_markdown_for_html(pt["summary"]),
                "detail_html": render_markdown_for_html(pt["detail_md"]),
            }
            for pt in secs["core_points"]
        ],
        "key_difficulties": _prepare_structured_cards(secs["key_difficulties"], "重难点"),
        "common_pitfalls": _prepare_structured_cards(secs["common_pitfalls"], "易错点"),
        "worked_examples": [
            {
                "title": ex["title"],
                "problem_html": render_markdown_for_html(ex["problem_md"]),
                "hint_html": render_markdown_for_html(ex["hint_md"]),
                "solution_html": render_markdown_for_html(ex["solution_md"]),
                "variation_html": render_markdown_for_html(ex["variation_md"]),
            }
            for ex in secs["worked_examples"]
        ],
        "tianjin_exam_tips_html": [
            render_markdown_for_html(tip) for tip in secs["tianjin_exam_tips"]
        ],
        "figures": _prepare_html_figures(guide_data["figure_assets"]),
    }


def _render_html_to_pdf_via_chrome(
    *,
    chrome_bin: str,
    html_content: str,
    output_pdf_path: Path,
    timeout_seconds: int,
) -> None:
    """将离线 HTML 写入临时文件并调用本机 Google Chrome 无头打印为 A4 PDF。"""
    with tempfile.TemporaryDirectory(prefix="le_chrome_pdf_") as tmp_dir:
        work_dir = Path(tmp_dir)
        html_path = work_dir / "print.html"
        profile_dir = work_dir / "chrome_profile"
        profile_dir.mkdir(parents=True, exist_ok=True)
        html_path.write_text(html_content, encoding="utf-8")

        budget_ms = min(5000, max(1500, timeout_seconds * 200))
        cmd = [
            chrome_bin,
            "--headless=new",
            "--disable-gpu",
            "--no-sandbox",
            "--disable-dev-shm-usage",
            "--allow-file-access-from-files",
            "--no-pdf-header-footer",
            "--print-to-pdf-no-header",
            f"--user-data-dir={profile_dir}",
            f"--virtual-time-budget={budget_ms}",
            f"--print-to-pdf={output_pdf_path}",
            html_path.resolve().as_uri(),
        ]
        try:
            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                check=False,
                timeout=timeout_seconds,
            )
        except subprocess.TimeoutExpired as exc:
            raise ExporterError(
                f"无头 Chrome 打印 PDF 超时（>{timeout_seconds}s）: {exc}"
            ) from exc
        except OSError as exc:
            raise ExporterError(f"启动无头 Chrome 失败: {exc}") from exc

        if proc.returncode != 0:
            raise ExporterError(
                f"无头 Chrome 打印 PDF 失败（退出码 {proc.returncode}）: {proc.stderr.strip()}"
            )

    if not output_pdf_path.is_file() or output_pdf_path.stat().st_size == 0:
        raise ExporterError("无头 Chrome 未产出有效的非空 PDF 文件")


def export_exam_pdf(
    config_loader: ConfigLoader,
    db: DatabaseManager,
    exam_id: str,
    variant: str,
) -> ExportArtifact:
    """将试卷渲染为 100% 离线 KaTeX 排版与带密封线/得分框的 A4 印刷级 PDF。"""
    settings = config_loader.load()
    katex_dir = require_katex_asset_dir(settings, config_loader.config_path)
    chrome_timeout = require_chrome_timeout_seconds(settings)
    export_dir = require_export_dir(settings, config_loader.config_path)

    chrome_bin = ConfigLoader.resolve_tool_binary(settings.tools.chrome_bin, _CHROME_CANDIDATES)
    if not chrome_bin:
        raise ExporterError(
            "未检测到可用的 google-chrome / chromium 可执行文件，请安装浏览器或在配置中指定 tools.chrome_bin"
        )

    exam_data, warnings = build_exam_export_data(db, exam_id, variant)  # type: ignore[arg-type]
    if exam_data["is_teacher"]:
        short_lines = 0
        essay_lines = 0
    else:
        short_lines = require_blank_lines_short_answer(settings)
        essay_lines = require_blank_lines_essay(settings)

    env = _create_jinja_env()
    print_css = (_TEMPLATES_DIR / "print_base.css").read_text(encoding="utf-8")
    template = env.get_template("exam_a4.html")
    exam_ctx = _prepare_exam_html_context(
        exam_data,
        short_answer_lines=short_lines,
        essay_lines=essay_lines,
    )
    html_content = template.render(
        exam=exam_ctx,
        katex_base_uri=katex_dir.resolve().as_uri().rstrip("/"),
        print_css=print_css,
    )

    safe_stem = sanitize_filename_stem(f"{exam_data['title']}_{exam_data['variant_label']}")
    download_name = f"{safe_stem}.pdf"
    output_path = (export_dir / f"{safe_stem}_{uuid.uuid4().hex[:8]}.pdf").resolve()
    if not output_path.is_relative_to(export_dir.resolve()):
        raise ExporterError("非法的导出目标路径，已拦截潜在路径穿越")

    _render_html_to_pdf_via_chrome(
        chrome_bin=chrome_bin,
        html_content=html_content,
        output_pdf_path=output_path,
        timeout_seconds=chrome_timeout,
    )
    return ExportArtifact(
        file_path=output_path,
        media_type=_PDF_MEDIA_TYPE,
        download_name=download_name,
        warnings=warnings,
    )


def export_knowledge_pdf(
    config_loader: ConfigLoader,
    db: DatabaseManager,
    guide_id: str,
) -> ExportArtifact:
    """将六大板块知识点讲义渲染为 100% 离线 KaTeX 排版的 A4 PDF 文档。"""
    settings = config_loader.load()
    katex_dir = require_katex_asset_dir(settings, config_loader.config_path)
    chrome_timeout = require_chrome_timeout_seconds(settings)
    export_dir = require_export_dir(settings, config_loader.config_path)

    chrome_bin = ConfigLoader.resolve_tool_binary(settings.tools.chrome_bin, _CHROME_CANDIDATES)
    if not chrome_bin:
        raise ExporterError(
            "未检测到可用的 google-chrome / chromium 可执行文件，请安装浏览器或在配置中指定 tools.chrome_bin"
        )

    guide_data, warnings = build_knowledge_export_data(db, guide_id)
    env = _create_jinja_env()
    print_css = (_TEMPLATES_DIR / "print_base.css").read_text(encoding="utf-8")
    template = env.get_template("knowledge_a4.html")
    guide_ctx = _prepare_knowledge_html_context(guide_data)
    html_content = template.render(
        guide=guide_ctx,
        katex_base_uri=katex_dir.resolve().as_uri().rstrip("/"),
        print_css=print_css,
    )

    safe_stem = sanitize_filename_stem(f"{guide_data['unit_title']}_知识点讲义")
    download_name = f"{safe_stem}.pdf"
    output_path = (export_dir / f"{safe_stem}_{uuid.uuid4().hex[:8]}.pdf").resolve()
    if not output_path.is_relative_to(export_dir.resolve()):
        raise ExporterError("非法的导出目标路径，已拦截潜在路径穿越")

    _render_html_to_pdf_via_chrome(
        chrome_bin=chrome_bin,
        html_content=html_content,
        output_pdf_path=output_path,
        timeout_seconds=chrome_timeout,
    )
    return ExportArtifact(
        file_path=output_path,
        media_type=_PDF_MEDIA_TYPE,
        download_name=download_name,
        warnings=warnings,
    )
