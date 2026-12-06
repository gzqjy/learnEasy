"""双模式二维码生成器：支持局域网 H5 链接二维码与无网离线简明答案二维码。"""

from __future__ import annotations

import base64
import io
import re
from typing import Any

import segno

_MD_STRIP_RE = re.compile(r"[`$*_#]+")
_MULTI_SPACE_RE = re.compile(r"\s+")


def _compact_answer_line(raw: str, max_len: int = 36) -> str:
    cleaned = _MD_STRIP_RE.sub("", raw or "").strip()
    cleaned = _MULTI_SPACE_RE.sub(" ", cleaned)
    if len(cleaned) > max_len:
        return cleaned[: max_len - 1] + "…"
    return cleaned


def build_offline_answer_text(title: str, questions: list[dict[str, Any]], max_bytes: int = 750) -> str:
    """将试卷参考答案压缩编码为手机扫码易识别的纯文本（自动控制字节容量防码点过密）。"""
    header = f"【{_compact_answer_line(title, 28)}】参考答案"
    lines = [header]
    used_bytes = len(header.encode("utf-8"))

    for idx, q in enumerate(questions, start=1):
        q_no = q.get("question_no") or idx
        ans = _compact_answer_line(str(q.get("answer_md") or q.get("correct_answer_md") or "略"), 42)
        entry = f"{q_no}.{ans}"
        entry_bytes = len(("\n" + entry).encode("utf-8"))
        if used_bytes + entry_bytes > max_bytes:
            lines.append("...(完整解析请扫局域网解析码)")
            break
        lines.append(entry)
        used_bytes += entry_bytes

    return "\n".join(lines)


def generate_qr_svg(content: str, *, scale: int = 4, border: int = 2) -> str:
    """生成矢量 SVG 字符串形式的二维码（零位图模糊，适合网页与 A4 PDF 印刷）。"""
    payload = (content or "").strip() or "LearnEasy"
    qr = segno.make(payload, error="m", boost_error=False)
    buf = io.BytesIO()
    qr.save(buf, kind="svg", scale=scale, border=border, xmldecl=False, nl=False)
    return buf.getvalue().decode("utf-8")


def generate_qr_data_uri(content: str, *, scale: int = 4, border: int = 2) -> str:
    """生成可直接嵌入 <img src="..."> 的 SVG Base64 Data URI。"""
    svg = generate_qr_svg(content, scale=scale, border=border)
    encoded = base64.b64encode(svg.encode("utf-8")).decode("ascii")
    return f"data:image/svg+xml;base64,{encoded}"
