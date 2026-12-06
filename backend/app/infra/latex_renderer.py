"""LaTeX 定界符规范化与校验、安全 Markdown-to-HTML 渲染及离线 Mermaid 树解析工具。"""

from __future__ import annotations

import html
import re
import uuid
from typing import Any

# 匹配多反引号行内代码起止
_INLINE_CODE_RE = re.compile(r"(`+)([^`\n]+?)\1")
_BR_TAG_RE = re.compile(r"(?i)<br\s*/?>")
_MERMAID_EDGE_RE = re.compile(r"^\s*([A-Za-z0-9_]+)(?:[\[\(\{>]+([^\]\)\}]*)[\]\)\}]+)?\s*(?:-->|---|\.-+->|==>)\s*(?:\|[^|]*\|\s*)?([A-Za-z0-9_]+)(?:[\[\(\{>]+([^\]\)\}]*)[\]\)\}]+)?")
_MERMAID_NODE_RE = re.compile(r"^\s*([A-Za-z0-9_]+)\s*[\[\(\{>]+([^\]\)\}]*)[\]\)\}]+\s*$")


def _strip_quotes(text: str) -> str:
    """去除 Mermaid 节点标签两侧的成对引号。"""
    cleaned = text.strip()
    if len(cleaned) >= 2 and cleaned[0] == cleaned[-1] and cleaned[0] in ('"', "'"):
        return cleaned[1:-1].strip()
    return cleaned


def normalize_and_validate_latex(text: str) -> tuple[str, list[str]]:
    """规范化 LaTeX 定界符（\\(...\\)->$...$、\\[...\\]->$$...$$）并检测未闭合定界符返回告警列表。

    设计目标（Review Focus #2）：
    1. 自动忽略 Markdown 代码块（```...```）与行内代码（`...`）内的美元符或括号；
    2. 正确识别转义美元符 `\\$` 与双反斜杠换行 `\\\\`，避免 `\\\\)` 误判为 `\\)`；
    3. 去掉数学定界符内侧紧邻的多余首尾空白，保证 Pandoc `tex_math_dollars` 稳定识别为 OMML 公式；
    4. 遇任何未闭合、嵌套冲突或孤立闭合符时，返回清晰中文告警且绝不抛异常崩溃。
    """
    if text is None:
        return "", []
    source = str(text)
    if not source:
        return "", []

    warnings: list[str] = []
    out: list[str] = []

    mode: str | None = None  # None | "inline_dollar" | "display_dollar" | "paren" | "bracket"
    math_buf: list[str] = []
    math_start_idx = 0

    idx = 0
    length = len(source)

    def _flush_unclosed_math() -> None:
        nonlocal mode
        if mode is None:
            return
        if mode == "inline_dollar":
            warnings.append("检测到未闭合的行内 LaTeX 定界符 '$'")
            out.append("$")
        elif mode == "display_dollar":
            warnings.append("检测到未闭合的块级 LaTeX 定界符 '$$'")
            out.append("$$")
        elif mode == "paren":
            warnings.append("检测到未闭合的行内 LaTeX 定界符 '\\('")
            out.append(r"\(")
        elif mode == "bracket":
            warnings.append("检测到未闭合的块级 LaTeX 定界符 '\\['")
            out.append(r"\[")
        out.extend(math_buf)
        math_buf.clear()
        mode = None

    while idx < length:
        ch = source[idx]

        # 非数学模式下原样跳过 Markdown 代码块与行内代码
        if mode is None and ch == "`":
            if source.startswith("```", idx):
                end_fence = source.find("```", idx + 3)
                if end_fence != -1:
                    out.append(source[idx : end_fence + 3])
                    idx = end_fence + 3
                    continue
            else:
                tick_count = 1
                while idx + tick_count < length and source[idx + tick_count] == "`":
                    tick_count += 1
                closing_ticks = "`" * tick_count
                end_tick = source.find(closing_ticks, idx + tick_count)
                if end_tick != -1 and "\n" not in source[idx + tick_count : end_tick]:
                    out.append(source[idx : end_tick + tick_count])
                    idx = end_tick + tick_count
                    continue

        # 精确处理反斜杠序列：双反斜杠 \\ 优先作为整体消费，防 \\) 误判为 \)
        if ch == "\\" and idx + 1 < length:
            nxt = source[idx + 1]
            if nxt == "\\":
                token = "\\\\"
                if mode is None:
                    out.append(token)
                else:
                    math_buf.append(token)
                idx += 2
                continue

            if nxt == "$":
                token = r"\$"
                if mode is None:
                    out.append(token)
                else:
                    math_buf.append(token)
                idx += 2
                continue

            if nxt == "(":
                if mode is None:
                    mode = "paren"
                    math_buf.clear()
                    math_start_idx = idx
                elif mode == "paren":
                    warnings.append("检测到重复嵌套的行内 LaTeX 定界符 '\\('")
                    math_buf.append(r"\(")
                else:
                    warnings.append("在未闭合的数学公式内检测到冲突的 '\\(' 定界符")
                    math_buf.append(r"\(")
                idx += 2
                continue

            if nxt == ")":
                if mode == "paren":
                    raw_inner = "".join(math_buf)
                    inner = raw_inner.strip()
                    if not inner:
                        warnings.append("检测到空内容的行内 LaTeX 公式 '\\(\\)'")
                        out.append(r"\(\)")
                    else:
                        out.append(f"${inner}$")
                    math_buf.clear()
                    mode = None
                elif mode is None:
                    warnings.append("检测到孤立的闭合定界符 '\\)'（缺少对应的 '\\('）")
                    out.append(r"\)")
                else:
                    warnings.append("在非 '\\(...\\)' 公式内检测到不匹配的 '\\)' 定界符")
                    math_buf.append(r"\)")
                idx += 2
                continue

            if nxt == "[":
                if mode is None:
                    mode = "bracket"
                    math_buf.clear()
                    math_start_idx = idx
                elif mode == "bracket":
                    warnings.append("检测到重复嵌套的块级 LaTeX 定界符 '\\['")
                    math_buf.append(r"\[")
                else:
                    warnings.append("在未闭合的数学公式内检测到冲突的 '\\[' 定界符")
                    math_buf.append(r"\[")
                idx += 2
                continue

            if nxt == "]":
                if mode == "bracket":
                    raw_inner = "".join(math_buf)
                    inner = raw_inner.strip()
                    if not inner:
                        warnings.append("检测到空内容的块级 LaTeX 公式 '\\[\\]'")
                        out.append(r"\[\]")
                    elif "\n" in inner:
                        out.append(f"$$\n{inner}\n$$")
                    else:
                        out.append(f"$${inner}$$")
                    math_buf.clear()
                    mode = None
                elif mode is None:
                    warnings.append("检测到孤立的闭合定界符 '\\]'（缺少对应的 '\\['）")
                    out.append(r"\]")
                else:
                    warnings.append("在非 '\\[...\\]' 公式内检测到不匹配的 '\\]' 定界符")
                    math_buf.append(r"\]")
                idx += 2
                continue

            # 普通 LaTeX 转义序列（如 \frac、\left 等）
            token = source[idx : idx + 2]
            if mode is None:
                out.append(token)
            else:
                math_buf.append(token)
            idx += 2
            continue

        # 处理美元符号 $ 与 $$
        if ch == "$":
            is_double = idx + 1 < length and source[idx + 1] == "$"
            if is_double:
                if mode is None:
                    mode = "display_dollar"
                    math_buf.clear()
                    math_start_idx = idx
                elif mode == "display_dollar":
                    raw_inner = "".join(math_buf)
                    inner = raw_inner.strip()
                    if not inner:
                        warnings.append("检测到空内容的块级 LaTeX 公式 '$$$$'")
                        out.append("$$" + raw_inner + "$$")
                    elif "\n" in inner:
                        out.append(f"$$\n{inner}\n$$")
                    else:
                        out.append(f"$${inner}$$")
                    math_buf.clear()
                    mode = None
                elif mode == "inline_dollar":
                    warnings.append("行内 LaTeX 定界符 '$' 未闭合便遇到 '$$'")
                    out.append("$")
                    out.extend(math_buf)
                    math_buf.clear()
                    mode = "display_dollar"
                    math_start_idx = idx
                else:
                    warnings.append("在未闭合的 LaTeX 公式内遇到冲突定界符 '$$'")
                    math_buf.append("$$")
                idx += 2
                continue

            # 单个 $
            if mode is None:
                mode = "inline_dollar"
                math_buf.clear()
                math_start_idx = idx
            elif mode == "inline_dollar":
                raw_inner = "".join(math_buf)
                inner = raw_inner.strip()
                if not inner:
                    warnings.append("检测到空内容的行内 LaTeX 公式 '$ $'")
                    out.append("$" + raw_inner + "$")
                else:
                    out.append(f"${inner}$")
                math_buf.clear()
                mode = None
            elif mode == "display_dollar":
                warnings.append("块级 LaTeX 定界符 '$$' 内出现单个未匹配 '$'")
                math_buf.append("$")
            else:
                warnings.append("在未闭合的 '\\(...\\)' 或 '\\[...\\]' 公式内遇到冲突定界符 '$'")
                math_buf.append("$")
            idx += 1
            continue

        if mode is None:
            out.append(ch)
        else:
            math_buf.append(ch)
        idx += 1

    # 扫描结束时检查未闭合定界符，绝不抛异常崩溃
    if mode is not None:
        _ = math_start_idx
        _flush_unclosed_math()

    return "".join(out), warnings


def _protect_math_segments(text: str) -> tuple[str, dict[str, str]]:
    """在 Markdown 转 HTML 前提取并占位保护全部数学公式与代码片段，避免下划线或星号被误解析为强调标签。"""
    placeholders: dict[str, str] = {}
    out: list[str] = []
    idx = 0
    length = len(text)

    def _alloc_token(raw_val: str, *, is_code: bool = False) -> str:
        key = f"LEARNEASYMATH{uuid.uuid4().hex}TOK"
        if is_code:
            placeholders[key] = raw_val
        else:
            # 数学公式文本经过 HTML 实体转义后插入 DOM，浏览器解析 textContent 会完整还原给 KaTeX
            placeholders[key] = html.escape(raw_val, quote=False)
        return key

    while idx < length:
        ch = text[idx]

        # 保护行内代码
        if ch == "`" and not text.startswith("```", idx):
            end_tick = text.find("`", idx + 1)
            if end_tick != -1 and "\n" not in text[idx:end_tick]:
                code_inner = html.escape(text[idx + 1 : end_tick], quote=True)
                out.append(_alloc_token(f"<code>{code_inner}</code>", is_code=True))
                idx = end_tick + 1
                continue

        # 跳过转义美元符：生成独立 DOM 元素节点并通过 ignoredClasses 阻断 KaTeX 跨边界拼接
        if ch == "\\" and idx + 1 < length and text[idx + 1] in ("$", "\\"):
            if text[idx + 1] == "$":
                out.append(_alloc_token('<span class="literal-dollar">$</span>', is_code=True))
                idx += 2
                continue
            out.append(text[idx : idx + 2])
            idx += 2
            continue

        # 保护 $$...$$ 块级公式
        if text.startswith("$$", idx):
            pos = idx + 2
            found_end = -1
            while pos < length:
                if text[pos] == "\\" and pos + 1 < length:
                    pos += 2
                    continue
                if text.startswith("$$", pos):
                    found_end = pos
                    break
                pos += 1
            if found_end != -1:
                raw_formula = text[idx : found_end + 2]
                out.append(_alloc_token(raw_formula, is_code=False))
                idx = found_end + 2
                continue

        # 保护 $...$ 行内公式
        if ch == "$":
            pos = idx + 1
            found_end = -1
            while pos < length:
                if text[pos] == "\\" and pos + 1 < length:
                    pos += 2
                    continue
                if text[pos] == "$":
                    found_end = pos
                    break
                pos += 1
            if found_end != -1:
                raw_formula = text[idx : found_end + 1]
                out.append(_alloc_token(raw_formula, is_code=False))
                idx = found_end + 1
                continue

        out.append(ch)
        idx += 1

    return "".join(out), placeholders


def _format_inline_markdown(raw_line: str) -> str:
    """将单行/内联文本安全转为 HTML（保留 LaTeX 公式、转义 HTML 标签并渲染加粗/斜体/代码）。"""
    protected, placeholders = _protect_math_segments(raw_line)
    escaped = html.escape(protected, quote=True)

    # 先转换粗体与斜体
    escaped = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", escaped)
    escaped = re.sub(r"(?<!\*)\*([^*\n]+?)\*(?!\*)", r"<em>\1</em>", escaped)
    # 还原占位符
    for token, replacement in placeholders.items():
        escaped = escaped.replace(token, replacement)
    return escaped


def _split_top_level_segments(normalized: str) -> list[tuple[str, str]]:
    """最高优先级切分顶级代码块与单行/跨行 $$...$$ 块级公式，防止多行公式被逐行破坏。"""
    segments: list[tuple[str, str]] = []
    md_buf: list[str] = []
    idx = 0
    length = len(normalized)

    def _flush_md() -> None:
        if md_buf:
            chunk = "".join(md_buf)
            if chunk:
                segments.append(("markdown", chunk))
            md_buf.clear()

    while idx < length:
        ch = normalized[idx]

        # 1. 行首多行代码围栏（跳过内部 $$ 检测）
        is_line_start = idx == 0 or normalized[idx - 1] == "\n"
        if is_line_start and normalized.startswith("```", idx):
            end_fence = normalized.find("```", idx + 3)
            if end_fence != -1:
                _flush_md()
                segments.append(("code_fence", normalized[idx : end_fence + 3]))
                idx = end_fence + 3
                continue

        # 2. 行内反引号代码（跳过内部 $$ 检测）
        if ch == "`":
            tick_count = 1
            while idx + tick_count < length and normalized[idx + tick_count] == "`":
                tick_count += 1
            closing_ticks = "`" * tick_count
            end_tick = normalized.find(closing_ticks, idx + tick_count)
            if end_tick != -1 and "\n" not in normalized[idx + tick_count : end_tick]:
                md_buf.append(normalized[idx : end_tick + tick_count])
                idx = end_tick + tick_count
                continue

        # 3. 跳过反斜杠转义（\\ 与 \$），防止误判为 $$ 起止
        if ch == "\\" and idx + 1 < length:
            md_buf.append(normalized[idx : idx + 2])
            idx += 2
            continue

        # 4. 完整识别单行或跨行 $$...$$ 块级公式
        if normalized.startswith("$$", idx):
            pos = idx + 2
            found_end = -1
            while pos < length:
                if normalized[pos] == "\\" and pos + 1 < length:
                    pos += 2
                    continue
                if normalized.startswith("$$", pos):
                    found_end = pos
                    break
                pos += 1
            if found_end != -1:
                _flush_md()
                segments.append(("math_block", normalized[idx : found_end + 2]))
                idx = found_end + 2
                continue

        md_buf.append(ch)
        idx += 1

    _flush_md()
    return segments


def _is_md_table_separator(line: str) -> bool:
    t = line.strip()
    if "|" not in t or "-" not in t:
        return False
    parts = [c.strip() for c in t.strip("|").split("|")]
    return len(parts) >= 2 and all(bool(re.fullmatch(r":?-{2,}:?", c)) for c in parts)


def _split_md_table_row(line: str) -> list[str]:
    """按竖线安全切分 Markdown 表格单元格（忽略行内公式 $...$、行内代码 `...` 与转义 \\| 内的竖线）。"""
    trimmed = line.strip()
    if trimmed.startswith("|"):
        trimmed = trimmed[1:]
    if trimmed.endswith("|") and not trimmed.endswith("\\|"):
        trimmed = trimmed[:-1]
    cells: list[str] = []
    buf: list[str] = []
    in_math = False
    in_code = False
    i = 0
    n = len(trimmed)
    while i < n:
        ch = trimmed[i]
        if ch == "\\" and i + 1 < n:
            if not in_code and not in_math and trimmed[i + 1] == "|":
                buf.append("|")
            else:
                buf.append(trimmed[i : i + 2])
            i += 2
            continue
        if ch == "`" and not in_math:
            in_code = not in_code
            buf.append(ch)
            i += 1
            continue
        if ch == "$" and not in_code:
            in_math = not in_math
            buf.append(ch)
            i += 1
            continue
        if ch == "|" and not in_math and not in_code:
            cells.append("".join(buf).strip())
            buf.clear()
            i += 1
            continue
        buf.append(ch)
        i += 1
    cells.append("".join(buf).strip())
    return cells


def _render_markdown_chunk(chunk: str) -> list[str]:
    """将已剥离顶级 $$...$$ 与独立代码围栏的普通 Markdown 片段渲染为 HTML 块列表。"""
    lines = chunk.splitlines()
    blocks: list[str] = []
    idx = 0
    total = len(lines)

    while idx < total:
        stripped = lines[idx].strip()
        if not stripped:
            idx += 1
            continue

        # 1. 未被顶级截获的嵌套/尾随代码围栏兜底处理
        if stripped.startswith("```"):
            lang = stripped[3:].strip()
            code_lines: list[str] = []
            idx += 1
            while idx < total and not lines[idx].strip().startswith("```"):
                code_lines.append(lines[idx])
                idx += 1
            if idx < total:
                idx += 1
            code_html = html.escape("\n".join(code_lines))
            cls = f' class="language-{html.escape(lang)}"' if lang else ""
            blocks.append(f"<pre><code{cls}>{code_html}</code></pre>")
            continue

        # 2. Markdown 表格（兼容有/无首尾竖线、带列对齐、防公式 $|x|$ 误切列、统一补齐列宽）
        if "|" in stripped and idx + 1 < total and _is_md_table_separator(lines[idx + 1]):
            header_cells = _split_md_table_row(stripped)
            sep_cells = [c.strip() for c in lines[idx + 1].strip().strip("|").split("|")]
            aligns: list[str] = []
            for col_i in range(len(header_cells)):
                spec = sep_cells[col_i] if col_i < len(sep_cells) else ""
                if spec.startswith(":") and spec.endswith(":"):
                    aligns.append("center")
                elif spec.endswith(":"):
                    aligns.append("right")
                elif spec.startswith(":"):
                    aligns.append("left")
                else:
                    aligns.append("center")
            idx += 2
            body_rows: list[list[str]] = []
            while idx < total and lines[idx].strip() and "|" in lines[idx]:
                body_rows.append(_split_md_table_row(lines[idx]))
                idx += 1
            col_count = max(len(header_cells), *(len(r) for r in body_rows)) if body_rows else len(header_cells)
            while len(header_cells) < col_count:
                header_cells.append("")
            while len(aligns) < col_count:
                aligns.append("center")
            ths = "".join(
                f'<th style="text-align:{aligns[ci]}">{_format_inline_markdown(c)}</th>'
                for ci, c in enumerate(header_cells[:col_count])
            )
            tr_parts: list[str] = []
            for r in body_rows:
                padded = r[:col_count] + [""] * max(0, col_count - len(r))
                tds = "".join(
                    f'<td style="text-align:{aligns[ci]}">{_format_inline_markdown(c)}</td>'
                    for ci, c in enumerate(padded)
                )
                tr_parts.append(f"<tr>{tds}</tr>")
            blocks.append(
                f'<table class="md-table"><thead><tr>{ths}</tr></thead><tbody>{"".join(tr_parts)}</tbody></table>'
            )
            continue

        # 3. 无序列表
        if re.match(r"^[-*]\s+", stripped):
            items: list[str] = []
            while idx < total and re.match(r"^\s*[-*]\s+", lines[idx]):
                item_text = re.sub(r"^\s*[-*]\s+", "", lines[idx])
                items.append(f"<li>{_format_inline_markdown(item_text)}</li>")
                idx += 1
            blocks.append("<ul>" + "".join(items) + "</ul>")
            continue

        # 4. 有序列表
        if re.match(r"^\d+\.\s+", stripped):
            items = []
            while idx < total and re.match(r"^\s*\d+\.\s+", lines[idx]):
                item_text = re.sub(r"^\s*\d+\.\s+", "", lines[idx])
                items.append(f"<li>{_format_inline_markdown(item_text)}</li>")
                idx += 1
            blocks.append("<ol>" + "".join(items) + "</ol>")
            continue

        # 5. 引用块
        if stripped.startswith(">"):
            quote_lines: list[str] = []
            while idx < total and lines[idx].strip().startswith(">"):
                quote_lines.append(re.sub(r"^\s*>\s?", "", lines[idx]))
                idx += 1
            inner_html = "<br/>".join(_format_inline_markdown(q) for q in quote_lines)
            blocks.append(f"<blockquote>{inner_html}</blockquote>")
            continue

        # 6. 子标题（降级到 h4/h5 避免干扰试卷大标题）
        heading_match = re.match(r"^(#{1,6})\s+(.+)$", stripped)
        if heading_match:
            level = min(6, max(4, len(heading_match.group(1)) + 2))
            blocks.append(f"<h{level}>{_format_inline_markdown(heading_match.group(2))}</h{level}>")
            idx += 1
            continue

        # 7. 普通段落（连续非空且非特殊块行合并，遇到表格起止立即断开）
        para_lines: list[str] = []
        while idx < total:
            cur = lines[idx].strip()
            if (
                not cur
                or cur.startswith("```")
                or cur.startswith(">")
                or re.match(r"^[-*]\s+", cur)
                or re.match(r"^\d+\.\s+", cur)
                or re.match(r"^#{1,6}\s+", cur)
                or ("|" in cur and idx + 1 < total and _is_md_table_separator(lines[idx + 1]))
            ):
                break
            para_lines.append(lines[idx].strip())
            idx += 1
        rendered_para = "<br/>".join(_format_inline_markdown(p) for p in para_lines)
        blocks.append(f"<p>{rendered_para}</p>")

    return blocks


def render_markdown_for_html(text: str) -> str:
    """将试卷或讲义中的 Markdown+LaTeX 片段安全渲染为打印 HTML（零 XSS，完整保留单行/多行 KaTeX 公式）。"""
    if not text or not text.strip():
        return ""

    normalized, _ = normalize_and_validate_latex(text)
    segments = _split_top_level_segments(normalized)
    blocks: list[str] = []

    for seg_type, seg_content in segments:
        if seg_type == "math_block":
            # 保留多行块级公式原始换行，仅做 HTML 实体安全转义，绝不插入 <br/> 或走内联 Markdown 替换
            escaped_math = html.escape(seg_content, quote=False)
            blocks.append(f'<div class="math-block">{escaped_math}</div>')
        elif seg_type == "code_fence":
            fence_lines = seg_content.splitlines()
            if len(fence_lines) >= 2:
                first_line = fence_lines[0].strip()
                lang = first_line[3:].strip() if first_line.startswith("```") else ""
                inner_lines = fence_lines[1:-1] if fence_lines[-1].strip().startswith("```") else fence_lines[1:]
                code_body = "\n".join(inner_lines)
            else:
                lang = ""
                code_body = seg_content.strip()[3:-3].strip()
            code_html = html.escape(code_body)
            cls = f' class="language-{html.escape(lang)}"' if lang else ""
            blocks.append(f"<pre><code{cls}>{code_html}</code></pre>")
        else:
            blocks.extend(_render_markdown_chunk(seg_content))

    return "\n".join(blocks)


def parse_mermaid_tree(mermaid_code: str) -> list[dict[str, Any]]:
    """将 Mermaid flowchart/mindmap 源码离线解析为结构化树形层级列表，供 PDF 离线导图卡片渲染。"""
    text = (mermaid_code or "").strip()
    if not text:
        return []

    lines = text.splitlines()
    first_non_empty = ""
    for line in lines:
        s = line.strip()
        if s and not s.startswith("%%"):
            first_non_empty = s
            break

    # 模式一：Mermaid mindmap 缩进树
    if first_non_empty == "mindmap":
        nodes: list[dict[str, Any]] = []
        indent_levels: list[int] = []
        for raw_line in lines[1:]:
            if not raw_line.strip() or raw_line.strip().startswith("%%"):
                continue
            indent = len(raw_line) - len(raw_line.lstrip(" "))
            label = raw_line.strip()
            # 去掉根/节点包裹括号如 root((中心)) / [节点] / (节点)
            label = re.sub(r"^[A-Za-z0-9_]+(?=\(\(|\(|\[|\{)", "", label)
            for left_d, right_d in (("((", "))"), ("([", "])"), ("[[", "]]"), ("(", ")"), ("[", "]"), ("{", "}")):
                if label.startswith(left_d) and label.endswith(right_d) and len(label) > len(left_d) + len(right_d):
                    label = label[len(left_d) : -len(right_d)]
                    break
            label = _BR_TAG_RE.sub(" ", _strip_quotes(label)).strip()
            if not label:
                continue
            while indent_levels and indent <= indent_levels[-1]:
                indent_levels.pop()
            depth = len(indent_levels)
            indent_levels.append(indent)
            nodes.append({"depth": min(depth, 4), "label": label})
        return nodes

    # 模式二：Mermaid flowchart / graph 节点与边
    labels: dict[str, str] = {}
    children: dict[str, list[str]] = {}
    indegree: dict[str, int] = {}
    order: list[str] = []

    def _register_node(nid: str, raw_lbl: str | None) -> None:
        if nid not in order:
            order.append(nid)
            indegree.setdefault(nid, 0)
        if raw_lbl:
            cleaned = _BR_TAG_RE.sub(" ", _strip_quotes(raw_lbl)).strip()
            if cleaned:
                labels[nid] = cleaned

    for raw_line in lines:
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("%%") or stripped.startswith(("flowchart", "graph", "subgraph", "end")):
            continue
        edge_m = _MERMAID_EDGE_RE.match(stripped)
        if edge_m:
            src_id, src_lbl, dst_id, dst_lbl = edge_m.groups()
            _register_node(src_id, src_lbl)
            _register_node(dst_id, dst_lbl)
            children.setdefault(src_id, [])
            if dst_id not in children[src_id]:
                children[src_id].append(dst_id)
                indegree[dst_id] = indegree.get(dst_id, 0) + 1
            continue

        node_m = _MERMAID_NODE_RE.match(stripped)
        if node_m:
            _register_node(node_m.group(1), node_m.group(2))

    if not order:
        return []

    roots = [nid for nid in order if indegree.get(nid, 0) == 0] or [order[0]]
    visited: set[str] = set()
    flat_tree: list[dict[str, Any]] = []

    def _dfs(nid: str, depth: int) -> None:
        if nid in visited:
            return
        visited.add(nid)
        flat_tree.append({"depth": min(depth, 4), "label": labels.get(nid, nid)})
        for child_id in children.get(nid, []):
            _dfs(child_id, depth + 1)

    for root_id in roots:
        _dfs(root_id, 0)
    for nid in order:
        if nid not in visited:
            _dfs(nid, 0)

    return flat_tree
