"""Markdown 导出器与共用导出视图构建器（含 Review Focus #3 学生卷严格防泄题剥离）。"""

from __future__ import annotations

import json
import re
import uuid
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from app.config.loader import ConfigLoader, resolve_config_relative_path
from app.config.models import AppSettings
from app.db.connection import DatabaseManager
from app.diagram.sanitizer import SVGSanitizationError, sanitize_svg
from app.exam.models import (
    fetch_exam_figures_map,
    load_exam_record_with_units,
    row_to_figure_asset_dict,
    row_to_group_dict,
    row_to_question_dict,
)
from app.exporter.latex_utils import normalize_and_validate_latex
from app.knowledge.models import KnowledgeSections

ExportFormat = Literal["pdf", "docx", "md"]
ExamVariant = Literal["student", "teacher"]

VALID_EXPORT_FORMATS: frozenset[str] = frozenset({"pdf", "docx", "md"})
VALID_EXAM_VARIANTS: frozenset[str] = frozenset({"student", "teacher"})

_STAGE_LABELS: dict[str, str] = {
    "primary": "小学",
    "junior": "初中",
    "senior": "高中",
}
_EXAM_TYPE_LABELS: dict[str, str] = {
    "unit": "单元检测",
    "monthly": "月度测试",
    "midterm": "期中考试",
    "final": "期末考试",
}
_DIFFICULTY_LABELS: dict[str, str] = {
    "easy": "基础",
    "medium": "中等",
    "hard": "偏难",
}
_CHINESE_NUMERALS: tuple[str, ...] = (
    "一",
    "二",
    "三",
    "四",
    "五",
    "六",
    "七",
    "八",
    "九",
    "十",
    "十一",
    "十二",
)

# 客观题/填空题型无需在题干下方附加大量作答留白行
_OBJECTIVE_QUESTION_TYPES: frozenset[str] = frozenset(
    {
        "single_choice",
        "multi_choice",
        "listening_choice",
        "true_false",
        "fill_blank",
        "cloze",
    }
)
# 写作/书面表达类主观题使用 essay 留白行数配置
_ESSAY_QUESTION_TYPES: frozenset[str] = frozenset({"writing", "essay", "composition"})


class ExporterError(RuntimeError):
    """文档导出工具链缺失、配置异常、目标不存在或渲染失败时抛出的业务异常。"""


@dataclass
class ExportArtifact:
    """导出结果元数据与磁盘产物描述对象。"""

    file_path: Path
    media_type: str
    download_name: str
    warnings: list[str] = field(default_factory=list)


def sanitize_filename_stem(raw_name: str, fallback: str = "learneasy_export") -> str:
    """清理文件名中的路径分隔符、控制字符与非法符号，防止路径穿越并保留中文可读性。"""
    cleaned = re.sub(r'[\\/:*?"<>|\x00-\x1f\x7f]+', "_", (raw_name or "").strip())
    cleaned = re.sub(r"\s+", "_", cleaned).strip("._ ")
    if not cleaned:
        return fallback
    return cleaned[:80]


def format_score(score: float) -> str:
    """格式化分值：整数分值不带 .0，小数分值保留有效小数位。"""
    rounded = round(float(score), 2)
    if abs(rounded - round(rounded)) < 1e-6:
        return str(int(round(rounded)))
    return f"{rounded:g}"


def chinese_section_numeral(index: int) -> str:
    """将从 0 开始的大题索引转换为中文编号（一、二、三……）。"""
    if 0 <= index < len(_CHINESE_NUMERALS):
        return _CHINESE_NUMERALS[index]
    return str(index + 1)


def require_export_dir(settings: AppSettings, config_path: Path) -> Path:
    """从配置读取并校验导出输出目录（严禁源码硬编码）。"""
    raw = (settings.paths.export_dir or "").strip()
    if not raw:
        raise ExporterError("缺少配置 paths.export_dir，请在配置文件或环境变量中指定导出目录")
    target = resolve_config_relative_path(raw, config_path, must_exist=False)
    target.mkdir(parents=True, exist_ok=True)
    return target


def require_katex_asset_dir(settings: AppSettings, config_path: Path) -> Path:
    """从配置读取并严格校验离线 KaTeX 静态资源目录及核心文件完整性（严禁硬编码或外网回退）。"""
    raw = (settings.export.katex_asset_dir or "").strip()
    if not raw:
        raise ExporterError("缺少导出配置 export.katex_asset_dir，请在配置文件或环境变量中指定离线 KaTeX 目录")
    asset_dir = resolve_config_relative_path(raw, config_path, must_exist=True)
    if not asset_dir.is_dir():
        raise ExporterError(f"离线 KaTeX 资源目录不存在: {asset_dir}")

    required_files = [
        asset_dir / "katex.min.css",
        asset_dir / "katex.min.js",
        asset_dir / "contrib" / "auto-render.min.js",
    ]
    for fpath in required_files:
        if not fpath.is_file():
            raise ExporterError(f"离线 KaTeX 资源不完整，缺少必要文件: {fpath}")

    fonts_dir = asset_dir / "fonts"
    if not fonts_dir.is_dir() or not any(fonts_dir.iterdir()):
        raise ExporterError(f"离线 KaTeX 字体目录缺失或为空: {fonts_dir}")
    return asset_dir


def require_reference_docx_path(settings: AppSettings, config_path: Path) -> Path:
    """从配置读取并校验 Word 样式参考模板路径（严禁硬编码）。"""
    raw = (settings.export.reference_docx_path or "").strip()
    if not raw:
        raise ExporterError("缺少导出配置 export.reference_docx_path，请在配置文件或环境变量中指定模板路径")
    return resolve_config_relative_path(raw, config_path, must_exist=False)


def require_blank_lines_short_answer(settings: AppSettings) -> int:
    """从配置读取一般主观解答题的作答留白行数（严禁硬编码）。"""
    val = settings.export.blank_lines_short_answer
    if val is None:
        raise ExporterError("缺少导出配置 export.blank_lines_short_answer，请在配置文件或环境变量中指定")
    if int(val) < 0:
        raise ExporterError(f"导出配置 export.blank_lines_short_answer 不能为负数，当前为: {val}")
    return int(val)


def require_blank_lines_essay(settings: AppSettings) -> int:
    """从配置读取书面表达/作文题的作答留白行数（严禁硬编码）。"""
    val = settings.export.blank_lines_essay
    if val is None:
        raise ExporterError("缺少导出配置 export.blank_lines_essay，请在配置文件或环境变量中指定")
    if int(val) < 0:
        raise ExporterError(f"导出配置 export.blank_lines_essay 不能为负数，当前为: {val}")
    return int(val)


def require_chrome_timeout_seconds(settings: AppSettings) -> int:
    """从配置读取无头 Chrome 打印超时秒数（严禁硬编码）。"""
    val = settings.export.chrome_timeout_seconds
    if val is None:
        raise ExporterError("缺少导出配置 export.chrome_timeout_seconds，请在配置文件或环境变量中指定")
    if int(val) < 1:
        raise ExporterError(f"导出配置 export.chrome_timeout_seconds 必须大于等于 1，当前为: {val}")
    return int(val)


def resolve_question_blank_lines(
    question_type: str,
    *,
    short_answer_lines: int,
    essay_lines: int,
) -> int:
    """根据题型决定学生卷预留作答空行数。"""
    qt = (question_type or "").strip().lower()
    if qt in _OBJECTIVE_QUESTION_TYPES:
        return 0
    if qt in _ESSAY_QUESTION_TYPES or "writing" in qt or "essay" in qt:
        return essay_lines
    return short_answer_lines


def _validate_and_filter_figures(
    raw_figures: list[dict[str, Any]],
    *,
    context_label: str,
    warnings: list[str],
) -> list[dict[str, Any]]:
    """过滤并消毒配图资产列表：SVG 重新校验消毒，文件图验证磁盘存在性，异常仅告警不崩溃。"""
    valid: list[dict[str, Any]] = []
    for fig in raw_figures:
        source_type = str(fig.get("source_type") or "").strip().lower()
        caption = str(fig.get("caption") or "").strip()
        try:
            width_percent = int(fig.get("width_percent") or 60)
        except (TypeError, ValueError):
            width_percent = 60
        width_percent = max(10, min(100, width_percent))
        fig_id = str(fig.get("id") or uuid.uuid4().hex)

        if source_type == "svg" or (str(fig.get("svg_content") or "").strip() and not str(fig.get("file_path") or "").strip()):
            raw_svg = str(fig.get("svg_content") or "")
            try:
                clean_svg = sanitize_svg(raw_svg)
            except SVGSanitizationError as exc:
                warnings.append(f"{context_label} SVG 配图未通过安全校验已跳过: {exc}")
                continue
            valid.append(
                {
                    "id": fig_id,
                    "source_type": "svg",
                    "file_path": "",
                    "svg_content": clean_svg,
                    "caption": caption,
                    "width_percent": width_percent,
                }
            )
            continue

        file_path_str = str(fig.get("file_path") or "").strip()
        if not file_path_str:
            warnings.append(f"{context_label} 配图资产 {fig_id} 缺少文件路径，已跳过")
            continue
        file_path = Path(file_path_str)
        if not file_path.is_file():
            warnings.append(f"{context_label} 配图文件不存在: {file_path}，已跳过")
            continue

        if file_path.suffix.lower() == ".svg":
            try:
                clean_svg = sanitize_svg(file_path.read_text(encoding="utf-8"))
            except Exception as exc:
                warnings.append(f"{context_label} 本地 SVG 文件校验失败已跳过: {exc}")
                continue
            valid.append(
                {
                    "id": fig_id,
                    "source_type": "svg",
                    "file_path": "",
                    "svg_content": clean_svg,
                    "caption": caption,
                    "width_percent": width_percent,
                }
            )
            continue

        valid.append(
            {
                "id": fig_id,
                "source_type": source_type or "upload",
                "file_path": str(file_path.resolve()),
                "svg_content": "",
                "caption": caption,
                "width_percent": width_percent,
            }
        )
    return valid


def _normalize_field_with_label(
    raw_text: str,
    label: str,
    warnings: list[str],
) -> str:
    """规范化单个字段文本中的 LaTeX 定界符，并将未闭合告警附带位置标签汇总。"""
    normalized, field_warnings = normalize_and_validate_latex(raw_text)
    for w in field_warnings:
        warnings.append(f"{label}：{w}")
    return normalized


def _sanitize_question_for_export(
    q: dict[str, Any],
    *,
    is_teacher: bool,
    warnings: list[str],
) -> dict[str, Any]:
    """构建单题导出字典。学生卷严格物理剥离答案、解析、评分点、考点标签与审校备注（Review Focus #3）。"""
    q_no = int(q["question_no"])
    stem_md = _normalize_field_with_label(
        str(q.get("stem_md") or ""), f"第 {q_no} 题题干", warnings
    )
    options = [
        _normalize_field_with_label(str(opt), f"第 {q_no} 题选项 {idx}", warnings)
        for idx, opt in enumerate(q.get("options") or [], start=1)
    ]
    figures = _validate_and_filter_figures(
        list(q.get("figure_assets") or []),
        context_label=f"第 {q_no} 题",
        warnings=warnings,
    )

    if is_teacher:
        answer_md = _normalize_field_with_label(
            str(q.get("answer_md") or ""), f"第 {q_no} 题标准答案", warnings
        )
        analysis_md = _normalize_field_with_label(
            str(q.get("analysis_md") or ""), f"第 {q_no} 题分步解析", warnings
        )
        scoring_rubric_md = _normalize_field_with_label(
            str(q.get("scoring_rubric_md") or ""), f"第 {q_no} 题评分标准", warnings
        )
        knowledge_tags = list(q.get("knowledge_tags") or [])
    else:
        # 学生卷严禁泄题：物理置空所有教师专用字段
        answer_md = ""
        analysis_md = ""
        scoring_rubric_md = ""
        knowledge_tags = []

    return {
        "id": str(q["id"]),
        "question_no": q_no,
        "question_type": str(q["question_type"]),
        "score": float(q["score"]),
        "score_text": format_score(float(q["score"])),
        "difficulty": str(q.get("difficulty") or "medium"),
        "difficulty_label": _DIFFICULTY_LABELS.get(str(q.get("difficulty") or ""), "中等"),
        "stem_md": stem_md,
        "options": options,
        "answer_md": answer_md,
        "analysis_md": analysis_md,
        "scoring_rubric_md": scoring_rubric_md,
        "knowledge_tags": knowledge_tags,
        "figure_status": str(q.get("figure_status") or "none"),
        "figure_hint": str(q.get("figure_hint") or "") if is_teacher else "",
        "figure_assets": figures,
    }


def build_exam_export_data(
    db: DatabaseManager,
    exam_id: str,
    variant: ExamVariant,
) -> tuple[dict[str, Any], list[str]]:
    """从数据库加载完整试卷结构并按 student / teacher 执行安全剥离与 LaTeX 规范化。"""
    clean_variant = (variant or "").strip()
    if clean_variant not in VALID_EXAM_VARIANTS:
        raise ExporterError(
            f"不支持的试卷导出版本 '{variant}'，仅允许 student 或 teacher"
        )
    is_teacher = clean_variant == "teacher"

    clean_id = (exam_id or "").strip()
    if not clean_id:
        raise ExporterError("试卷 ID 不能为空")

    try:
        exam_record = load_exam_record_with_units(db, clean_id)
    except ValueError as exc:
        raise ExporterError(str(exc)) from exc

    with db.connect() as conn:
        group_rows = conn.execute(
            """
            SELECT * FROM exam_question_groups
            WHERE exam_id = ?
            ORDER BY section_index ASC, sort_order ASC, rowid ASC
            """,
            (clean_id,),
        ).fetchall()
        question_rows = conn.execute(
            """
            SELECT * FROM exam_questions
            WHERE exam_id = ?
            ORDER BY section_index ASC, sort_order ASC, question_no ASC, rowid ASC
            """,
            (clean_id,),
        ).fetchall()
        q_ids = [str(r["id"]) for r in question_rows]
        g_ids = [str(r["id"]) for r in group_rows]
        q_figs, g_figs = fetch_exam_figures_map(conn, q_ids, g_ids)

    questions = [
        row_to_question_dict(r, q_figs.get(str(r["id"]), [])) for r in question_rows
    ]
    children_by_group: dict[str, list[dict[str, Any]]] = {}
    for q in questions:
        if q["group_id"] is not None:
            children_by_group.setdefault(q["group_id"], []).append(q)
    for child_list in children_by_group.values():
        child_list.sort(key=lambda item: (item["sort_order"], item["question_no"]))

    groups = [
        row_to_group_dict(
            r,
            g_figs.get(str(r["id"]), []),
            questions=children_by_group.get(str(r["id"]), []),
        )
        for r in group_rows
    ]

    blueprint = exam_record["blueprint"]
    section_indices = sorted(
        {idx for idx in range(len(blueprint.sections))}
        | {g["section_index"] for g in groups}
        | {q["section_index"] for q in questions}
    )

    warnings: list[str] = []
    export_sections: list[dict[str, Any]] = []
    for sec_idx in section_indices:
        bp_sec = blueprint.sections[sec_idx] if 0 <= sec_idx < len(blueprint.sections) else None
        sec_title = bp_sec.title if bp_sec is not None else ""
        sec_instructions = bp_sec.instructions if bp_sec is not None else ""

        top_items: list[tuple[int, int, dict[str, Any]]] = []
        for q in questions:
            if q["section_index"] == sec_idx and q["group_id"] is None:
                if not sec_title:
                    sec_title = q["section_title"]
                sanitized_q = _sanitize_question_for_export(
                    q, is_teacher=is_teacher, warnings=warnings
                )
                top_items.append(
                    (
                        q["sort_order"],
                        0,
                        {"kind": "question", "question": sanitized_q},
                    )
                )

        for g in groups:
            if g["section_index"] == sec_idx:
                if not sec_title:
                    sec_title = g["section_title"]
                grp_title = str(g.get("title") or "").strip()
                grp_label = grp_title or f"第 {sec_idx + 1} 大题材料题组"
                material_md = _normalize_field_with_label(
                    str(g.get("material_md") or ""), f"{grp_label} 共享材料", warnings
                )
                # Review Focus #3：学生卷物理剥离英语听力原文脚本
                listening_script_md = (
                    _normalize_field_with_label(
                        str(g.get("listening_script_md") or ""),
                        f"{grp_label} 听力原文",
                        warnings,
                    )
                    if is_teacher
                    else ""
                )
                grp_figures = _validate_and_filter_figures(
                    list(g.get("figure_assets") or []),
                    context_label=grp_label,
                    warnings=warnings,
                )
                sanitized_children = [
                    _sanitize_question_for_export(child, is_teacher=is_teacher, warnings=warnings)
                    for child in g.get("questions") or []
                ]
                top_items.append(
                    (
                        g["sort_order"],
                        1,
                        {
                            "kind": "group",
                            "group": {
                                "id": str(g["id"]),
                                "group_type": str(g["group_type"]),
                                "title": grp_title,
                                "material_md": material_md,
                                "listening_script_md": listening_script_md,
                                "figure_assets": grp_figures,
                            },
                            "questions": sanitized_children,
                        },
                    )
                )

        top_items.sort(key=lambda entry: (entry[0], entry[1]))
        rendered_items = [entry[2] for entry in top_items]

        sec_total = 0.0
        for item in rendered_items:
            if item["kind"] == "question":
                sec_total += float(item["question"]["score"])
            else:
                sec_total += sum(float(cq["score"]) for cq in item["questions"])
        if sec_total <= 0 and bp_sec is not None:
            sec_total = float(bp_sec.effective_total_score)

        export_sections.append(
            {
                "section_index": sec_idx,
                "numeral": chinese_section_numeral(sec_idx),
                "section_title": sec_title or f"第 {chinese_section_numeral(sec_idx)} 部分",
                "instructions": _normalize_field_with_label(
                    sec_instructions, f"大题 {sec_idx + 1} 说明", warnings
                ),
                "section_total_score": sec_total,
                "section_total_score_text": format_score(sec_total),
                "items": rendered_items,
            }
        )

    spec_rows: list[dict[str, Any]] = []
    if is_teacher:
        for spec in exam_record.get("spec_table") or []:
            spec_rows.append(
                {
                    "item_no": spec.item_no,
                    "section_title": spec.section_title,
                    "question_type": spec.question_type,
                    "knowledge_point": spec.knowledge_point,
                    "ability_level": spec.ability_level,
                    "difficulty_label": _DIFFICULTY_LABELS.get(spec.difficulty, spec.difficulty),
                    "score_text": format_score(spec.score),
                }
            )

    payload = {
        "id": clean_id,
        "title": str(exam_record["title"]),
        "stage": str(exam_record["stage"]),
        "stage_label": _STAGE_LABELS.get(str(exam_record["stage"]), str(exam_record["stage"])),
        "grade": str(exam_record["grade"]),
        "subject": str(exam_record["subject"]),
        "exam_type": str(exam_record["exam_type"]),
        "exam_type_label": _EXAM_TYPE_LABELS.get(
            str(exam_record["exam_type"]), str(exam_record["exam_type"])
        ),
        "total_score": float(exam_record["total_score"]),
        "total_score_text": format_score(float(exam_record["total_score"])),
        "duration_minutes": int(exam_record["duration_minutes"]),
        "variant": clean_variant,
        "variant_label": "教师答案解析卷" if is_teacher else "学生空白卷",
        "is_teacher": is_teacher,
        "sections": export_sections,
        "spec_table": spec_rows,
    }
    return payload, warnings


def build_knowledge_export_data(
    db: DatabaseManager,
    guide_id: str,
) -> tuple[dict[str, Any], list[str]]:
    """从数据库加载知识点六大板块讲义、单元/教材元信息与挂接配图并规范化 LaTeX。"""
    clean_id = (guide_id or "").strip()
    if not clean_id:
        raise ExporterError("讲义 ID 不能为空")

    with db.connect() as conn:
        row = conn.execute(
            """
            SELECT
                kg.*,
                u.title AS unit_title,
                u.start_page AS start_page,
                u.end_page AS end_page,
                t.title AS textbook_title,
                t.stage AS stage,
                t.grade AS grade,
                t.term AS term,
                t.subject AS subject,
                t.publisher_version AS publisher_version
            FROM knowledge_guides kg
            INNER JOIN textbook_units u ON u.id = kg.unit_id
            INNER JOIN textbooks t ON t.id = kg.textbook_id
            WHERE kg.id = ?
            """,
            (clean_id,),
        ).fetchone()
        if row is None:
            raise ExporterError(f"知识点讲义不存在: {clean_id}")

        fig_rows = conn.execute(
            """
            SELECT * FROM figure_assets
            WHERE owner_type = 'knowledge' AND owner_id = ?
            ORDER BY created_at ASC, rowid ASC
            """,
            (clean_id,),
        ).fetchall()

    raw_sections = json.loads(str(row["sections_json"] or "{}"))
    sections = KnowledgeSections.model_validate(raw_sections)
    warnings: list[str] = []

    core_points = []
    for idx, pt in enumerate(sections.core_points, start=1):
        core_points.append(
            {
                "title": _normalize_field_with_label(pt.title, f"核心知识点 {idx} 标题", warnings),
                "summary": _normalize_field_with_label(pt.summary, f"核心知识点 {idx} 摘要", warnings),
                "detail_md": _normalize_field_with_label(pt.detail_md, f"核心知识点 {idx} 详情", warnings),
                "page_refs": list(pt.page_refs),
            }
        )

    key_difficulties = []
    for idx, item in enumerate(sections.key_difficulties, start=1):
        norm_item: dict[str, Any] = {}
        for k, v in item.items():
            if k == "page_refs" and isinstance(v, list):
                norm_item[k] = list(v)
            elif isinstance(v, str):
                norm_item[k] = _normalize_field_with_label(v, f"重难点 {idx}.{k}", warnings)
            else:
                norm_item[k] = v
        key_difficulties.append(norm_item)

    common_pitfalls = []
    for idx, item in enumerate(sections.common_pitfalls, start=1):
        norm_item = {}
        for k, v in item.items():
            if isinstance(v, str):
                norm_item[k] = _normalize_field_with_label(v, f"易错点 {idx}.{k}", warnings)
            else:
                norm_item[k] = v
        common_pitfalls.append(norm_item)

    worked_examples = []
    for idx, ex in enumerate(sections.worked_examples, start=1):
        worked_examples.append(
            {
                "title": _normalize_field_with_label(ex.title, f"典型例题 {idx} 标题", warnings),
                "problem_md": _normalize_field_with_label(ex.problem_md, f"典型例题 {idx} 题干", warnings),
                "hint_md": _normalize_field_with_label(ex.hint_md, f"典型例题 {idx} 点拨", warnings),
                "solution_md": _normalize_field_with_label(ex.solution_md, f"典型例题 {idx} 解答", warnings),
                "variation_md": _normalize_field_with_label(ex.variation_md, f"典型例题 {idx} 变式", warnings),
            }
        )

    tianjin_exam_tips = [
        _normalize_field_with_label(tip, f"天津考情提示 {idx}", warnings)
        for idx, tip in enumerate(sections.tianjin_exam_tips, start=1)
    ]

    raw_figures = [row_to_figure_asset_dict(r) for r in fig_rows]
    figures = _validate_and_filter_figures(
        raw_figures, context_label="知识点讲义", warnings=warnings
    )

    payload = {
        "id": clean_id,
        "textbook_id": str(row["textbook_id"]),
        "unit_id": str(row["unit_id"]),
        "unit_title": str(row["unit_title"]),
        "start_page": int(row["start_page"]),
        "end_page": int(row["end_page"]),
        "textbook_title": str(row["textbook_title"]),
        "stage": str(row["stage"]),
        "stage_label": _STAGE_LABELS.get(str(row["stage"]), str(row["stage"])),
        "grade": str(row["grade"]),
        "term": str(row["term"]),
        "subject": str(row["subject"]),
        "publisher_version": str(row["publisher_version"]),
        "granularity": str(row["granularity"]),
        "granularity_label": "单元整合讲义" if str(row["granularity"]) == "unit" else "课节精讲讲义",
        "version": int(row["version"]),
        "updated_at": str(row["updated_at"]),
        "sections": {
            "mindmap_mermaid": sections.mindmap_mermaid,
            "core_points": core_points,
            "key_difficulties": key_difficulties,
            "common_pitfalls": common_pitfalls,
            "worked_examples": worked_examples,
            "tianjin_exam_tips": tianjin_exam_tips,
        },
        "figure_assets": figures,
    }
    return payload, warnings


def _register_markdown_asset(
    fig: dict[str, Any],
    collected_assets: list[dict[str, Any]],
    index: int,
) -> str:
    """为 Markdown 导出登记配图资产并返回相对路径 `assets/...`。"""
    fig_id = sanitize_filename_stem(str(fig.get("id") or f"fig_{index}"), fallback=f"fig_{index}")
    if fig["source_type"] == "svg":
        filename = f"fig_{index:02d}_{fig_id[:12]}.svg"
    else:
        ext = Path(fig["file_path"]).suffix.lower() or ".png"
        filename = f"fig_{index:02d}_{fig_id[:12]}{ext}"
    rel_path = f"assets/{filename}"
    collected_assets.append(
        {
            "rel_path": rel_path,
            "source_type": fig["source_type"],
            "file_path": fig["file_path"],
            "svg_content": fig["svg_content"],
        }
    )
    return rel_path


def _render_question_markdown_lines(
    q: dict[str, Any],
    *,
    is_teacher: bool,
    collected_assets: list[dict[str, Any]],
) -> list[str]:
    """将单道题目渲染为规范 Markdown 行列表（学生卷严禁出现答案/解析/评分点）。"""
    lines: list[str] = []
    lines.append(f"**{q['question_no']}.** （{q['score_text']} 分）{q['stem_md']}")
    lines.append("")

    if q["options"]:
        for opt in q["options"]:
            lines.append(f"- {opt}")
        lines.append("")

    for fig in q["figure_assets"]:
        rel_path = _register_markdown_asset(fig, collected_assets, len(collected_assets) + 1)
        caption = fig["caption"] or "配图"
        lines.append(f"![{caption}]({rel_path})")
        lines.append("")

    if not q["figure_assets"] and q["figure_status"] == "needs_manual_image":
        if is_teacher and q["figure_hint"]:
            lines.append(f"> **【待补充配图说明】** {q['figure_hint']}")
            lines.append("")
        else:
            lines.append("> *[此处预留配图位置]*")
            lines.append("")

    if is_teacher:
        if q["answer_md"]:
            lines.append(f"> **【标准答案】** {q['answer_md']}")
        if q["analysis_md"]:
            lines.append(f"> **【分步解析】** {q['analysis_md']}")
        if q["scoring_rubric_md"]:
            lines.append(f"> **【评分标准】** {q['scoring_rubric_md']}")
        if q["knowledge_tags"]:
            lines.append(f"> **【考点标签】** {'、'.join(q['knowledge_tags'])}")
        lines.append(f"> **【题目难度】** {q['difficulty_label']}")
        lines.append("")

    return lines


def render_exam_markdown_bundle(exam_data: dict[str, Any]) -> tuple[str, list[dict[str, Any]]]:
    """将安全剥离后的试卷导出模型渲染为规范 Markdown 与配图资产清单。"""
    is_teacher = bool(exam_data["is_teacher"])
    collected_assets: list[dict[str, Any]] = []
    lines: list[str] = [
        f"# {exam_data['title']}（{exam_data['variant_label']}）",
        "",
        (
            f"> 学段：{exam_data['stage_label']} | 年级：{exam_data['grade'] or '通用'} | "
            f"学科：{exam_data['subject']} | 类型：{exam_data['exam_type_label']} | "
            f"满分：{exam_data['total_score_text']} 分 | 考试时间：{exam_data['duration_minutes']} 分钟"
        ),
        "",
    ]

    if not is_teacher:
        lines.append("学校：__________ 班级：__________ 姓名：__________ 考号：__________")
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
                lines.extend(
                    _render_question_markdown_lines(
                        item["question"],
                        is_teacher=is_teacher,
                        collected_assets=collected_assets,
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
                    rel_path = _register_markdown_asset(
                        fig, collected_assets, len(collected_assets) + 1
                    )
                    caption = fig["caption"] or "材料配图"
                    lines.append(f"![{caption}]({rel_path})")
                    lines.append("")
                if is_teacher and grp["listening_script_md"]:
                    lines.append("> **【听力原文脚本】**")
                    for script_line in grp["listening_script_md"].splitlines():
                        lines.append(f"> {script_line}")
                    lines.append("")
                for sub_q in item["questions"]:
                    lines.extend(
                        _render_question_markdown_lines(
                            sub_q,
                            is_teacher=is_teacher,
                            collected_assets=collected_assets,
                        )
                    )

    return "\n".join(lines).rstrip() + "\n", collected_assets


KNOWLEDGE_STRUCTURED_FIELD_LABELS: tuple[tuple[str, str], ...] = (
    ("difficulty_analysis", "难点剖析"),
    ("breakthrough_method", "突破方法"),
    ("misconception", "常见误区"),
    ("correction", "纠偏指南"),
    ("pitfall_tip", "避坑提示"),
    ("description", "说明"),
)


def format_knowledge_structured_item_md(
    item: dict[str, Any],
    *,
    default_title: str = "要点",
) -> list[str]:
    """将重难点/易错点字典渲染为规范中文字段标签与 P{p} 页码格式的 Markdown 条目。"""
    title = str(item.get("title") or item.get("topic") or default_title).strip()
    refs = item.get("page_refs")
    ref_suffix = ""
    if isinstance(refs, list) and refs:
        ref_suffix = "（教材页码：" + ", ".join(f"P{p}" for p in refs) + "）"
    lines = [f"### {title}{ref_suffix}", ""]

    rendered_keys = {"title", "topic", "page_refs"}
    for key, label in KNOWLEDGE_STRUCTURED_FIELD_LABELS:
        val = item.get(key)
        if val not in (None, "", []):
            text = "；".join(str(v) for v in val) if isinstance(val, list) else str(val)
            lines.append(f"- **{label}**：{text.strip()}")
            rendered_keys.add(key)

    for key, val in item.items():
        if key in rendered_keys or val in (None, "", []):
            continue
        text = "；".join(str(v) for v in val) if isinstance(val, list) else str(val)
        lines.append(f"- **{key}**：{text.strip()}")
    lines.append("")
    return lines


def render_knowledge_markdown_bundle(
    guide_data: dict[str, Any],
) -> tuple[str, list[dict[str, Any]]]:
    """将六大板块知识点讲义渲染为规范 Markdown + LaTeX + Mermaid 源码。"""
    secs = guide_data["sections"]
    collected_assets: list[dict[str, Any]] = []
    lines: list[str] = [
        f"# {guide_data['unit_title']} — 知识点与重难点精讲",
        "",
        (
            f"> 教材：{guide_data['textbook_title']}（{guide_data['publisher_version']}） | "
            f"学段：{guide_data['stage_label']} | 年级：{guide_data['grade']} | 学科：{guide_data['subject']} | "
            f"页码：P{guide_data['start_page']}-P{guide_data['end_page']} | "
            f"粒度：{guide_data['granularity_label']}（v{guide_data['version']}）"
        ),
        "",
        "## 一、知识脉络导图",
        "",
        "```mermaid",
        secs["mindmap_mermaid"],
        "```",
        "",
        "## 二、核心知识点精讲",
        "",
    ]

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
    if secs["worked_examples"]:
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
    else:
        lines.append("暂无典型例题。")
        lines.append("")

    lines.append("## 六、天津考情与命题提示")
    lines.append("")
    if secs["tianjin_exam_tips"]:
        for tip in secs["tianjin_exam_tips"]:
            lines.append(f"- {tip}")
        lines.append("")
    else:
        lines.append("暂无考情提示。")
        lines.append("")

    if guide_data["figure_assets"]:
        lines.append("## 补充配图资料")
        lines.append("")
        for fig in guide_data["figure_assets"]:
            rel_path = _register_markdown_asset(fig, collected_assets, len(collected_assets) + 1)
            caption = fig["caption"] or "讲义配图"
            lines.append(f"![{caption}]({rel_path})")
            lines.append("")

    return "\n".join(lines).rstrip() + "\n", collected_assets


def _write_markdown_or_zip_artifact(
    *,
    export_dir: Path,
    base_name: str,
    md_text: str,
    assets: list[dict[str, Any]],
    warnings: list[str],
) -> ExportArtifact:
    """无图时直接写出单 .md 文件；含图片/SVG 时自动打包为含 assets/ 相对路径的 .zip 归档。"""
    safe_stem = sanitize_filename_stem(base_name)
    unique_tag = uuid.uuid4().hex[:8]

    if not assets:
        download_name = f"{safe_stem}.md"
        target_path = (export_dir / f"{safe_stem}_{unique_tag}.md").resolve()
        if not target_path.is_relative_to(export_dir.resolve()):
            raise ExporterError("非法的导出目标路径，已拦截潜在路径穿越")
        target_path.write_text(md_text, encoding="utf-8")
        return ExportArtifact(
            file_path=target_path,
            media_type="text/markdown; charset=utf-8",
            download_name=download_name,
            warnings=warnings,
        )

    download_name = f"{safe_stem}.zip"
    target_path = (export_dir / f"{safe_stem}_{unique_tag}.zip").resolve()
    if not target_path.is_relative_to(export_dir.resolve()):
        raise ExporterError("非法的导出目标路径，已拦截潜在路径穿越")

    with zipfile.ZipFile(target_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(f"{safe_stem}.md", md_text.encode("utf-8"))
        for asset in assets:
            rel_path = str(asset["rel_path"]).lstrip("/")
            if asset["source_type"] == "svg":
                zf.writestr(rel_path, str(asset["svg_content"]).encode("utf-8"))
            else:
                zf.write(Path(asset["file_path"]), arcname=rel_path)

    return ExportArtifact(
        file_path=target_path,
        media_type="application/zip",
        download_name=download_name,
        warnings=warnings,
    )


def export_exam_markdown(
    config_loader: ConfigLoader,
    db: DatabaseManager,
    exam_id: str,
    variant: ExamVariant,
) -> ExportArtifact:
    """将试卷导出为规范 Markdown（无图单 .md，有图自动打包 .zip）。"""
    settings = config_loader.load()
    export_dir = require_export_dir(settings, config_loader.config_path)
    exam_data, warnings = build_exam_export_data(db, exam_id, variant)
    md_text, assets = render_exam_markdown_bundle(exam_data)
    base_name = f"{exam_data['title']}_{exam_data['variant_label']}"
    return _write_markdown_or_zip_artifact(
        export_dir=export_dir,
        base_name=base_name,
        md_text=md_text,
        assets=assets,
        warnings=warnings,
    )


def export_knowledge_markdown(
    config_loader: ConfigLoader,
    db: DatabaseManager,
    guide_id: str,
) -> ExportArtifact:
    """将六大板块知识点讲义导出为规范 Markdown（无图单 .md，有图自动打包 .zip）。"""
    settings = config_loader.load()
    export_dir = require_export_dir(settings, config_loader.config_path)
    guide_data, warnings = build_knowledge_export_data(db, guide_id)
    md_text, assets = render_knowledge_markdown_bundle(guide_data)
    base_name = f"{guide_data['unit_title']}_知识点讲义"
    return _write_markdown_or_zip_artifact(
        export_dir=export_dir,
        base_name=base_name,
        md_text=md_text,
        assets=assets,
        warnings=warnings,
    )
