"""基于本机 Pandoc 与定制 reference.docx 的 Word (.docx) 高保真导出器（原生 OMML 公式 + 高清 PNG 嵌入）。"""

from __future__ import annotations

import re
import shutil
import subprocess
import tempfile
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pymupdf

from app.config.loader import ConfigLoader
from app.db.connection import DatabaseManager
from app.exporter.latex_utils import parse_mermaid_tree
from app.exporter.markdown_exporter import (
    ExportArtifact,
    ExporterError,
    append_topic_review_body_md,
    build_exam_export_data,
    build_knowledge_export_data,
    build_topic_review_export_data,
    format_knowledge_structured_item_md,
    require_blank_lines_essay,
    require_blank_lines_short_answer,
    require_export_dir,
    require_figures_dir,
    require_reference_docx_path,
    resolve_question_blank_lines,
    sanitize_and_validate_figure_asset,
    sanitize_filename_stem,
    validate_exam_export_options,
)
from app.exporter.reference_generator import ensure_reference_docx

_DOCX_MEDIA_TYPE = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
_PANDOC_CANDIDATES = ["pandoc"]
_SUPPORTED_WORD_RASTER_EXTS: frozenset[str] = frozenset({".png", ".jpg", ".jpeg", ".gif"})


def render_svg_to_png_bytes(svg_content: str, *, dpi: int = 240) -> bytes:
    """使用 PyMuPDF 将矢量 SVG 渲染为高清 PNG 字节流，确保 Word / WPS 全平台兼容显示。"""
    raw = (svg_content or "").strip()
    if not raw:
        raise ExporterError("SVG 内容为空，无法渲染为 PNG 图像")
    try:
        doc = pymupdf.open(stream=raw.encode("utf-8"), filetype="svg")
        try:
            if doc.page_count < 1:
                raise ExporterError("SVG 未产生可渲染画布")
            pix = doc[0].get_pixmap(dpi=dpi, alpha=False)
            return pix.tobytes("png")
        finally:
            doc.close()
    except ExporterError:
        raise
    except Exception as exc:
        raise ExporterError(f"SVG 渲染高清 PNG 失败: {exc}") from exc


def _raster_file_to_png_bytes(image_path: Path) -> bytes:
    """将 WebP 等非 Word 原生推荐格式图像通过 PyMuPDF 转为标准 PNG。"""
    try:
        doc = pymupdf.open(str(image_path))
        try:
            pix = doc[0].get_pixmap(alpha=False)
            return pix.tobytes("png")
        finally:
            doc.close()
    except Exception as exc:
        raise ExporterError(f"转换图片 '{image_path.name}' 为 PNG 失败: {exc}") from exc


def _materialize_docx_image(
    fig: dict[str, Any],
    work_dir: Path,
    index: int,
    warnings: list[str],
    *,
    allowed_figures_dir: Path | None = None,
    context_label: str = "Word 配图",
) -> tuple[str, str, int] | None:
    """将单个配图资产经二次安全校验后转换为 Word 兼容位图并写入临时目录。"""
    safe_fig = sanitize_and_validate_figure_asset(
        fig,
        allowed_figures_dir=allowed_figures_dir,
        context_label=context_label,
        warnings=warnings,
    )
    if safe_fig is None:
        return None

    safe_caption = re.sub(r"[\[\]\r\n]+", " ", str(safe_fig.get("caption") or "配图")).strip() or "配图"
    width_percent = max(10, min(100, int(safe_fig.get("width_percent") or 60)))

    if safe_fig["source_type"] == "svg":
        try:
            png_bytes = render_svg_to_png_bytes(str(safe_fig["svg_content"]))
        except ExporterError as exc:
            warnings.append(f"Word 导出 SVG 转 PNG 失败已跳过: {exc}")
            return None
        filename = f"fig_{index:02d}.png"
        (work_dir / filename).write_bytes(png_bytes)
        return filename, safe_caption, width_percent

    src_path = Path(str(safe_fig["file_path"]))
    ext = src_path.suffix.lower()
    if ext in _SUPPORTED_WORD_RASTER_EXTS:
        filename = f"fig_{index:02d}{ext}"
        shutil.copy2(src_path, work_dir / filename)
        return filename, safe_caption, width_percent

    try:
        png_bytes = _raster_file_to_png_bytes(src_path)
    except ExporterError as exc:
        warnings.append(str(exc))
        return None
    filename = f"fig_{index:02d}.png"
    (work_dir / filename).write_bytes(png_bytes)
    return filename, safe_caption, width_percent


def _render_question_docx_md(
    q: dict[str, Any],
    *,
    is_teacher: bool,
    blank_lines: int,
    work_dir: Path,
    image_counter: list[int],
    warnings: list[str],
    allowed_figures_dir: Path | None = None,
) -> list[str]:
    """将单道题目组装为供 Pandoc 转换 Word OMML 的 Markdown 段落。"""
    lines: list[str] = [
        f"**{q['question_no']}.** （{q['score_text']} 分）{q['stem_md']}",
        "",
    ]

    if q["options"]:
        for opt in q["options"]:
            lines.append(f"{opt}  ")
        lines.append("")

    for fig in q["figure_assets"]:
        image_counter[0] += 1
        mat = _materialize_docx_image(
            fig,
            work_dir,
            image_counter[0],
            warnings,
            allowed_figures_dir=allowed_figures_dir,
            context_label=f"第 {q['question_no']} 题",
        )
        if mat is not None:
            fname, cap, width_pct = mat
            lines.append(f"![{cap}]({fname}){{ width={width_pct}% }}")
            lines.append("")

    if not q["figure_assets"] and q["figure_status"] == "needs_manual_image":
        if is_teacher and q["figure_hint"]:
            lines.append(f"> **【待补充配图说明】** {q['figure_hint']}")
            lines.append("")
        else:
            lines.append("> *[此处预留配图区域]*")
            lines.append("")

    if is_teacher:
        if q["answer_md"]:
            lines.append(f"> **【标准答案】** {q['answer_md']}")
            lines.append(">")
        if q["analysis_md"]:
            lines.append(f"> **【分步解析】** {q['analysis_md']}")
            lines.append(">")
        if q["scoring_rubric_md"]:
            lines.append(f"> **【评分标准】** {q['scoring_rubric_md']}")
            lines.append(">")
        if q["knowledge_tags"]:
            lines.append(f"> **【考点标签】** {'、'.join(q['knowledge_tags'])}")
        lines.append(f"> **【难度】** {q['difficulty_label']}")
        lines.append("")
    elif blank_lines > 0:
        lines.append("【作答区】")
        lines.append("")
        for _ in range(blank_lines):
            lines.append("\u00a0")
            lines.append("")

    return lines


def _build_exam_docx_markdown(
    exam_data: dict[str, Any],
    *,
    short_answer_lines: int,
    essay_lines: int,
    work_dir: Path,
    warnings: list[str],
    allowed_figures_dir: Path | None = None,
) -> str:
    """将安全剥离后的试卷导出模型组装为 Pandoc 专用 Markdown（含图片尺寸与留白）。"""
    is_teacher = bool(exam_data["is_teacher"])
    image_counter = [0]
    lines: list[str] = [
        f"# {exam_data['title']}",
        "",
        (
            f"**{exam_data['variant_label']}** | 学段：{exam_data['stage_label']} | "
            f"年级：{exam_data['grade'] or '通用'} | 学科：{exam_data['subject']} | "
            f"满分：{exam_data['total_score_text']} 分 | 时长：{exam_data['duration_minutes']} 分钟"
        ),
        "",
    ]

    if not is_teacher:
        lines.append("学校：______________  班级：______________  姓名：______________  考号：______________")
        lines.append("")
        # 大题得分汇总表
        headers = ["题号"] + [sec["numeral"] for sec in exam_data["sections"]] + ["总分"]
        lines.append("| " + " | ".join(headers) + " |")
        lines.append("| " + " | ".join(":---:" for _ in headers) + " |")
        lines.append("| 得分 | " + " | ".join(" " for _ in exam_data["sections"]) + " | |")
        lines.append("")

    if is_teacher and exam_data["spec_table"]:
        lines.append("## 双向细目表汇总")
        lines.append("")
        lines.append("| 题号 | 所属大题 | 题型 | 核心考点 | 能力层级 | 难度 | 分值 |")
        lines.append("| :--- | :--- | :--- | :--- | :--- | :--- | :--- |")
        for row in exam_data["spec_table"]:
            lines.append(
                f"| {row['item_no']} | {row['section_title']} | {row['question_type']} | "
                f"{row['knowledge_point']} | {row['ability_level']} | "
                f"{row['difficulty_label']} | {row['score_text']} |"
            )
        lines.append("")

    for sec in exam_data["sections"]:
        lines.append(f"## {sec['section_title']}（共 {sec['section_total_score_text']} 分）")
        lines.append("")
        if sec["instructions"]:
            lines.append(f"*{sec['instructions']}*")
            lines.append("")

        for item in sec["items"]:
            if item["kind"] == "question":
                q = item["question"]
                blank_lines = (
                    0
                    if is_teacher
                    else resolve_question_blank_lines(
                        q["question_type"],
                        short_answer_lines=short_answer_lines,
                        essay_lines=essay_lines,
                    )
                )
                lines.extend(
                    _render_question_docx_md(
                        q,
                        is_teacher=is_teacher,
                        blank_lines=blank_lines,
                        work_dir=work_dir,
                        image_counter=image_counter,
                        warnings=warnings,
                        allowed_figures_dir=allowed_figures_dir,
                    )
                )
            else:
                grp = item["group"]
                if grp["title"]:
                    lines.append(f"### {grp['title']}")
                    lines.append("")
                if grp["material_md"]:
                    lines.append(grp["material_md"])
                    lines.append("")
                for fig in grp["figure_assets"]:
                    image_counter[0] += 1
                    mat = _materialize_docx_image(
                        fig,
                        work_dir,
                        image_counter[0],
                        warnings,
                        allowed_figures_dir=allowed_figures_dir,
                        context_label=str(grp.get("title") or "材料配图"),
                    )
                    if mat is not None:
                        fname, cap, width_pct = mat
                        lines.append(f"![{cap}]({fname}){{ width={width_pct}% }}")
                        lines.append("")
                if is_teacher and grp["listening_script_md"]:
                    lines.append("> **【听力原文脚本】**")
                    for script_line in grp["listening_script_md"].splitlines():
                        lines.append(f"> {script_line}")
                    lines.append("")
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
                    lines.extend(
                        _render_question_docx_md(
                            sub_q,
                            is_teacher=is_teacher,
                            blank_lines=sub_blanks,
                            work_dir=work_dir,
                            image_counter=image_counter,
                            warnings=warnings,
                            allowed_figures_dir=allowed_figures_dir,
                        )
                    )

    return "\n".join(lines).rstrip() + "\n"


def _build_knowledge_docx_markdown(
    guide_data: dict[str, Any],
    *,
    work_dir: Path,
    warnings: list[str],
    allowed_figures_dir: Path | None = None,
) -> str:
    """将六大板块讲义组装为供 Pandoc 转换 Word OMML 的 Markdown。"""
    secs = guide_data["sections"]
    tree_nodes = parse_mermaid_tree(secs["mindmap_mermaid"])
    lines: list[str] = [
        f"# {guide_data['unit_title']} — 知识点与重难点精讲",
        "",
        (
            f"教材：{guide_data['textbook_title']}（{guide_data['publisher_version']}） | "
            f"学段：{guide_data['stage_label']} | 年级：{guide_data['grade']} | 学科：{guide_data['subject']} | "
            f"页码：P{guide_data['start_page']}-P{guide_data['end_page']} | 版本：v{guide_data['version']}"
        ),
        "",
        "## 一、知识脉络导图",
        "",
    ]

    if tree_nodes:
        for node in tree_nodes:
            indent = "  " * int(node["depth"])
            lines.append(f"{indent}- {node['label']}")
        lines.append("")
    lines.append("```mermaid")
    lines.append(secs["mindmap_mermaid"])
    lines.append("```")
    lines.append("")

    lines.append("## 二、核心知识点精讲")
    lines.append("")
    if secs["core_points"]:
        for idx, pt in enumerate(secs["core_points"], start=1):
            refs = "、".join(f"P{p}" for p in pt["page_refs"])
            ref_tag = f"（教材：{refs}）" if refs else ""
            lines.append(f"### {idx}. {pt['title']}{ref_tag}")
            lines.append("")
            if pt["summary"]:
                lines.append(f"**核心要点**：{pt['summary']}")
                lines.append("")
            if pt["detail_md"]:
                lines.append(pt["detail_md"])
                lines.append("")
    else:
        lines.append("暂无核心知识点条目。")
        lines.append("")

    lines.append("## 三、重难点深度剖析")
    lines.append("")
    if secs["key_difficulties"]:
        for item in secs["key_difficulties"]:
            lines.extend(format_knowledge_structured_item_md(item, default_title="重难点"))
    else:
        lines.append("暂无重难点剖析条目。")
        lines.append("")

    lines.append("## 四、高频易错点辨析")
    lines.append("")
    if secs["common_pitfalls"]:
        for item in secs["common_pitfalls"]:
            lines.extend(format_knowledge_structured_item_md(item, default_title="易错点"))
    else:
        lines.append("暂无易错点辨析条目。")
        lines.append("")

    lines.append("## 五、典型例题精讲")
    lines.append("")
    for idx, ex in enumerate(secs["worked_examples"], start=1):
        lines.append(f"### 例 {idx}：{ex['title']}")
        lines.append("")
        lines.append(f"**【题干】** {ex['problem_md']}")
        lines.append("")
        if ex["hint_md"]:
            lines.append(f"- **【思路点拨】** {ex['hint_md']}")
        if ex["solution_md"]:
            lines.append(f"- **【规范解答】** {ex['solution_md']}")
        if ex["variation_md"]:
            lines.append(f"- **【变式训练】** {ex['variation_md']}")
        lines.append("")

    lines.append("## 六、天津考情与命题提示")
    lines.append("")
    for tip in secs["tianjin_exam_tips"]:
        lines.append(f"- {tip}")
    lines.append("")

    if guide_data["figure_assets"]:
        lines.append("## 补充配图资料")
        lines.append("")
        for idx, fig in enumerate(guide_data["figure_assets"], start=1):
            mat = _materialize_docx_image(
                fig,
                work_dir,
                idx,
                warnings,
                allowed_figures_dir=allowed_figures_dir,
                context_label="知识点讲义",
            )
            if mat is not None:
                fname, cap, width_pct = mat
                lines.append(f"![{cap}]({fname}){{ width={width_pct}% }}")
                lines.append("")

    return "\n".join(lines).rstrip() + "\n"


def _build_topic_review_docx_markdown(
    review_data: dict[str, Any],
    *,
    work_dir: Path,
    warnings: list[str],
    allowed_figures_dir: Path | None = None,
) -> str:
    """将跨单元总复习专题讲义组装为供 Pandoc 转换 Word OMML 的 Markdown。"""
    secs = review_data["sections"]
    tree_nodes = parse_mermaid_tree(secs["mindmap_mermaid"])
    lines: list[str] = [
        f"# {review_data['title']} — 跨单元总复习专题讲义",
        "",
        (
            f"学段：{review_data['stage_label']} | 年级：{review_data['grade'] or '综合'} | "
            f"学科：{review_data['subject']} | 版本：v{review_data['version']}"
        ),
    ]
    if review_data.get("scope_summary"):
        lines.append(f"覆盖范围：{review_data['scope_summary']}")
    lines.extend(["", "## 一、跨单元知识网络导图", ""])

    if tree_nodes:
        for node in tree_nodes:
            indent = "  " * int(node["depth"])
            lines.append(f"{indent}- {node['label']}")
        lines.append("")
    lines.append("```mermaid")
    lines.append(secs["mindmap_mermaid"])
    lines.append("```")
    lines.append("")

    append_topic_review_body_md(lines, secs)

    if review_data["figure_assets"]:
        lines.append("## 补充配图资料")
        lines.append("")
        for idx, fig in enumerate(review_data["figure_assets"], start=1):
            mat = _materialize_docx_image(
                fig,
                work_dir,
                idx,
                warnings,
                allowed_figures_dir=allowed_figures_dir,
                context_label="总复习专题讲义",
            )
            if mat is not None:
                fname, cap, width_pct = mat
                lines.append(f"![{cap}]({fname}){{ width={width_pct}% }}")
                lines.append("")

    return "\n".join(lines).rstrip() + "\n"


def _run_pandoc_to_docx(
    *,
    pandoc_bin: str,
    input_md_path: Path,
    work_dir: Path,
    reference_docx_path: Path,
    output_docx_path: Path,
    timeout_seconds: int | None,
) -> None:
    """调用本机 Pandoc 将 Markdown + LaTeX 转换为原生 OMML Word 文档并校验产物非空。"""
    cmd = [
        pandoc_bin,
        str(input_md_path),
        "-f",
        "markdown+tex_math_dollars+tex_math_single_backslash",
        "-t",
        "docx",
        f"--reference-doc={reference_docx_path}",
        f"--resource-path={work_dir}",
        "-o",
        str(output_docx_path),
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
        raise ExporterError(f"调用 Pandoc 生成 Word 文档超时: {exc}") from exc
    except OSError as exc:
        raise ExporterError(f"执行 Pandoc 命令失败: {exc}") from exc

    if proc.returncode != 0:
        raise ExporterError(
            f"Pandoc 导出 Word 失败（退出码 {proc.returncode}）: {proc.stderr.strip()}"
        )
    if not output_docx_path.is_file() or output_docx_path.stat().st_size == 0:
        raise ExporterError("Pandoc 导出未生成有效的非空 .docx 文件")


def export_exam_docx(
    config_loader: ConfigLoader,
    db: DatabaseManager,
    exam_id: str,
    variant: str,
) -> ExportArtifact:
    """将试卷导出为包含原生可编辑 OMML 公式的高保真 Word (.docx) 文档。"""
    _, clean_variant, _ = validate_exam_export_options("docx", variant, "a4")
    settings = config_loader.load()
    pandoc_bin = ConfigLoader.resolve_tool_binary(settings.tools.pandoc_bin, _PANDOC_CANDIDATES)
    if not pandoc_bin:
        raise ExporterError(
            "未检测到可用的 pandoc 可执行文件，请在系统安装 Pandoc 或在配置中指定 tools.pandoc_bin"
        )

    export_dir = require_export_dir(settings, config_loader.config_path)
    allowed_figures_dir = require_figures_dir(settings, config_loader.config_path)
    ref_docx_target = require_reference_docx_path(settings, config_loader.config_path)

    exam_data, warnings = build_exam_export_data(
        db, exam_id, clean_variant, allowed_figures_dir=allowed_figures_dir  # type: ignore[arg-type]
    )
    if exam_data["is_teacher"]:
        short_lines = 0
        essay_lines = 0
    else:
        short_lines = require_blank_lines_short_answer(settings)
        essay_lines = require_blank_lines_essay(settings)

    timeout_sec = settings.export.chrome_timeout_seconds
    ref_docx_path = ensure_reference_docx(
        ref_docx_target, pandoc_bin, timeout_seconds=timeout_sec
    )

    safe_stem = sanitize_filename_stem(f"{exam_data['title']}_{exam_data['variant_label']}")
    download_name = f"{safe_stem}.docx"
    output_path = (export_dir / f"{safe_stem}_{uuid.uuid4().hex[:8]}.docx").resolve()
    if not output_path.is_relative_to(export_dir.resolve()):
        raise ExporterError("非法的导出目标路径，已拦截潜在路径穿越")

    with tempfile.TemporaryDirectory(prefix="le_docx_") as tmp_dir:
        work_dir = Path(tmp_dir)
        md_content = _build_exam_docx_markdown(
            exam_data,
            short_answer_lines=short_lines,
            essay_lines=essay_lines,
            work_dir=work_dir,
            warnings=warnings,
            allowed_figures_dir=allowed_figures_dir,
        )
        md_path = work_dir / "source.md"
        md_path.write_text(md_content, encoding="utf-8")
        _run_pandoc_to_docx(
            pandoc_bin=pandoc_bin,
            input_md_path=md_path,
            work_dir=work_dir,
            reference_docx_path=ref_docx_path,
            output_docx_path=output_path,
            timeout_seconds=timeout_sec,
        )

    return ExportArtifact(
        file_path=output_path,
        media_type=_DOCX_MEDIA_TYPE,
        download_name=download_name,
        warnings=warnings,
    )


def _export_pandoc_docx_document(
    config_loader: ConfigLoader,
    *,
    stem_raw: str,
    tmp_prefix: str,
    allowed_figures_dir: Path,
    warnings: list[str],
    md_builder: Callable[[Path], str],
) -> ExportArtifact:
    """复用本机 Pandoc 与 reference.docx 渲染流程生成 Word (.docx) 产物。"""
    settings = config_loader.load()
    pandoc_bin = ConfigLoader.resolve_tool_binary(settings.tools.pandoc_bin, _PANDOC_CANDIDATES)
    if not pandoc_bin:
        raise ExporterError(
            "未检测到可用的 pandoc 可执行文件，请在系统安装 Pandoc 或在配置中指定 tools.pandoc_bin"
        )

    export_dir = require_export_dir(settings, config_loader.config_path)
    ref_docx_target = require_reference_docx_path(settings, config_loader.config_path)
    timeout_sec = settings.export.chrome_timeout_seconds
    _ = allowed_figures_dir

    ref_docx_path = ensure_reference_docx(
        ref_docx_target, pandoc_bin, timeout_seconds=timeout_sec
    )

    safe_stem = sanitize_filename_stem(stem_raw)
    download_name = f"{safe_stem}.docx"
    output_path = (export_dir / f"{safe_stem}_{uuid.uuid4().hex[:8]}.docx").resolve()
    if not output_path.is_relative_to(export_dir.resolve()):
        raise ExporterError("非法的导出目标路径，已拦截潜在路径穿越")

    with tempfile.TemporaryDirectory(prefix=tmp_prefix) as tmp_dir:
        work_dir = Path(tmp_dir)
        md_content = md_builder(work_dir)
        md_path = work_dir / "source.md"
        md_path.write_text(md_content, encoding="utf-8")
        _run_pandoc_to_docx(
            pandoc_bin=pandoc_bin,
            input_md_path=md_path,
            work_dir=work_dir,
            reference_docx_path=ref_docx_path,
            output_docx_path=output_path,
            timeout_seconds=timeout_sec,
        )

    return ExportArtifact(
        file_path=output_path,
        media_type=_DOCX_MEDIA_TYPE,
        download_name=download_name,
        warnings=warnings,
    )


def export_knowledge_docx(
    config_loader: ConfigLoader,
    db: DatabaseManager,
    guide_id: str,
) -> ExportArtifact:
    """将六大板块知识点讲义导出为包含原生 OMML 公式的 Word (.docx) 文档。"""
    settings = config_loader.load()
    allowed_figures_dir = require_figures_dir(settings, config_loader.config_path)
    guide_data, warnings = build_knowledge_export_data(
        db, guide_id, allowed_figures_dir=allowed_figures_dir
    )
    return _export_pandoc_docx_document(
        config_loader,
        stem_raw=f"{guide_data['unit_title']}_知识点讲义",
        tmp_prefix="le_kg_docx_",
        allowed_figures_dir=allowed_figures_dir,
        warnings=warnings,
        md_builder=lambda work_dir: _build_knowledge_docx_markdown(
            guide_data,
            work_dir=work_dir,
            warnings=warnings,
            allowed_figures_dir=allowed_figures_dir,
        ),
    )


def export_topic_review_docx(
    config_loader: ConfigLoader,
    db: DatabaseManager,
    review_id: str,
) -> ExportArtifact:
    """将跨单元总复习专题讲义导出为包含原生 OMML 公式的 Word (.docx) 文档。"""
    settings = config_loader.load()
    allowed_figures_dir = require_figures_dir(settings, config_loader.config_path)
    review_data, warnings = build_topic_review_export_data(
        db, review_id, allowed_figures_dir=allowed_figures_dir
    )
    return _export_pandoc_docx_document(
        config_loader,
        stem_raw=f"{review_data['title']}_总复习专题",
        tmp_prefix="le_tr_docx_",
        allowed_figures_dir=allowed_figures_dir,
        warnings=warnings,
        md_builder=lambda work_dir: _build_topic_review_docx_markdown(
            review_data,
            work_dir=work_dir,
            warnings=warnings,
            allowed_figures_dir=allowed_figures_dir,
        ),
    )
