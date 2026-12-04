"""大模型结构化 JSON 容错修复与解析器（专治代码围栏、解释文字、尾逗号与未转义 LaTeX 反斜杠）。"""

from __future__ import annotations

import json
import re
from typing import Any

from app.llm.models import JSONRepairError

# 匹配标准 Markdown 代码围栏，优先提取 json 标记块
_FENCE_BLOCK_RE = re.compile(r"```([a-zA-Z0-9_-]*)\s*\r?\n(.*?)```", re.DOTALL)
_OPENING_FENCE_RE = re.compile(r"^\s*```[a-zA-Z0-9_-]*\s*(?:\r?\n|$)")
_CLOSING_FENCE_RE = re.compile(r"\r?\n?\s*```\s*$")

# 易与 JSON 标准转义符 (\t, \n) 冲突的常见 LaTeX 命令集合（整词匹配，避免误伤普通英文文本）
_LATEX_T_COMMANDS: frozenset[str] = frozenset(
    {
        "times",
        "text",
        "textbf",
        "textit",
        "textrm",
        "texttt",
        "textsf",
        "textsc",
        "textsl",
        "textstyle",
        "tfrac",
        "theta",
        "vartheta",
        "Theta",
        "tau",
        "tan",
        "tanh",
        "to",
        "top",
        "triangle",
        "triangledown",
        "triangleleft",
        "triangleright",
        "triangleq",
        "tilde",
        "tiny",
        "therefore",
        "thickapprox",
        "thicksim",
        "thinspace",
        "tbinom",
        "tag",
        "twoheadrightarrow",
    }
)

_LATEX_N_COMMANDS: frozenset[str] = frozenset(
    {
        "neq",
        "ne",
        "nabla",
        "nu",
        "notin",
        "nless",
        "ngtr",
        "nleq",
        "ngeq",
        "nleqslant",
        "ngeqslant",
        "nparallel",
        "nmid",
        "natural",
        "newline",
        "nobreak",
        "normalsize",
        "nearrow",
        "nwarrow",
        "neg",
        "nexists",
        "nsim",
        "ncong",
        "ni",
        "nvdash",
        "nVdash",
        "nvDash",
        "nVDash",
        "nsubseteq",
        "nsupseteq",
        "ntriangleleft",
        "ntriangleright",
    }
)

_HEX_DIGITS: frozenset[str] = frozenset("0123456789abcdefABCDEF")


def _read_alpha_word(text: str, start: int) -> str:
    """从指定位置起读取连续 ASCII 英文字母，用于完整匹配 LaTeX 命令词。"""
    end = start
    length = len(text)
    while end < length and text[end].isascii() and text[end].isalpha():
        end += 1
    return text[start:end]


def _extract_fenced_candidates(raw_text: str) -> list[str]:
    """提取 Markdown 代码围栏中的候选内容（json 标记围栏优先，兼容未闭合围栏）。"""
    json_blocks: list[str] = []
    other_blocks: list[str] = []

    for match in _FENCE_BLOCK_RE.finditer(raw_text):
        lang = (match.group(1) or "").strip().lower()
        body = match.group(2).strip()
        if not body:
            continue
        if lang in ("json", "jsonc", "json5"):
            json_blocks.append(body)
        else:
            other_blocks.append(body)

    candidates = json_blocks + other_blocks
    if not candidates and "```" in raw_text:
        stripped = _OPENING_FENCE_RE.sub("", raw_text.lstrip(), count=1)
        stripped = _CLOSING_FENCE_RE.sub("", stripped).strip()
        if stripped:
            candidates.append(stripped)
    return candidates


def _find_matching_bracket_end(text: str, start: int) -> int | None:
    """从顶层 '{' 或 '[' 起执行字符串感知的括号匹配，返回对应闭合符索引；未闭合返回 None。"""
    opening = text[start]
    closing = "}" if opening == "{" else "]"
    stack: list[str] = [closing]
    in_string = False
    i = start + 1
    length = len(text)

    while i < length:
        ch = text[i]
        if in_string:
            if ch == "\\":
                # 跳过转义字符，防止转义引号或双反斜杠破坏字符串边界判断
                i += 2
                continue
            if ch == '"':
                in_string = False
            i += 1
            continue

        if ch == '"':
            in_string = True
        elif ch == "{":
            stack.append("}")
        elif ch == "[":
            stack.append("]")
        elif ch in ("}", "]"):
            if not stack or stack[-1] != ch:
                return None
            stack.pop()
            if not stack:
                return i
        i += 1

    return None


def _strip_trailing_comma_before_close(out: list[str]) -> None:
    """在输出缓冲遇到 '}' 或 ']' 前，移除紧邻的非法尾随逗号（仅作用于字符串外部）。"""
    idx = len(out) - 1
    while idx >= 0 and out[idx] in (" ", "\t", "\r", "\n"):
        idx -= 1
    if idx >= 0 and out[idx] == ",":
        del out[idx]


def _repair_string_backslash(fragment: str, index: int) -> tuple[str, int]:
    """修复字符串内部未转义的单反斜杠（兼容 LaTeX 命令并保留合法 JSON 转义）。"""
    length = len(fragment)
    if index + 1 >= length:
        return "\\\\", index + 1

    nxt = fragment[index + 1]
    if nxt in ('"', "\\", "/"):
        return "\\" + nxt, index + 2

    if nxt == "u":
        hex_part = fragment[index + 2 : index + 6]
        if len(hex_part) == 4 and all(ch in _HEX_DIGITS for ch in hex_part):
            return fragment[index : index + 6], index + 6
        return "\\\\u", index + 2

    if nxt in ("f", "b", "r"):
        if index + 2 < length and fragment[index + 2].isascii() and fragment[index + 2].isalpha():
            return "\\\\" + nxt, index + 2
        return "\\" + nxt, index + 2

    if nxt == "t":
        cmd = _read_alpha_word(fragment, index + 1)
        if cmd in _LATEX_T_COMMANDS:
            return "\\\\t", index + 2
        return "\\t", index + 2

    if nxt == "n":
        cmd = _read_alpha_word(fragment, index + 1)
        if cmd in _LATEX_N_COMMANDS:
            return "\\\\n", index + 2
        if cmd == "not":
            after_idx = index + 1 + len(cmd)
            if after_idx < length and not (
                fragment[after_idx].isascii() and fragment[after_idx].isalpha()
            ) and fragment[after_idx] not in (" ", "\t"):
                return "\\\\n", index + 2
        return "\\n", index + 2

    # 其余非 JSON 标准转义（如 \sqrt, \alpha, \cdot, \left, \{）一律补全为双反斜杠
    return "\\\\" + nxt, index + 2


def _repair_json_fragment(fragment: str) -> str:
    """对候选 JSON 片段执行单遍词法修复：处理字符串内未转义反斜杠、控制字符与尾逗号。"""
    out: list[str] = []
    in_string = False
    i = 0
    length = len(fragment)

    while i < length:
        ch = fragment[i]
        if in_string:
            if ch == '"':
                in_string = False
                out.append(ch)
                i += 1
            elif ch == "\\":
                repaired, next_i = _repair_string_backslash(fragment, i)
                out.append(repaired)
                i = next_i
            elif ch == "\n":
                out.append("\\n")
                i += 1
            elif ch == "\r":
                out.append("\\r")
                i += 1
            elif ch == "\t":
                out.append("\\t")
                i += 1
            elif ord(ch) < 0x20:
                out.append(f"\\u{ord(ch):04x}")
                i += 1
            else:
                out.append(ch)
                i += 1
            continue

        if ch == '"':
            in_string = True
            out.append(ch)
        elif ch in ("}", "]"):
            _strip_trailing_comma_before_close(out)
            out.append(ch)
        else:
            out.append(ch)
        i += 1

    return "".join(out)


def _try_parse_candidate(candidate_text: str) -> dict[str, Any] | list[Any] | None:
    """在单个候选片段上定位顶层 JSON 对象或数组并执行容错修复解析。"""
    length = len(candidate_text)
    pos = 0

    while pos < length:
        next_obj = candidate_text.find("{", pos)
        next_arr = candidate_text.find("[", pos)
        starts = [idx for idx in (next_obj, next_arr) if idx != -1]
        if not starts:
            return None

        start = min(starts)
        end = _find_matching_bracket_end(candidate_text, start)
        if end is None:
            # 遇到未闭合顶层括号时，禁止深入内部子结构，防止截断 JSON 静默丢数据
            return None

        fragment = candidate_text[start : end + 1]
        repaired = _repair_json_fragment(fragment)
        try:
            parsed = json.loads(repaired)
        except json.JSONDecodeError:
            # 若该括号块属于外层说明文字中的非 JSON 片段（如 {模板}），继续向后定位
            pos = end + 1
            continue

        if isinstance(parsed, (dict, list)):
            return parsed
        pos = end + 1

    return None


def parse_structured_json(raw_text: str) -> dict[str, Any] | list[Any]:
    """容错解析大模型返回的结构化 JSON（支持代码围栏、解释前后文、尾逗号与 LaTeX 单反斜杠）。"""
    if not isinstance(raw_text, str):
        raise JSONRepairError("待解析内容必须为字符串类型")

    cleaned = raw_text.lstrip("\ufeff").strip()
    if not cleaned:
        raise JSONRepairError("模型返回内容为空，无法解析为结构化 JSON")

    candidates = _extract_fenced_candidates(cleaned)
    candidates.append(cleaned)

    for candidate in candidates:
        parsed = _try_parse_candidate(candidate)
        if parsed is not None:
            return parsed

    preview = cleaned[:120].replace("\n", "\\n")
    raise JSONRepairError(f"无法将模型输出修复并解析为合法 JSON 对象或数组，文本预览: {preview}")
