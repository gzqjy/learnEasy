"""轻量级本机离线 OCR 引擎封装（RapidOCR ONNX，约 20MB，纯 CPU 秒级解析扫描版教材 PDF）。"""

from __future__ import annotations

import logging
import threading
from typing import Any

logger = logging.getLogger(__name__)

_OCR_LOCK = threading.Lock()
_OCR_ENGINE: Any | None = None
_OCR_CHECKED = False
_OCR_AVAILABLE = False
_OCR_BACKEND_NAME = ""


def _init_engine() -> Any | None:
    global _OCR_ENGINE, _OCR_CHECKED, _OCR_AVAILABLE, _OCR_BACKEND_NAME
    if _OCR_CHECKED:
        return _OCR_ENGINE
    with _OCR_LOCK:
        if _OCR_CHECKED:
            return _OCR_ENGINE
        _OCR_CHECKED = True
        try:
            from rapidocr_onnxruntime import RapidOCR  # type: ignore

            _OCR_ENGINE = RapidOCR()
            _OCR_AVAILABLE = True
            _OCR_BACKEND_NAME = "rapidocr_onnxruntime"
            return _OCR_ENGINE
        except Exception:
            pass
        try:
            from rapidocr import RapidOCR  # type: ignore

            _OCR_ENGINE = RapidOCR()
            _OCR_AVAILABLE = True
            _OCR_BACKEND_NAME = "rapidocr"
            return _OCR_ENGINE
        except Exception:
            _OCR_ENGINE = None
            _OCR_AVAILABLE = False
            _OCR_BACKEND_NAME = ""
            return None


def is_rapidocr_available() -> bool:
    return _init_engine() is not None


def get_offline_ocr_info() -> dict[str, Any]:
    avail = is_rapidocr_available()
    return {
        "available": avail,
        "backend": _OCR_BACKEND_NAME or "not_installed",
        "install_hint": "pip install rapidocr-onnxruntime",
    }


def ocr_image_bytes(image_bytes: bytes) -> str:
    """将扫描页图像字节离线识别为按行整理的 Markdown 文本；未安装 RapidOCR 时返回空字符串。"""
    engine = _init_engine()
    if engine is None or not image_bytes:
        return ""
    try:
        result, _ = engine(image_bytes)
    except Exception as exc:
        logger.warning("本机 RapidOCR 识别失败: %s", exc)
        return ""
    if not result:
        return ""

    # RapidOCR 输出 [(box, text, score), ...]，按视觉行聚合还原段落顺序
    items: list[tuple[float, float, str]] = []
    for row in result:
        if not row or len(row) < 2:
            continue
        box, txt = row[0], str(row[1] or "").strip()
        if not txt:
            continue
        try:
            ys = [float(pt[1]) for pt in box]
            xs = [float(pt[0]) for pt in box]
            y_mid = sum(ys) / max(1, len(ys))
            x_min = min(xs)
        except Exception:
            y_mid, x_min = 0.0, 0.0
        items.append((y_mid, x_min, txt))

    if not items:
        return ""
    items.sort(key=lambda t: (round(t[0] / 18.0), t[1]))
    lines: list[str] = []
    cur_line: list[str] = []
    prev_y = items[0][0]
    for y_mid, _x_min, txt in items:
        if abs(y_mid - prev_y) > 18.0 and cur_line:
            lines.append(" ".join(cur_line))
            cur_line = [txt]
        else:
            cur_line.append(txt)
        prev_y = y_mid
    if cur_line:
        lines.append(" ".join(cur_line))
    return "\n".join(lines).strip()
