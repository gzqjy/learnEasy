"""大模型结构化 JSON 容错修复与解析器（专治代码围栏、解释文字、尾逗号与未转义 LaTeX 反斜杠）。"""

from __future__ import annotations

import json
import logging
import re
from typing import Any

logger = logging.getLogger(__name__)

class JSONRepairError(ValueError):
    """大模型输出无法修复解析为合法 JSON 对象时抛出。"""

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


def _escape_inner_quotes_in_strings(fragment: str) -> str:
    """第二遍容错修复：将 JSON 字符串值内部未转义的 ASCII 双引号（如 SVG 属性或中文引号误写）自动转义为 \\\"。"""
    out: list[str] = []
    in_string = False
    i = 0
    length = len(fragment)
    ws = (" ", "\t", "\r", "\n")
    valid_after_comma = ('"', "{", "[", "}", "]", "-", "t", "f", "n", "0", "1", "2", "3", "4", "5", "6", "7", "8", "9")

    while i < length:
        ch = fragment[i]
        if in_string:
            if ch == "\\":
                if i + 1 < length:
                    out.append(fragment[i : i + 2])
                    i += 2
                else:
                    out.append("\\\\")
                    i += 1
                continue
            if ch == '"':
                j = i + 1
                while j < length and fragment[j] in ws:
                    j += 1
                is_closing = False
                if j >= length or fragment[j] in (":", "}", "]"):
                    is_closing = True
                elif fragment[j] == ",":
                    k = j + 1
                    while k < length and fragment[k] in ws:
                        k += 1
                    if k >= length or fragment[k] in valid_after_comma:
                        is_closing = True
                if is_closing:
                    in_string = False
                    out.append('"')
                else:
                    out.append('\\"')
                i += 1
                continue
            out.append(ch)
            i += 1
            continue

        if ch == '"':
            in_string = True
        out.append(ch)
        i += 1

    return "".join(out)


def _close_truncated_prefix(prefix: str) -> str | None:
    """在字符串感知前提下，为被截断的合法前缀补齐缺失的闭合括号（不保留半截字符串）。"""
    stack: list[str] = []
    in_string = False
    i = 0
    length = len(prefix)
    while i < length:
        ch = prefix[i]
        if in_string:
            if ch == "\\":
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
        i += 1
    if in_string or not stack:
        return None
    trimmed = prefix.rstrip()
    while trimmed.endswith(","):
        trimmed = trimmed[:-1].rstrip()
    return trimmed + "".join(reversed(stack))


def _salvage_truncated_json(candidate_text: str) -> dict[str, Any] | list[Any] | None:
    """当大模型因输出 token 上限被中途截断时，从最后一个完整对象边界回退补全闭合括号，挽救已生成的完整条目。"""
    start_obj = candidate_text.find("{")
    start_arr = candidate_text.find("[")
    starts = [idx for idx in (start_obj, start_arr) if idx != -1]
    if not starts:
        return None
    start = min(starts)
    repaired = _repair_json_fragment(candidate_text[start:])
    # 尝试从后往前定位完整闭合的 `}` 或 `]` 边界，剥离末尾半截字段并补齐外层闭合括号
    pos = len(repaired)
    attempts = 0
    while pos > 2 and attempts < 80:
        cut_obj = repaired.rfind("}", 0, pos)
        cut_arr = repaired.rfind("]", 0, pos)
        cut = max(cut_obj, cut_arr)
        if cut <= 0:
            break
        attempts += 1
        closed = _close_truncated_prefix(repaired[: cut + 1])
        if closed:
            for variant in (closed, _escape_inner_quotes_in_strings(closed)):
                try:
                    parsed = json.loads(variant)
                    if isinstance(parsed, dict) and parsed:
                        # 若存在 questions 列表，要求至少挽救出 1 道完整题目
                        if "questions" in parsed and not (isinstance(parsed["questions"], list) and len(parsed["questions"]) > 0):
                            break
                        return parsed
                    if isinstance(parsed, list) and parsed:
                        return parsed
                except json.JSONDecodeError:
                    continue
        pos = cut
    return None


def _try_parse_candidate(candidate_text: str) -> dict[str, Any] | list[Any] | None:
    """在单个候选片段上定位顶层 JSON 对象或数组并执行容错修复解析（含字符串内未转义双引号二次修复）。"""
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
            # 先修复字符串内未转义双引号再做反斜杠/尾逗号修复，避免未转义双引号干扰字符串边界判定
            for quote_fixed in (
                _repair_json_fragment(_escape_inner_quotes_in_strings(candidate_text[start:])),
                _escape_inner_quotes_in_strings(_repair_json_fragment(candidate_text[start:])),
            ):
                end_fixed = _find_matching_bracket_end(quote_fixed, 0)
                if end_fixed is not None:
                    try:
                        parsed_q = json.loads(quote_fixed[: end_fixed + 1])
                        if isinstance(parsed_q, (dict, list)):
                            return parsed_q
                    except json.JSONDecodeError:
                        continue
            return None

        fragment = candidate_text[start : end + 1]
        repaired = _repair_json_fragment(fragment)
        for attempt_txt in (repaired, _escape_inner_quotes_in_strings(repaired)):
            try:
                parsed = json.loads(attempt_txt)
            except json.JSONDecodeError:
                continue
            if isinstance(parsed, (dict, list)):
                return parsed
        # 若该括号块属于外层说明文字中的非 JSON 片段（如 {模板}），继续向后定位
        pos = end + 1

    return None


def diagnose_json_failure(raw_text: str) -> str:
    """输出结构化 JSON 解析失败的精简诊断信息（长度、末尾片段与解码报错位置），便于排障。"""
    cleaned = (raw_text or "").lstrip("\ufeff").strip()
    if not cleaned:
        return "empty_output"
    tail = cleaned[-180:].replace("\n", "\\n")
    start_obj = cleaned.find("{")
    if start_obj == -1:
        return f"len={len(cleaned)}, no_brace, tail={tail!r}"
    rep = _repair_json_fragment(cleaned[start_obj:])
    end = _find_matching_bracket_end(rep, 0)
    if end is None:
        return f"len={len(cleaned)}, unclosed_truncated, tail={tail!r}"
    try:
        json.loads(rep[: end + 1])
        return f"len={len(cleaned)}, valid_after_repair"
    except json.JSONDecodeError as je:
        snippet = rep[max(0, je.pos - 60) : je.pos + 60].replace("\n", "\\n")
        return f"len={len(cleaned)}, decode_err={je.msg}@pos={je.pos}, around={snippet!r}"


def parse_structured_json(raw_text: str, *, allow_truncated: bool = False) -> dict[str, Any] | list[Any]:
    """容错解析大模型返回的结构化 JSON（支持代码围栏、解释前后文、尾逗号、LaTeX 反斜杠、内嵌双引号与可选截断挽救）。"""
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

    if allow_truncated:
        for candidate in candidates:
            salvaged = _salvage_truncated_json(candidate)
            if salvaged is not None:
                logger.warning("检测到模型输出被截断，已从最后一个完整条目边界成功挽救 JSON（原始长度 %s）", len(cleaned))
                return salvaged

    preview = cleaned[:120].replace("\n", "\\n")
    raise JSONRepairError(f"无法将模型输出修复并解析为合法 JSON 对象或数组，文本预览: {preview}")
