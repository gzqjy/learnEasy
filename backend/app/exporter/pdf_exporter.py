"""基于 Jinja2 离线 KaTeX HTML 与本机 Google Chrome 无头打印的印刷级 PDF 导出器（支持 A4 / A3 横向双栏 / A4 答题卡）。"""

from __future__ import annotations

import re
import subprocess
import tempfile
import uuid
from pathlib import Path
from typing import Any

from jinja2 import Environment, FileSystemLoader, select_autoescape

from app.config.loader import ConfigLoader
from app.db.connection import DatabaseManager
from app.exam.models import is_choice_question_type
from app.exporter.latex_utils import parse_mermaid_tree, render_markdown_for_html
from app.exporter.markdown_exporter import (
    KNOWLEDGE_STRUCTURED_FIELD_LABELS,
    ExamLayout,
    ExamVariant,
    ExportArtifact,
    ExporterError,
    build_exam_export_data,
    build_knowledge_export_data,
    build_topic_review_export_data,
    format_score,
    require_blank_lines_essay,
    require_blank_lines_short_answer,
    require_chrome_timeout_seconds,
    require_export_dir,
    require_figures_dir,
    require_katex_asset_dir,
    resolve_question_blank_lines,
    sanitize_and_validate_figure_asset,
    sanitize_filename_stem,
    validate_exam_export_options,
)

_PDF_MEDIA_TYPE = "application/pdf"
_CHROME_CANDIDATES = [
    "google-chrome",
    "google-chrome-stable",
    "chromium",
    "chromium-browser",
]
_TEMPLATES_DIR = Path(__file__).resolve().parent / "templates"
_OPTION_LETTER_RE = re.compile(r"^\s*\(?([A-Za-z])\)?[.)、:：\s]+")
_ESSAY_TYPES: frozenset[str] = frozenset({"writing", "essay", "composition"})
_TICKET_DIGITS_COUNT = 8
_ANSWER_SHEET_BOX_LINE_HEIGHT_PX = 18


def _create_jinja_env() -> Environment:
    """构建启用自动 HTML 转义的 Jinja2 模板环境。"""
    return Environment(
        loader=FileSystemLoader(str(_TEMPLATES_DIR)),
        autoescape=select_autoescape(enabled_extensions=("html", "xml"), default=True),
    )


def _prepare_html_figures(
    raw_figures: list[dict[str, Any]],
    *,
    allowed_figures_dir: Path | None = None,
    context_label: str = "PDF 导出配图",
    warnings: list[str] | None = None,
) -> list[dict[str, Any]]:
    """为 HTML 印刷模板转换配图模型：强制 SVG 二次消毒、允许目录边界检查与文件格式核验。"""
    sink_warnings = warnings if warnings is not None else []
    prepared: list[dict[str, Any]] = []
    for fig in raw_figures:
        safe_fig = sanitize_and_validate_figure_asset(
            fig,
            allowed_figures_dir=allowed_figures_dir,
            context_label=context_label,
            warnings=sink_warnings,
        )
        if safe_fig is None:
            continue
        if safe_fig["source_type"] == "svg":
            prepared.append(
                {
                    "source_type": "svg",
                    "svg_content": safe_fig["svg_content"],
                    "file_uri": "",
                    "caption": safe_fig["caption"],
                    "width_percent": safe_fig["width_percent"],
                }
            )
        else:
            prepared.append(
                {
                    "source_type": safe_fig["source_type"],
                    "svg_content": "",
                    "file_uri": Path(safe_fig["file_path"]).resolve().as_uri(),
                    "caption": safe_fig["caption"],
                    "width_percent": safe_fig["width_percent"],
                }
            )
    return prepared


def _prepare_question_html_context(
    q: dict[str, Any],
    *,
    is_teacher: bool,
    blank_lines: int,
    allowed_figures_dir: Path | None = None,
    warnings: list[str] | None = None,
) -> dict[str, Any]:
    """将安全剥离后的单题结构渲染为可直接供 Jinja2 模板使用的 HTML 字段集合。"""
    q_no = q["question_no"]
    return {
        "question_no": q_no,
        "score_text": q["score_text"],
        "difficulty_label": q["difficulty_label"],
        "stem_html": render_markdown_for_html(q["stem_md"]),
        "options_html": [render_markdown_for_html(opt) for opt in q["options"]],
        "figures": _prepare_html_figures(
            q["figure_assets"],
            allowed_figures_dir=allowed_figures_dir,
            context_label=f"第 {q_no} 题",
            warnings=warnings,
        ),
        "figure_status": q["figure_status"],
        "figure_hint": q["figure_hint"] if is_teacher else "",
        "blank_lines": 0 if is_teacher else blank_lines,
        # 学生卷严格置空答案/解析/评分点（Review Focus #3 双重保障）
        "answer_html": render_markdown_for_html(q["answer_md"]) if is_teacher else "",
        "analysis_html": render_markdown_for_html(q["analysis_md"]) if is_teacher else "",
        "scoring_rubric_html": render_markdown_for_html(q["scoring_rubric_md"]) if is_teacher else "",
        "knowledge_tags": list(q["knowledge_tags"]) if is_teacher else [],
    }


def _extract_option_labels(q: dict[str, Any]) -> list[str]:
    """为答题卡提取选项字母标签列表（仅提取字母标记，绝不携带任何选项正文文本）。"""
    qt = str(q.get("question_type") or "").strip().lower()
    raw_options = list(q.get("options") or [])
    if qt == "true_false" and len(raw_options) < 2:
        return ["T", "F"]

    if len(raw_options) >= 2:
        labels: list[str] = []
        for idx, opt in enumerate(raw_options):
            match = _OPTION_LETTER_RE.match(str(opt))
            if match:
                labels.append(match.group(1).upper())
            else:
                labels.append(chr(ord("A") + (idx % 26)))
        return labels
    return ["A", "B", "C", "D"]


def _classify_answer_sheet_question(q: dict[str, Any]) -> str:
    """将题型归类为答题卡三大区域之一：objective / fill_blank / subjective。"""
    qt = str(q.get("question_type") or "").strip().lower()
    options = list(q.get("options") or [])
    if is_choice_question_type(qt) or qt == "true_false":
        return "objective"
    if qt == "cloze":
        return "objective" if len(options) >= 2 else "fill_blank"
    if qt == "fill_blank" or "blank" in qt or "fill" in qt:
        return "fill_blank"
    subjective_markers = ("writing", "essay", "composition", "short", "calc", "proof", "trans", "analysis", "open")
    if not any(marker in qt for marker in subjective_markers) and len(options) >= 2:
        return "objective"
    return "subjective"


def _prepare_answer_sheet_html_context(
    exam_data: dict[str, Any],
    *,
    short_answer_lines: int,
    essay_lines: int,
) -> dict[str, Any]:
    """组装 A4 标准化答题卡模板上下文，严格保序流式切块并物理隔离题干/答案/解析/评分点/考点/听力脚本。"""
    blocks: list[dict[str, Any]] = []
    # 记录每个大题被拆分成多少个区块，用于决定标题显示“共 X 分”还是“本区共 X 分”
    section_block_counts: dict[int, int] = {}

    pending_kind: str | None = None
    pending_sec_idx: int = -1
    pending_sec_title: str = ""
    pending_titles: list[str] = []
    pending_items: list[dict[str, Any]] = []
    pending_score_sum: float = 0.0

    def _flush_pending_block() -> None:
        nonlocal pending_kind, pending_sec_idx, pending_sec_title, pending_score_sum
        if pending_kind is None or not pending_items:
            return

        score_text = format_score(pending_score_sum)
        if pending_kind == "objective":
            groups_of_5 = [
                pending_items[idx : idx + 5]
                for idx in range(0, len(pending_items), 5)
            ]
            joined_titles = " / ".join(pending_titles)
            if joined_titles and pending_score_sum > 0:
                block_title = f"选择题填涂区（{joined_titles}，共 {score_text} 分）"
            elif joined_titles:
                block_title = f"选择题填涂区（{joined_titles}）"
            else:
                block_title = "客观选择题填涂区"
            blocks.append(
                {
                    "kind": "objective",
                    "title": block_title,
                    "score_text": score_text,
                    "groups_of_5": groups_of_5,
                }
            )
        else:
            sec_blocks_seen = section_block_counts.get(pending_sec_idx, 0)
            block_title = (
                f"{pending_sec_title}（共 {score_text} 分）"
                if pending_score_sum > 0
                else pending_sec_title
            )
            blocks.append(
                {
                    "kind": pending_kind,
                    "sec_idx": pending_sec_idx,
                    "sec_title": pending_sec_title,
                    "title": block_title,
                    "score_text": score_text,
                    "questions": list(pending_items),
                }
            )
            section_block_counts[pending_sec_idx] = sec_blocks_seen + 1

        pending_kind = None
        pending_sec_idx = -1
        pending_sec_title = ""
        pending_titles.clear()
        pending_items.clear()
        pending_score_sum = 0.0

    # 为每个大题统计实际是否产生了多于 1 个区块，并在全局切块完成后修正“本区共 X 分”提示
    sec_total_blocks: dict[int, int] = {}
    for sec_idx, sec in enumerate(exam_data.get("sections") or []):
        sec_title = str(sec.get("section_title") or "答题区")
        sec_questions: list[dict[str, Any]] = []
        for item in sec.get("items") or []:
            if item.get("kind") == "question":
                sec_questions.append(item["question"])
            else:
                sec_questions.extend(item.get("questions") or [])

        distinct_runs = 0
        prev_cat: str | None = None
        for q in sec_questions:
            category = _classify_answer_sheet_question(q)
            if category != prev_cat:
                distinct_runs += 1
                prev_cat = category

            q_no = int(q["question_no"])
            q_score = float(q.get("score") or 0.0)
            q_score_text = str(q.get("score_text") or format_score(q_score))
            qt = str(q.get("question_type") or "").strip().lower()

            if category == "objective":
                if pending_kind != "objective":
                    _flush_pending_block()
                    pending_kind = "objective"
                if sec_title not in pending_titles:
                    pending_titles.append(sec_title)
                pending_items.append(
                    {
                        "question_no": q_no,
                        "score_text": q_score_text,
                        "option_labels": _extract_option_labels(q),
                    }
                )
                pending_score_sum += q_score
            else:
                if pending_kind != category or pending_sec_idx != sec_idx:
                    _flush_pending_block()
                    pending_kind = category
                    pending_sec_idx = sec_idx
                    pending_sec_title = sec_title

                if category == "fill_blank":
                    pending_items.append(
                        {
                            "question_no": q_no,
                            "score_text": q_score_text,
                        }
                    )
                else:
                    is_essay = qt in _ESSAY_TYPES or "writing" in qt or "essay" in qt or "composition" in qt
                    line_count = max(1, essay_lines if is_essay else short_answer_lines)
                    pending_items.append(
                        {
                            "question_no": q_no,
                            "score_text": q_score_text,
                            "is_essay": is_essay,
                            "guide_lines": line_count,
                            "box_min_height_px": max(72, line_count * _ANSWER_SHEET_BOX_LINE_HEIGHT_PX),
                        }
                    )
                pending_score_sum += q_score

        sec_total_blocks[sec_idx] = distinct_runs

    _flush_pending_block()

    for block in blocks:
        if block["kind"] != "objective":
            b_sec_idx = int(block.get("sec_idx", -1))
            if sec_total_blocks.get(b_sec_idx, 1) > 1 and float(block.get("score_text") or 0) > 0:
                block["title"] = f"{block['sec_title']}（本区共 {block['score_text']} 分）"

    return {
        "title": str(exam_data.get("title") or "试卷"),
        "stage_label": str(exam_data.get("stage_label") or ""),
        "grade": str(exam_data.get("grade") or ""),
        "subject": str(exam_data.get("subject") or ""),
        "total_score_text": str(exam_data.get("total_score_text") or ""),
        "duration_minutes": int(exam_data.get("duration_minutes") or 0),
        "ticket_digits": _TICKET_DIGITS_COUNT,
        "blocks": blocks,
    }


def _prepare_exam_html_context(
    exam_data: dict[str, Any],
    *,
    short_answer_lines: int,
    essay_lines: int,
    force_student: bool = False,
    allowed_figures_dir: Path | None = None,
    warnings: list[str] | None = None,
) -> dict[str, Any]:
    """组装 A4 / A3 双栏试卷打印 HTML 模板渲染上下文。"""
    is_teacher = False if force_student else bool(exam_data.get("is_teacher"))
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
                            q,
                            is_teacher=is_teacher,
                            blank_lines=blanks,
                            allowed_figures_dir=allowed_figures_dir,
                            warnings=warnings,
                        ),
                    }
                )
            else:
                grp = item["group"]
                grp_label = str(grp.get("title") or "材料题组")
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
                            sub_q,
                            is_teacher=is_teacher,
                            blank_lines=sub_blanks,
                            allowed_figures_dir=allowed_figures_dir,
                            warnings=warnings,
                        )
                    )
                rendered_items.append(
                    {
                        "kind": "group",
                        "group": {
                            "title": grp["title"],
                            "material_html": render_markdown_for_html(grp["material_md"]),
                            "figures": _prepare_html_figures(
                                grp["figure_assets"],
                                allowed_figures_dir=allowed_figures_dir,
                                context_label=grp_label,
                                warnings=warnings,
                            ),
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


def _prepare_knowledge_html_context(
    guide_data: dict[str, Any],
    *,
    allowed_figures_dir: Path | None = None,
    warnings: list[str] | None = None,
) -> dict[str, Any]:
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
        "figures": _prepare_html_figures(
            guide_data["figure_assets"],
            allowed_figures_dir=allowed_figures_dir,
            context_label="知识点讲义",
            warnings=warnings,
        ),
    }


def _prepare_topic_review_html_context(
    review_data: dict[str, Any],
    *,
    allowed_figures_dir: Path | None = None,
    warnings: list[str] | None = None,
) -> dict[str, Any]:
    """组装跨单元总复习专题讲义打印 HTML 模板上下文。"""
    secs = review_data["sections"]
    return {
        "title": review_data["title"],
        "stage_label": review_data["stage_label"],
        "grade": review_data["grade"],
        "subject": review_data["subject"],
        "scope_summary": review_data["scope_summary"],
        "version": review_data["version"],
        "mindmap_mermaid": secs["mindmap_mermaid"],
        "mindmap_tree": parse_mermaid_tree(secs["mindmap_mermaid"]),
        "cross_unit_themes": _prepare_structured_cards(secs["cross_unit_themes"], "核心专题"),
        "key_connections": _prepare_structured_cards(secs["key_connections"], "知识关联"),
        "high_freq_pitfalls": _prepare_structured_cards(secs["high_freq_pitfalls"], "易错点"),
        "exam_sprint_strategy": _prepare_structured_cards(secs["exam_sprint_strategy"], "冲刺策略"),
        "tianjin_exam_tips_html": [
            render_markdown_for_html(tip) for tip in secs["tianjin_exam_tips"]
        ],
        "figures": _prepare_html_figures(
            review_data["figure_assets"],
            allowed_figures_dir=allowed_figures_dir,
            context_label="总复习专题讲义",
            warnings=warnings,
        ),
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


class PdfExporter:
    """基于离线 KaTeX HTML 与本机 Google Chrome 的印刷级 PDF 导出器。"""

    def __init__(self, config_loader: ConfigLoader) -> None:
        self._config_loader = config_loader

    def export_exam(
        self,
        exam_data: dict[str, Any],
        output_dir: Path,
        *,
        layout: ExamLayout = "a4",
        variant: ExamVariant = "student",
    ) -> ExportArtifact:
        """根据版式（a4 / a3_double）与版本（student / teacher / answer_sheet）渲染试卷 PDF。"""
        _, clean_variant, clean_layout = validate_exam_export_options("pdf", variant, layout)
        settings = self._config_loader.load()
        katex_dir = require_katex_asset_dir(settings, self._config_loader.config_path)
        chrome_timeout = require_chrome_timeout_seconds(settings)
        allowed_figures_dir = require_figures_dir(settings, self._config_loader.config_path)
        render_warnings: list[str] = []

        chrome_bin = ConfigLoader.resolve_tool_binary(settings.tools.chrome_bin, _CHROME_CANDIDATES)
        if not chrome_bin:
            raise ExporterError(
                "未检测到可用的 google-chrome / chromium 可执行文件，请安装浏览器或在配置中指定 tools.chrome_bin"
            )

        is_teacher = clean_variant == "teacher"
        if is_teacher:
            short_lines = 0
            essay_lines = 0
        else:
            short_lines = require_blank_lines_short_answer(settings)
            essay_lines = require_blank_lines_essay(settings)

        env = _create_jinja_env()
        katex_base_uri = katex_dir.resolve().as_uri().rstrip("/")

        if clean_variant == "answer_sheet":
            print_css = (_TEMPLATES_DIR / "print_a3_and_sheet.css").read_text(encoding="utf-8")
            template = env.get_template("answer_sheet_a4.html")
            sheet_ctx = _prepare_answer_sheet_html_context(
                exam_data,
                short_answer_lines=short_lines,
                essay_lines=essay_lines,
            )
            html_content = template.render(
                sheet=sheet_ctx,
                katex_base_uri=katex_base_uri,
                print_css=print_css,
            )
            stem_raw = f"{exam_data.get('title', '试卷')}_配套答题卡"
        elif clean_layout == "a3_double":
            print_css = (_TEMPLATES_DIR / "print_a3_and_sheet.css").read_text(encoding="utf-8")
            template = env.get_template("exam_a3_double.html")
            exam_ctx = _prepare_exam_html_context(
                exam_data,
                short_answer_lines=short_lines,
                essay_lines=essay_lines,
                force_student=not is_teacher,
                allowed_figures_dir=allowed_figures_dir,
                warnings=render_warnings,
            )
            html_content = template.render(
                exam=exam_ctx,
                katex_base_uri=katex_base_uri,
                print_css=print_css,
            )
            stem_raw = f"{exam_data.get('title', '试卷')}_{exam_data.get('variant_label', clean_variant)}_A3双栏"
        else:
            print_css = (_TEMPLATES_DIR / "print_base.css").read_text(encoding="utf-8")
            template = env.get_template("exam_a4.html")
            exam_ctx = _prepare_exam_html_context(
                exam_data,
                short_answer_lines=short_lines,
                essay_lines=essay_lines,
                force_student=not is_teacher,
                allowed_figures_dir=allowed_figures_dir,
                warnings=render_warnings,
            )
            html_content = template.render(
                exam=exam_ctx,
                katex_base_uri=katex_base_uri,
                print_css=print_css,
            )
            stem_raw = f"{exam_data.get('title', '试卷')}_{exam_data.get('variant_label', clean_variant)}"

        resolved_out_dir = output_dir.resolve()
        resolved_out_dir.mkdir(parents=True, exist_ok=True)
        safe_stem = sanitize_filename_stem(stem_raw)
        download_name = f"{safe_stem}.pdf"
        output_path = (resolved_out_dir / f"{safe_stem}_{uuid.uuid4().hex[:8]}.pdf").resolve()
        if not output_path.is_relative_to(resolved_out_dir):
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
            warnings=render_warnings,
        )


def export_exam_pdf(
    config_loader: ConfigLoader,
    db: DatabaseManager,
    exam_id: str,
    variant: str,
    *,
    layout: ExamLayout = "a4",
) -> ExportArtifact:
    """将试卷渲染为 100% 离线 KaTeX 排版的 A4、A3 横向双栏或配套答题卡 PDF。"""
    _, clean_variant, clean_layout = validate_exam_export_options("pdf", variant, layout)
    settings = config_loader.load()
    export_dir = require_export_dir(settings, config_loader.config_path)
    allowed_figures_dir = require_figures_dir(settings, config_loader.config_path)

    exam_data, warnings = build_exam_export_data(
        db, exam_id, clean_variant, allowed_figures_dir=allowed_figures_dir  # type: ignore[arg-type]
    )
    artifact = PdfExporter(config_loader).export_exam(
        exam_data,
        export_dir,
        layout=clean_layout,  # type: ignore[arg-type]
        variant=clean_variant,  # type: ignore[arg-type]
    )
    artifact.warnings = list(dict.fromkeys([*warnings, *artifact.warnings]))
    return artifact


def _export_rendered_template_pdf(
    config_loader: ConfigLoader,
    *,
    template_name: str,
    context_var_name: str,
    context_payload: dict[str, Any],
    stem_raw: str,
    warnings: list[str],
) -> ExportArtifact:
    """复用离线 KaTeX 与无头 Chrome 打印管线渲染讲义或专题模板并输出 PDF 产物。"""
    settings = config_loader.load()
    katex_dir = require_katex_asset_dir(settings, config_loader.config_path)
    chrome_timeout = require_chrome_timeout_seconds(settings)
    export_dir = require_export_dir(settings, config_loader.config_path)

    chrome_bin = ConfigLoader.resolve_tool_binary(settings.tools.chrome_bin, _CHROME_CANDIDATES)
    if not chrome_bin:
        raise ExporterError(
            "未检测到可用的 google-chrome / chromium 可执行文件，请安装浏览器或在配置中指定 tools.chrome_bin"
        )

    env = _create_jinja_env()
    print_css = (_TEMPLATES_DIR / "print_base.css").read_text(encoding="utf-8")
    template = env.get_template(template_name)
    html_content = template.render(
        **{
            context_var_name: context_payload,
            "katex_base_uri": katex_dir.resolve().as_uri().rstrip("/"),
            "print_css": print_css,
        }
    )

    safe_stem = sanitize_filename_stem(stem_raw)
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
    allowed_figures_dir = require_figures_dir(settings, config_loader.config_path)
    guide_data, warnings = build_knowledge_export_data(
        db, guide_id, allowed_figures_dir=allowed_figures_dir
    )
    guide_ctx = _prepare_knowledge_html_context(
        guide_data,
        allowed_figures_dir=allowed_figures_dir,
        warnings=warnings,
    )
    return _export_rendered_template_pdf(
        config_loader,
        template_name="knowledge_a4.html",
        context_var_name="guide",
        context_payload=guide_ctx,
        stem_raw=f"{guide_data['unit_title']}_知识点讲义",
        warnings=warnings,
    )


def export_topic_review_pdf(
    config_loader: ConfigLoader,
    db: DatabaseManager,
    review_id: str,
) -> ExportArtifact:
    """将跨单元总复习专题讲义渲染为 100% 离线 KaTeX 排版的 A4 PDF 文档。"""
    settings = config_loader.load()
    allowed_figures_dir = require_figures_dir(settings, config_loader.config_path)
    review_data, warnings = build_topic_review_export_data(
        db, review_id, allowed_figures_dir=allowed_figures_dir
    )
    review_ctx = _prepare_topic_review_html_context(
        review_data,
        allowed_figures_dir=allowed_figures_dir,
        warnings=warnings,
    )
    return _export_rendered_template_pdf(
        config_loader,
        template_name="topic_review_a4.html",
        context_var_name="review",
        context_payload=review_ctx,
        stem_raw=f"{review_data['title']}_总复习专题",
        warnings=warnings,
    )
