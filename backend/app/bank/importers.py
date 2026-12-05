"""天津历年真题多格式批量解析器（支持 JSON / Markdown / Pandoc DOCX / PyMuPDF PDF）。"""

from __future__ import annotations

import json
import re
import subprocess
import tempfile
from pathlib import Path
from typing import Any, Literal

import pymupdf

from app.bank.models import (
    VALID_SOURCE_ORIGINS,
    normalize_bank_options,
    normalize_bank_tags,
)

ImportFormat = Literal["json", "md", "docx", "pdf"]
VALID_IMPORT_FORMATS: frozenset[str] = frozenset({"json", "md", "docx", "pdf"})

# Pandoc 转 Markdown 时可能转义题号后的点号（如 1\.）
_PANDOC_ESCAPED_NUM_RE = re.compile(r"^(\s*\d{1,3})\\\.")
# 识别 Markdown 标题行或纯文本大题号行（如 "## 一、选择题"、"一、选择题"）
_SECTION_HEADING_RE = re.compile(
    r"^\s*(?:#{1,6}\s+(.+)|[一二三四五六七八九十]+[、.．]\s*(.+))\s*$"
)
_SEPARATOR_LINE_RE = re.compile(r"^\s*(?:-{3,}|={3,}|\*{3,})\s*$")
# 识别题号起头（支持 "1. "、"2、"、"第3题："，避免误匹配小数 "1.5" 或小问 "(1)"）
_QUESTION_START_RE = re.compile(
    r"^\s*(?:第\s*(?P<zh_no>\d{1,3})\s*题\s*[:：.]?\s*|(?P<num_no>\d{1,3})\s*[.、．]\s+(?!\d))"
)
# 剥离题干开头的行内题型前缀（如 "（填空题）"、"[单选题]"）
_INLINE_TYPE_TAG_RE = re.compile(r"^\s*[（(\[【]([^）)\]】]{2,12})[）)\]】]\s*")
# 分离答案、解析、评分细则、考点、难度与题型字段标记
_FIELD_MARKER_RE = re.compile(
    r"(?:^|(?<=\s))"
    r"(?:"
    r"(?:【|\[)\s*(?P<bracket_key>参考答案|标准答案|答案|试题解析|名师解析|思路点拨|解析|评分细则|评分标准|得分点|核心考点|考查知识点|知识点|考点|题目难度|难度|题型)\s*(?:】|\])\s*[:：]?"
    r"|"
    r"(?:\*\*|__)?\s*(?P<colon_key>参考答案|标准答案|答案|试题解析|名师解析|思路点拨|解析|评分细则|评分标准|得分点|核心考点|考查知识点|知识点|考点|题目难度|难度|题型)\s*(?:\*\*|__)?\s*[:：]\s*(?:\*\*|__)?"
    r")"
)
# 匹配题干后的选项标号（支持独立行或同行多列排版）
_OPTION_TOKEN_RE = re.compile(
    r"(?:^|(?<=[\s）\)。．.]))"
    r"(?:[-*]\s+)?"
    r"(?:\(([A-H])\)|([A-H])[.、．])"
    r"\s*"
)
# 清理 PDF 提取文本中的孤立页码行
_PDF_PAGE_FOOTER_RE = re.compile(
    r"^\s*(?:第\s*\d+\s*页(?:\s*/\s*共\s*\d+\s*页)?|-\s*\d+\s*-)\s*$"
)

_QUESTION_TYPE_MAP: list[tuple[tuple[str, ...], str]] = [
    (("多选", "多项选择", "multi_choice"), "multi_choice"),
    (("单选", "单项选择", "选择", "single_choice"), "single_choice"),
    (("填空", "fill_blank"), "fill_blank"),
    (("判断", "正误", "true_false"), "true_false"),
    (("计算", "口算", "解方程", "calculation"), "calculation"),
    (("听力", "listening"), "listening_choice"),
    (("阅读理解", "reading"), "reading_comprehension"),
    (("完形", "cloze"), "cloze"),
    (("写作", "作文", "书面表达", "writing"), "writing"),
    (("解答", "简答", "应用", "实验", "论述", "问答", "综合", "short_answer"), "short_answer"),
]


def _normalize_question_type(
    raw_type: str | None,
    fallback: str | None = None,
    *,
    allow_unknown: bool = False,
) -> str | None:
    """将中文或英文题型描述映射为 LearnEasy 规范 question_type 枚举。"""
    text = (raw_type or "").strip()
    if text:
        lowered = text.lower()
        for keywords, canonical in _QUESTION_TYPE_MAP:
            if any(kw in lowered for kw in keywords):
                return canonical
        if allow_unknown:
            return text
        return fallback
    return fallback


def _extract_first_str(mapping: dict[str, Any], keys: tuple[str, ...], default: str = "") -> str:
    """按优先级从字典提取首个非空字符串值。"""
    for key in keys:
        if key not in mapping:
            continue
        val = mapping[key]
        if val is None or isinstance(val, bool):
            continue
        text = str(val).strip()
        if text:
            return text
    return default


def _split_options_from_stem(body_text: str) -> tuple[str, list[str]]:
    """从题干区段识别连续递进选项序列 (A, B, ...)，剥离并返回 (纯题干, 选项列表)。"""
    matches = list(_OPTION_TOKEN_RE.finditer(body_text))
    if len(matches) < 2:
        return body_text.strip(), []

    # 寻找由 'A' 起始且字母顺序连续 (A->B->C...) 的选项序列
    best_sequence: list[re.Match[str]] = []
    for start_idx, m in enumerate(matches):
        letter = (m.group(1) or m.group(2) or "").upper()
        if letter != "A":
            continue
        seq = [m]
        expected_ord = ord("B")
        for nxt in matches[start_idx + 1 :]:
            nxt_letter = (nxt.group(1) or nxt.group(2) or "").upper()
            if ord(nxt_letter) == expected_ord:
                seq.append(nxt)
                expected_ord += 1
        if len(seq) >= 2:
            best_sequence = seq
            break

    if len(best_sequence) < 2:
        return body_text.strip(), []

    first_start = best_sequence[0].start()
    stem_part = body_text[:first_start].strip()
    # 清理行尾可能残留的列表前缀符号
    stem_part = re.sub(r"[-*]\s*$", "", stem_part).strip()
    if not stem_part:
        return body_text.strip(), []

    options: list[str] = []
    for idx, match in enumerate(best_sequence):
        letter = (match.group(1) or match.group(2) or "").upper()
        content_start = match.end()
        content_end = (
            best_sequence[idx + 1].start() if idx + 1 < len(best_sequence) else len(body_text)
        )
        raw_opt = body_text[content_start:content_end].strip()
        raw_opt = re.sub(r"\s+", " ", raw_opt)
        options.append(f"{letter}. {raw_opt}" if raw_opt else letter)

    return stem_part, options


def _strip_trailing_bold_markers(text: str) -> str:
    """清理多字段同行切分后尾部残留的 Markdown 加粗星号或下划线。"""
    cleaned = text.strip()
    cleaned = re.sub(r"\s*(?:\*\*|__)\s*$", "", cleaned).strip()
    return cleaned


def _parse_single_markdown_block(
    block_lines: list[str],
    *,
    section_type_hint: str | None,
) -> dict[str, Any] | None:
    """从单个题目文本块中拆解出题干、选项、答案、解析、评分细则、考点与题型。"""
    raw_block = "\n".join(block_lines).strip()
    if not raw_block:
        return None

    # 剥离外部大题编号（如 "1. "、"2、"）
    q_match = _QUESTION_START_RE.match(raw_block)
    if q_match:
        raw_block = raw_block[q_match.end() :].strip()

    if not raw_block:
        return None

    explicit_type: str | None = None
    type_tag_match = _INLINE_TYPE_TAG_RE.match(raw_block)
    if type_tag_match:
        mapped = _normalize_question_type(type_tag_match.group(1))
        if mapped:
            explicit_type = mapped
            raw_block = raw_block[type_tag_match.end() :].strip()

    field_matches = list(_FIELD_MARKER_RE.finditer(raw_block))
    if field_matches:
        body_part = _strip_trailing_bold_markers(raw_block[: field_matches[0].start()])
    else:
        body_part = raw_block

    answer_md = ""
    analysis_md = ""
    scoring_rubric_md = ""
    difficulty = "medium"
    knowledge_tags: list[str] = []

    for idx, fm in enumerate(field_matches):
        key_name = (fm.group("bracket_key") or fm.group("colon_key") or "").strip()
        val_start = fm.end()
        val_end = field_matches[idx + 1].start() if idx + 1 < len(field_matches) else len(raw_block)
        val_text = _strip_trailing_bold_markers(raw_block[val_start:val_end])

        if key_name in {"参考答案", "标准答案", "答案"}:
            answer_md = val_text
        elif key_name in {"试题解析", "名师解析", "思路点拨", "解析"}:
            analysis_md = val_text
        elif key_name in {"评分细则", "评分标准", "得分点"}:
            scoring_rubric_md = val_text
        elif key_name in {"核心考点", "考查知识点", "知识点", "考点"}:
            knowledge_tags = normalize_bank_tags(val_text)
        elif key_name in {"题目难度", "难度"} and val_text:
            difficulty = val_text
        elif key_name == "题型" and val_text:
            explicit_type = _normalize_question_type(val_text, explicit_type)

    stem_md, options = _split_options_from_stem(body_part)
    if not stem_md:
        return None

    # 推断最终题型
    inferred_type = explicit_type or section_type_hint
    if not inferred_type:
        if len(options) >= 2:
            compact_ans = re.sub(r"[^A-Za-z]", "", answer_md)
            inferred_type = "multi_choice" if len(compact_ans) > 1 else "single_choice"
        else:
            inferred_type = "short_answer"

    return {
        "question_type": inferred_type,
        "difficulty": difficulty,
        "stem_md": stem_md,
        "options": options,
        "answer_md": answer_md,
        "analysis_md": analysis_md,
        "scoring_rubric_md": scoring_rubric_md,
        "knowledge_tags": knowledge_tags,
    }


def _parse_markdown_questions(md_text: str) -> list[dict[str, Any]]:
    """将规范 Markdown 真题文本拆分为结构化题目字典列表。"""
    normalized_text = md_text.replace("\r\n", "\n").replace("\r", "\n")
    raw_lines = normalized_text.split("\n")

    blocks: list[tuple[list[str], str | None]] = []
    current_lines: list[str] = []
    current_section_type: str | None = None
    block_section_type: str | None = None
    current_q_no: int | None = None
    in_post_stem = False
    in_sub_list = False
    prev_was_blank = True

    def _flush_current() -> None:
        nonlocal current_lines, current_q_no, in_post_stem, in_sub_list
        if current_lines:
            blocks.append((current_lines, block_section_type))
            current_lines = []
        current_q_no = None
        in_post_stem = False
        in_sub_list = False

    for raw_line in raw_lines:
        # 还原 Pandoc 转义的数字点号（如 "1\. " -> "1. "）
        line = _PANDOC_ESCAPED_NUM_RE.sub(r"\1.", raw_line)
        stripped = line.strip()

        if not stripped:
            if current_lines:
                current_lines.append("")
            prev_was_blank = True
            in_sub_list = False
            continue

        if _SEPARATOR_LINE_RE.match(stripped):
            _flush_current()
            prev_was_blank = True
            continue

        # 仅在未进入具体题目或已有空行间隔的 Markdown 标题/大题行更新章节题型上下文
        sec_match = _SECTION_HEADING_RE.match(stripped)
        if sec_match and (not current_lines or stripped.startswith("#") or prev_was_blank):
            heading_text = (sec_match.group(1) or sec_match.group(2) or "").strip()
            inferred = _normalize_question_type(heading_text)
            if inferred is not None:
                current_section_type = inferred
            # 只有明确是大题标题（含 # 或已知大题号关键词）时才切分上一题
            if stripped.startswith("#") or inferred is not None:
                _flush_current()
                prev_was_blank = True
                continue

        # 判断是否为新题起始行
        q_start = _QUESTION_START_RE.match(line)
        if q_start and not line.startswith(("    ", "\t")):
            raw_no = q_start.group("zh_no") or q_start.group("num_no")
            q_no = int(raw_no)
            is_explicit_zh = q_start.group("zh_no") is not None

            is_new_question = False
            if not current_lines:
                is_new_question = True
            elif is_explicit_zh:
                is_new_question = True
            elif not in_post_stem:
                # 仍在题干阶段遇到新编号（如无空行直接写下一题）
                if current_q_no is None or q_no > current_q_no:
                    is_new_question = True
            else:
                # 已处于答案/解析阶段：防误切解析内的 "1. ... 2. ..." 子步骤列表
                if in_sub_list:
                    is_new_question = False
                elif current_q_no is not None and q_no <= current_q_no:
                    in_sub_list = True
                    is_new_question = False
                elif prev_was_blank or (current_q_no is not None and q_no == current_q_no + 1):
                    is_new_question = True

            if is_new_question:
                _flush_current()
                current_q_no = q_no
                block_section_type = current_section_type
                current_lines = [line]
                in_post_stem = False
                in_sub_list = False
                prev_was_blank = False
                continue

        if current_lines:
            # 检测当前行是否进入答案/解析/评分标准阶段
            if _FIELD_MARKER_RE.search(line):
                in_post_stem = True
                in_sub_list = False
            current_lines.append(line)

        prev_was_blank = False

    _flush_current()

    parsed_items: list[dict[str, Any]] = []
    for lines, sec_type in blocks:
        item = _parse_single_markdown_block(lines, section_type_hint=sec_type)
        if item is not None:
            parsed_items.append(item)
    return parsed_items


def _parse_json_questions(raw_bytes: bytes) -> list[dict[str, Any]]:
    """解析 JSON 格式真题载荷（支持数组或 {"questions": [...]} 包装）。"""
    try:
        text = raw_bytes.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise ValueError(f"JSON 导入文件 UTF-8 解码失败: {exc}") from exc

    try:
        payload = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ValueError(f"JSON 导入文件语法无效: {exc}") from exc

    if isinstance(payload, list):
        raw_list = payload
    elif isinstance(payload, dict):
        candidate = payload.get("questions")
        if candidate is None:
            candidate = payload.get("items")
        if not isinstance(candidate, list):
            raise ValueError("JSON 导入对象必须包含 'questions' 数组字段")
        raw_list = candidate
    else:
        raise ValueError("JSON 导入载荷根节点必须为题目数组或包含 'questions' 的对象")

    parsed_items: list[dict[str, Any]] = []
    for idx, entry in enumerate(raw_list, start=1):
        if not isinstance(entry, dict):
            raise ValueError(f"JSON 第 {idx} 条记录必须为对象")
        options = normalize_bank_options(
            entry.get("options") if entry.get("options") is not None else entry.get("choices")
        )
        raw_qtype = _extract_first_str(entry, ("question_type", "type"))
        inferred_type = _normalize_question_type(raw_qtype, allow_unknown=True)
        if not inferred_type:
            inferred_type = "single_choice" if len(options) >= 2 else "short_answer"

        parsed_items.append(
            {
                "stage": _extract_first_str(entry, ("stage",)),
                "grade": _extract_first_str(entry, ("grade",)),
                "subject": _extract_first_str(entry, ("subject",)),
                "publisher_version": _extract_first_str(entry, ("publisher_version",)),
                "unit_tag": _extract_first_str(entry, ("unit_tag",)),
                "source_origin": _extract_first_str(entry, ("source_origin",)),
                "exam_year": _extract_first_str(entry, ("exam_year",)),
                "district": _extract_first_str(entry, ("district",)),
                "question_type": inferred_type,
                "difficulty": _extract_first_str(entry, ("difficulty",), default="medium"),
                "stem_md": _extract_first_str(entry, ("stem_md", "stem", "question", "content")),
                "options": options,
                "answer_md": _extract_first_str(entry, ("answer_md", "answer")),
                "analysis_md": _extract_first_str(entry, ("analysis_md", "analysis", "explanation")),
                "scoring_rubric_md": _extract_first_str(
                    entry, ("scoring_rubric_md", "scoring_rubric", "rubric")
                ),
                "knowledge_tags": normalize_bank_tags(
                    entry.get("knowledge_tags")
                    if entry.get("knowledge_tags") is not None
                    else entry.get("tags")
                ),
            }
        )
    return parsed_items


def _convert_docx_to_markdown(
    raw_bytes: bytes,
    *,
    pandoc_bin: str | None,
    timeout_seconds: float | None,
) -> str:
    """调用本机配置路径的 Pandoc 将 .docx 字节流转换为 Markdown 文本。"""
    if not pandoc_bin:
        raise ValueError(
            "未检测到可用的 pandoc 可执行文件，请在系统安装 Pandoc 或在配置中指定 tools.pandoc_bin"
        )

    with tempfile.TemporaryDirectory(prefix="le_bank_docx_") as tmp_dir:
        docx_path = Path(tmp_dir) / "input_exam.docx"
        docx_path.write_bytes(raw_bytes)
        cmd = [
            pandoc_bin,
            str(docx_path),
            "-f",
            "docx",
            "-t",
            "markdown+tex_math_dollars",
            "--wrap=none",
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
            raise ValueError(f"调用 Pandoc 解析 Word 真题超时: {exc}") from exc
        except OSError as exc:
            raise ValueError(f"执行 Pandoc 解析 Word 真题失败: {exc}") from exc

    if proc.returncode != 0:
        raise ValueError(
            f"Pandoc 解析 .docx 真题失败（退出码 {proc.returncode}）: {proc.stderr.strip()}"
        )
    md_text = proc.stdout.strip()
    if not md_text:
        raise ValueError("Word (.docx) 文档未能提取出任何有效文本内容")
    return md_text


def _extract_pdf_text_layer(raw_bytes: bytes) -> str:
    """使用 PyMuPDF 提取文本型 PDF 的文本层并清理孤立页码行。"""
    try:
        doc = pymupdf.open(stream=raw_bytes, filetype="pdf")
    except Exception as exc:
        raise ValueError(f"无法打开导入的 PDF 文件，请确认文件未损坏: {exc}") from exc

    try:
        if doc.page_count <= 0:
            raise ValueError("导入的 PDF 文件不包含任何页面")
        page_texts: list[str] = []
        for page in doc:
            raw_page_text = page.get_text("text") or ""
            cleaned_lines = [
                line
                for line in raw_page_text.splitlines()
                if not _PDF_PAGE_FOOTER_RE.match(line)
            ]
            joined = "\n".join(cleaned_lines).strip()
            if joined:
                page_texts.append(joined)
    finally:
        doc.close()

    full_text = "\n\n".join(page_texts).strip()
    if not full_text:
        raise ValueError(
            "PDF 未包含可提取的文本层（可能为纯扫描图片版），请先通过 OCR/视觉解析或转为 Markdown/Word 后再导入"
        )
    return full_text


def parse_real_exam_payload(
    fmt: ImportFormat,
    raw_bytes: bytes,
    *,
    max_import_batch: int,
    stage: str,
    grade: str = "",
    subject: str,
    exam_year: str = "",
    district: str = "天津",
    publisher_version: str = "",
    unit_tag: str = "",
    pandoc_bin: str | None = None,
    pandoc_timeout_seconds: float | None = None,
) -> list[dict[str, Any]]:
    """按指定格式解析天津真题批量载荷，并校验单批上限后注入缺省元数据。"""
    clean_fmt = (fmt or "").strip().lower()
    if clean_fmt not in VALID_IMPORT_FORMATS:
        raise ValueError(
            f"不支持的真题导入格式 '{fmt}'，仅支持 {sorted(VALID_IMPORT_FORMATS)}"
        )
    if not isinstance(raw_bytes, (bytes, bytearray)) or len(raw_bytes) == 0:
        raise ValueError("导入文件内容为空，无法解析真题")

    raw_bytes_obj = bytes(raw_bytes)
    if clean_fmt == "json":
        parsed = _parse_json_questions(raw_bytes_obj)
    elif clean_fmt == "md":
        try:
            md_text = raw_bytes_obj.decode("utf-8-sig")
        except UnicodeDecodeError as exc:
            raise ValueError(f"Markdown 导入文件 UTF-8 解码失败: {exc}") from exc
        parsed = _parse_markdown_questions(md_text)
    elif clean_fmt == "docx":
        md_text = _convert_docx_to_markdown(
            raw_bytes_obj,
            pandoc_bin=pandoc_bin,
            timeout_seconds=pandoc_timeout_seconds,
        )
        parsed = _parse_markdown_questions(md_text)
    else:
        pdf_text = _extract_pdf_text_layer(raw_bytes_obj)
        parsed = _parse_markdown_questions(pdf_text)

    if not parsed:
        raise ValueError(f"未能从 {clean_fmt.upper()} 文件中识别出任何有效题目，请检查题号与排版格式")

    if len(parsed) > max_import_batch:
        raise ValueError(
            f"单批导入题目数量 ({len(parsed)}) 超过配置上限 ({max_import_batch})，请拆分后分批导入"
        )

    enriched: list[dict[str, Any]] = []
    for entry in parsed:
        origin = str(entry.get("source_origin") or "").strip().lower()
        if origin not in VALID_SOURCE_ORIGINS:
            origin = "tj_real_exam"
        enriched.append(
            {
                "stage": entry.get("stage") or stage,
                "grade": entry.get("grade") or grade,
                "subject": entry.get("subject") or subject,
                "publisher_version": entry.get("publisher_version") or publisher_version,
                "unit_tag": entry.get("unit_tag") or unit_tag,
                "source_origin": origin,
                "exam_year": entry.get("exam_year") or exam_year,
                "district": entry.get("district") or district,
                "question_type": entry.get("question_type") or "short_answer",
                "difficulty": entry.get("difficulty") or "medium",
                "stem_md": entry.get("stem_md") or "",
                "options": entry.get("options") or [],
                "answer_md": entry.get("answer_md") or "",
                "analysis_md": entry.get("analysis_md") or "",
                "scoring_rubric_md": entry.get("scoring_rubric_md") or "",
                "knowledge_tags": entry.get("knowledge_tags") or [],
            }
        )
    return enriched
