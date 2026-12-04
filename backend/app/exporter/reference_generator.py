"""Pandoc Word 样式参考模板 (reference.docx) 初始化与中文排版增强器。"""

from __future__ import annotations

import io
import os
import subprocess
import tempfile
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

from app.exporter.markdown_exporter import ExporterError

_W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
_R_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_M_NS = "http://schemas.openxmlformats.org/officeDocument/2006/math"
_A_NS = "http://schemas.openxmlformats.org/drawingml/2006/main"
_PIC_NS = "http://schemas.openxmlformats.org/drawingml/2006/picture"
_WP_NS = "http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing"
_O_NS = "urn:schemas-microsoft-com:office:office"
_V_NS = "urn:schemas-microsoft-com:vml"
_W10_NS = "urn:schemas-microsoft-com:office:word"

# 注册 OOXML 标准命名空间前缀，确保重新序列化后与 Word / WPS 100% 兼容
for _prefix, _uri in (
    ("w", _W_NS),
    ("r", _R_NS),
    ("m", _M_NS),
    ("a", _A_NS),
    ("pic", _PIC_NS),
    ("wp", _WP_NS),
    ("o", _O_NS),
    ("v", _V_NS),
    ("w10", _W10_NS),
):
    ET.register_namespace(_prefix, _uri)


def _w(tag: str) -> str:
    """生成带 WordprocessingML 命名空间的限定标签名。"""
    return f"{{{_W_NS}}}{tag}"


def _is_valid_docx_archive(path: Path) -> bool:
    """检查路径是否为结构完整的 .docx ZIP 归档。"""
    if not path.is_file() or path.stat().st_size == 0:
        return False
    try:
        with zipfile.ZipFile(path, "r") as zf:
            names = set(zf.namelist())
            return "[Content_Types].xml" in names and "word/document.xml" in names and "word/styles.xml" in names
    except Exception:
        return False


def _enhance_styles_xml(raw_xml: bytes) -> bytes:
    """在 Pandoc 默认 styles.xml 基础上注入中文东亚字体、zh-CN 语言标记与五号正文行距。"""
    root = ET.fromstring(raw_xml)

    doc_defaults = root.find(_w("docDefaults"))
    if doc_defaults is None:
        doc_defaults = ET.SubElement(root, _w("docDefaults"))

    rpr_default = doc_defaults.find(_w("rPrDefault"))
    if rpr_default is None:
        rpr_default = ET.SubElement(doc_defaults, _w("rPrDefault"))
    rpr = rpr_default.find(_w("rPr"))
    if rpr is None:
        rpr = ET.SubElement(rpr_default, _w("rPr"))

    rfonts = rpr.find(_w("rFonts"))
    if rfonts is None:
        rfonts = ET.SubElement(rpr, _w("rFonts"))
    for theme_attr in ("asciiTheme", "eastAsiaTheme", "hAnsiTheme", "cstheme"):
        rfonts.attrib.pop(_w(theme_attr), None)
    rfonts.set(_w("ascii"), "Times New Roman")
    rfonts.set(_w("hAnsi"), "Times New Roman")
    rfonts.set(_w("eastAsia"), "Noto Sans CJK SC")
    rfonts.set(_w("cs"), "Times New Roman")

    # 10.5pt 五号标准试卷字号 (half-points = 21)
    for sz_tag in ("sz", "szCs"):
        sz_elem = rpr.find(_w(sz_tag))
        if sz_elem is None:
            sz_elem = ET.SubElement(rpr, _w(sz_tag))
        sz_elem.set(_w("val"), "21")

    lang = rpr.find(_w("lang"))
    if lang is None:
        lang = ET.SubElement(rpr, _w("lang"))
    lang.set(_w("val"), "en-US")
    lang.set(_w("eastAsia"), "zh-CN")

    ppr_default = doc_defaults.find(_w("pPrDefault"))
    if ppr_default is None:
        ppr_default = ET.SubElement(doc_defaults, _w("pPrDefault"))
    ppr = ppr_default.find(_w("pPr"))
    if ppr is None:
        ppr = ET.SubElement(ppr_default, _w("pPr"))
    spacing = ppr.find(_w("spacing"))
    if spacing is None:
        spacing = ET.SubElement(ppr, _w("spacing"))
    spacing.set(_w("after"), "120")
    spacing.set(_w("line"), "300")
    spacing.set(_w("lineRule"), "auto")

    # 为标题与正文核心样式补齐东亚中文字体，防止主题回退覆盖
    target_styles = {
        "Normal",
        "Title",
        "Subtitle",
        "Heading1",
        "Heading2",
        "Heading3",
        "Heading4",
        "BodyText",
        "FirstParagraph",
        "Compact",
        "BlockText",
    }
    for style_elem in root.findall(_w("style")):
        style_id = style_elem.attrib.get(_w("styleId"), "")
        if style_id not in target_styles:
            continue
        s_rpr = style_elem.find(_w("rPr"))
        if s_rpr is None:
            s_rpr = ET.SubElement(style_elem, _w("rPr"))
        s_rfonts = s_rpr.find(_w("rFonts"))
        if s_rfonts is None:
            s_rfonts = ET.SubElement(s_rpr, _w("rFonts"))
        for theme_attr in ("asciiTheme", "eastAsiaTheme", "hAnsiTheme", "cstheme"):
            s_rfonts.attrib.pop(_w(theme_attr), None)
        s_rfonts.set(_w("ascii"), "Times New Roman")
        s_rfonts.set(_w("hAnsi"), "Times New Roman")
        s_rfonts.set(_w("eastAsia"), "Noto Sans CJK SC")
        s_rfonts.set(_w("cs"), "Times New Roman")

    return ET.tostring(root, encoding="utf-8", xml_declaration=True)


def _enhance_document_xml(raw_xml: bytes) -> bytes:
    """在 Pandoc 默认 document.xml 的 sectPr 中设置标准 A4 纸张尺寸与适中中文试卷页边距。"""
    root = ET.fromstring(raw_xml)
    body = root.find(_w("body"))
    if body is None:
        return raw_xml

    sect_pr = body.find(_w("sectPr"))
    if sect_pr is None:
        sect_pr = ET.SubElement(body, _w("sectPr"))

    pg_sz = sect_pr.find(_w("pgSz"))
    if pg_sz is None:
        pg_sz = ET.SubElement(sect_pr, _w("pgSz"))
    # 标准 A4 尺寸：210mm x 297mm (twips)
    pg_sz.set(_w("w"), "11906")
    pg_sz.set(_w("h"), "16838")

    pg_mar = sect_pr.find(_w("pgMar"))
    if pg_mar is None:
        pg_mar = ET.SubElement(sect_pr, _w("pgMar"))
    # 上下右 20mm (1134 twips)，左侧 25mm (1418 twips) 方便装订
    pg_mar.set(_w("top"), "1134")
    pg_mar.set(_w("right"), "1134")
    pg_mar.set(_w("bottom"), "1134")
    pg_mar.set(_w("left"), "1418")
    pg_mar.set(_w("header"), "720")
    pg_mar.set(_w("footer"), "720")
    pg_mar.set(_w("gutter"), "0")

    return ET.tostring(root, encoding="utf-8", xml_declaration=True)


def ensure_reference_docx(
    target_path: Path,
    pandoc_bin: str,
    *,
    timeout_seconds: int | None = None,
) -> Path:
    """若目标 reference.docx 不存在则基于 pandoc 默认模板自动初始化中文友好样式，若已存在则直接复用。"""
    resolved = Path(target_path).expanduser().resolve()
    if _is_valid_docx_archive(resolved):
        return resolved

    try:
        proc = subprocess.run(
            [pandoc_bin, "--print-default-data-file", "reference.docx"],
            capture_output=True,
            check=False,
            timeout=timeout_seconds,
        )
    except subprocess.TimeoutExpired as exc:
        raise ExporterError(f"初始化 reference.docx 超时: {exc}") from exc
    except OSError as exc:
        raise ExporterError(f"调用 Pandoc 生成默认 Word 模板失败: {exc}") from exc

    if proc.returncode != 0 or not proc.stdout:
        err_msg = proc.stderr.decode("utf-8", errors="replace").strip()
        raise ExporterError(
            f"Pandoc 生成默认 reference.docx 失败（退出码 {proc.returncode}）: {err_msg}"
        )

    out_buf = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(proc.stdout), "r") as src_zf, zipfile.ZipFile(
        out_buf, "w", compression=zipfile.ZIP_DEFLATED
    ) as dst_zf:
        for info in src_zf.infolist():
            content = src_zf.read(info.filename)
            if info.filename == "word/styles.xml":
                content = _enhance_styles_xml(content)
            elif info.filename == "word/document.xml":
                content = _enhance_document_xml(content)
            dst_zf.writestr(info.filename, content)

    resolved.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=".ref_",
        suffix=".docx.tmp",
        dir=str(resolved.parent),
    )
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(out_buf.getvalue())
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, resolved)
    except Exception:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)
        raise

    return resolved
