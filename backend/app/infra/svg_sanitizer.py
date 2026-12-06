"""SVG XML DOM 白名单消毒器：拦截 XXE/实体扩展、危险标签、on* 事件与非法 URI（Review Focus #2）。"""

from __future__ import annotations

import copy
import math
import re
import xml.etree.ElementTree as ET

_SVG_NS = "http://www.w3.org/2000/svg"
_XLINK_NS = "http://www.w3.org/1999/xlink"
_XML_NS = "http://www.w3.org/XML/1998/namespace"

ET.register_namespace("", _SVG_NS)
ET.register_namespace("xlink", _XLINK_NS)

_MAX_SVG_CHARS = 2 * 1024 * 1024  # 2 MiB 安全上限，防止超大 XML DoS

_SVG_FENCE_RE = re.compile(r"^\s*```[a-zA-Z0-9_-]*\s*\r?\n(.*?)\r?\n?\s*```\s*$", re.DOTALL)
_DTD_OR_ENTITY_RE = re.compile(
    r"(?is)<!\s*(?:DOCTYPE|ENTITY|ELEMENT|ATTLIST|NOTATION)\b"
)
_PROCESSING_INSTRUCTION_RE = re.compile(r"(?is)<\?(.*?)\?>")
_XML_DECLARATION_RE = re.compile(r"(?is)^\s*<\?xml(?:\s+[^?]*)?\?>\s*")

# 允许保留的矢量图形白名单标签（与规范严格一致）
ALLOWED_SVG_TAGS: frozenset[str] = frozenset(
    {
        "svg",
        "g",
        "path",
        "line",
        "rect",
        "circle",
        "ellipse",
        "polygon",
        "polyline",
        "text",
        "tspan",
        "defs",
        "marker",
        "lineargradient",
        "radialgradient",
        "stop",
        "clippath",
        "title",
        "desc",
    }
)

# SVG 大小写敏感标签的规范名（浏览器对 lowercase radialgradient / lineargradient / clippath 会失效变黑）
_CANONICAL_TAG_NAME: dict[str, str] = {
    "lineargradient": "linearGradient",
    "radialgradient": "radialGradient",
    "clippath": "clipPath",
}

# 仅允许安全文本节点保留内部文本内容
_TEXT_CONTAINER_TAGS: frozenset[str] = frozenset({"text", "tspan", "title", "desc"})

# 小写属性名 -> 规范属性名映射（严格白名单）
_ALLOWED_ATTR_CANONICAL: dict[str, str] = {
    "id": "id",
    "class": "class",
    "viewbox": "viewBox",
    "width": "width",
    "height": "height",
    "preserveaspectratio": "preserveAspectRatio",
    "transform": "transform",
    "opacity": "opacity",
    "fill": "fill",
    "fill-opacity": "fill-opacity",
    "fill-rule": "fill-rule",
    "stroke": "stroke",
    "stroke-width": "stroke-width",
    "stroke-opacity": "stroke-opacity",
    "stroke-dasharray": "stroke-dasharray",
    "stroke-dashoffset": "stroke-dashoffset",
    "stroke-linecap": "stroke-linecap",
    "stroke-linejoin": "stroke-linejoin",
    "stroke-miterlimit": "stroke-miterlimit",
    "clip-rule": "clip-rule",
    "clip-path": "clip-path",
    "visibility": "visibility",
    "display": "display",
    "color": "color",
    "vector-effect": "vector-effect",
    "marker-start": "marker-start",
    "marker-mid": "marker-mid",
    "marker-end": "marker-end",
    "d": "d",
    "x": "x",
    "y": "y",
    "x1": "x1",
    "y1": "y1",
    "x2": "x2",
    "y2": "y2",
    "cx": "cx",
    "cy": "cy",
    "r": "r",
    "rx": "rx",
    "ry": "ry",
    "points": "points",
    "pathlength": "pathLength",
    "dx": "dx",
    "dy": "dy",
    "text-anchor": "text-anchor",
    "dominant-baseline": "dominant-baseline",
    "alignment-baseline": "alignment-baseline",
    "font-family": "font-family",
    "font-size": "font-size",
    "font-weight": "font-weight",
    "font-style": "font-style",
    "letter-spacing": "letter-spacing",
    "word-spacing": "word-spacing",
    "writing-mode": "writing-mode",
    "text-decoration": "text-decoration",
    "markerwidth": "markerWidth",
    "markerheight": "markerHeight",
    "refx": "refX",
    "refy": "refY",
    "orient": "orient",
    "markerunits": "markerUnits",
    "offset": "offset",
    "stop-color": "stop-color",
    "stop-opacity": "stop-opacity",
    "gradientunits": "gradientUnits",
    "fx": "fx",
    "fy": "fy",
    "style": "style",
    "href": "href",
}

# CSS style 属性内部允许的安全呈现样式名
_ALLOWED_CSS_PROPS: frozenset[str] = frozenset(
    {
        "fill",
        "fill-opacity",
        "fill-rule",
        "stroke",
        "stroke-width",
        "stroke-opacity",
        "stroke-dasharray",
        "stroke-dashoffset",
        "stroke-linecap",
        "stroke-linejoin",
        "stroke-miterlimit",
        "opacity",
        "color",
        "display",
        "visibility",
        "font-family",
        "font-size",
        "font-weight",
        "font-style",
        "text-anchor",
        "dominant-baseline",
        "alignment-baseline",
        "letter-spacing",
        "word-spacing",
        "text-decoration",
    }
)

_URL_REF_ATTRS: frozenset[str] = frozenset(
    {"fill", "stroke", "clip-path", "marker-start", "marker-mid", "marker-end"}
)

_SAFE_INTERNAL_FRAGMENT_RE = re.compile(r"^#[A-Za-z_][A-Za-z0-9_.:-]*$")
_SAFE_URL_INTERNAL_FRAGMENT_RE = re.compile(r"^url\(\s*#[A-Za-z_][A-Za-z0-9_.:-]*\s*\)$", re.IGNORECASE)
_CSS_COMMENT_RE = re.compile(r"/\*.*?\*/", re.DOTALL)
_CSS_HEX_ESCAPE_RE = re.compile(r"\\([0-9a-fA-F]{1,6})\s?")
_CSS_SIMPLE_ESCAPE_RE = re.compile(r"\\([^\r\n0-9a-fA-F])")
_CONTROL_OR_SPACE_RE = re.compile(r"[\x00-\x20\x7f]+")
_DANGEROUS_URI_KEYWORD_RE = re.compile(
    r"(?i)(?:javascript\s*:|vbscript\s*:|expression\s*\(|@import|-moz-binding|behavior\s*:|data\s*:)"
)
_STYLE_FORBIDDEN_TOKEN_RE = re.compile(
    r"(?i)(?:url\s*\(|expression\s*\(|javascript\s*:|vbscript\s*:|data\s*:|@import|-moz-binding|behavior\s*:)"
)
_URL_CALL_RE = re.compile(r"(?i)url\s*\(")


class SVGSanitizationError(ValueError):
    """当输入 SVG 存在 XXE/实体扩展风险、格式损坏或根节点非 <svg> 时抛出。"""


def _split_clark_name(raw_name: str) -> tuple[str, str]:
    """拆分 ElementTree Clark 命名空间格式 '{uri}local' 为 (uri, local)。"""
    if raw_name.startswith("{"):
        end_idx = raw_name.find("}")
        if end_idx != -1:
            return raw_name[1:end_idx], raw_name[end_idx + 1 :]
    return "", raw_name


def _decode_css_escapes(text: str) -> str:
    """还原 CSS 转义序列（如 \\75rl），防止通过十六进制转义绕过关键字检测。"""
    without_comments = _CSS_COMMENT_RE.sub("", text)

    def _replace_hex(match: re.Match[str]) -> str:
        try:
            code = int(match.group(1), 16)
            if 0 < code <= 0x10FFFF:
                return chr(code)
        except ValueError:
            pass
        return ""

    decoded = _CSS_HEX_ESCAPE_RE.sub(_replace_hex, without_comments)
    return _CSS_SIMPLE_ESCAPE_RE.sub(r"\1", decoded)


def _contains_dangerous_scheme(value: str) -> bool:
    """检测去除空白与控制字符后的属性值是否包含脚本协议或危险关键字。"""
    compact = _CONTROL_OR_SPACE_RE.sub("", value)
    if _DANGEROUS_URI_KEYWORD_RE.search(value) or _DANGEROUS_URI_KEYWORD_RE.search(compact):
        return True
    return False


def _sanitize_style_attr(raw_style: str) -> str | None:
    """对 style 属性执行 CSS 声明白名单重建，先去注释防跨分号拆分绕过并彻底剥离危险载荷。"""
    # 必须在按 ';' 拆分声明前先剥离成对 CSS 注释，封堵 /*; ... ;*/ 跨分号拆分绕过
    uncommented_style = _CSS_COMMENT_RE.sub("", raw_style)
    # 若仍存在未闭合的 '/*'，按 CSS 词法从此处起至末尾均视为注释直接丢弃
    unclosed_idx = uncommented_style.find("/*")
    if unclosed_idx != -1:
        uncommented_style = uncommented_style[:unclosed_idx]

    cleaned_decls: list[str] = []
    for raw_decl in uncommented_style.split(";"):
        decl = raw_decl.strip()
        if not decl or ":" not in decl:
            continue
        if "/*" in decl or "*/" in decl:
            continue

        raw_prop, raw_val = decl.split(":", 1)
        if "\\" in raw_prop or "\\" in raw_val:
            continue

        prop = _decode_css_escapes(raw_prop).strip().lower()
        if prop not in _ALLOWED_CSS_PROPS:
            continue

        decoded_val = _decode_css_escapes(raw_val).strip()
        compact_val = _CONTROL_OR_SPACE_RE.sub("", decoded_val)
        if (
            not decoded_val
            or "<" in decoded_val
            or ">" in decoded_val
            or "/*" in decoded_val
            or "*/" in decoded_val
            or _STYLE_FORBIDDEN_TOKEN_RE.search(decoded_val)
            or _STYLE_FORBIDDEN_TOKEN_RE.search(compact_val)
        ):
            continue

        safe_val = _CSS_COMMENT_RE.sub("", raw_val).strip()
        if not safe_val or "/*" in safe_val or "*/" in safe_val:
            continue
        cleaned_decls.append(f"{prop}:{safe_val}")

    return "; ".join(cleaned_decls) if cleaned_decls else None


def _sanitize_attr_value(attr_ns: str, local_name: str, raw_val: str) -> tuple[str, str] | None:
    """校验并过滤单个属性；不安全或非白名单属性返回 None。"""
    lower_name = local_name.lower()
    if lower_name.startswith("on"):
        return None
    if "\x00" in raw_val:
        return None

    # 仅允许 xml:space="preserve" / "default"
    if attr_ns == _XML_NS:
        if lower_name == "space" and raw_val.strip() in ("preserve", "default"):
            return f"{{{_XML_NS}}}space", raw_val.strip()
        return None

    # xlink 命名空间下仅允许严格内部 #id 的 xlink:href
    if attr_ns == _XLINK_NS:
        if lower_name != "href":
            return None
        trimmed = raw_val.strip()
        if not _SAFE_INTERNAL_FRAGMENT_RE.match(trimmed):
            return None
        return f"{{{_XLINK_NS}}}href", trimmed

    # 拒绝其他未知命名空间属性
    if attr_ns:
        return None

    canonical = _ALLOWED_ATTR_CANONICAL.get(lower_name)
    if canonical is None:
        return None

    if canonical == "href":
        trimmed = raw_val.strip()
        if not _SAFE_INTERNAL_FRAGMENT_RE.match(trimmed):
            return None
        return "href", trimmed

    if canonical == "style":
        safe_style = _sanitize_style_attr(raw_val)
        return ("style", safe_style) if safe_style is not None else None

    if _contains_dangerous_scheme(raw_val):
        return None

    if canonical in _URL_REF_ATTRS:
        trimmed = raw_val.strip()
        if "/*" in trimmed or "*/" in trimmed or "\\" in trimmed:
            return None
        compact_lower = _CONTROL_OR_SPACE_RE.sub("", trimmed).lower()
        if ("url(" in compact_lower or _URL_CALL_RE.search(trimmed)) and not _SAFE_URL_INTERNAL_FRAGMENT_RE.match(trimmed):
            return None

    return canonical, raw_val


_CSS_RULE_RE = re.compile(r"([^{}]+)\{([^{}]*)\}")


def _extract_safe_css_rules(root: ET.Element) -> list[tuple[str, str]]:
    """提取 <style> 中的安全静态样式规则（经过 _sanitize_style_attr 白名单消毒），供内联到对应元素后彻底丢弃 <style>。"""
    rules: list[tuple[str, str]] = []
    for elem in root.iter():
        _, local = _split_clark_name(elem.tag)
        if local.lower() != "style":
            continue
        css_text = "".join(elem.itertext())
        if not css_text.strip():
            continue
        css_no_comments = _CSS_COMMENT_RE.sub("", css_text)
        for m in _CSS_RULE_RE.finditer(css_no_comments):
            sel_group = m.group(1).strip()
            body = m.group(2).strip()
            safe_decl = _sanitize_style_attr(body)
            if not safe_decl:
                continue
            for sel in sel_group.split(","):
                s = sel.strip()
                if s and re.fullmatch(r"[.#]?[A-Za-z_][A-Za-z0-9_-]*", s):
                    rules.append((s, safe_decl))
    return rules


def _inline_css_rules_for_elem(source: ET.Element, normalized_tag: str, rules: list[tuple[str, str]]) -> str | None:
    if not rules:
        return None
    elem_classes = set(str(source.attrib.get("class") or "").split())
    elem_id = str(source.attrib.get("id") or "").strip()
    matched: list[str] = []
    for sel, decl in rules:
        if sel.startswith(".") and sel[1:] in elem_classes:
            matched.append(decl)
        elif sel.startswith("#") and elem_id and sel[1:] == elem_id:
            matched.append(decl)
        elif not sel.startswith((".", "#")) and sel.lower() == normalized_tag:
            matched.append(decl)
    if not matched:
        return None
    return "; ".join(matched)


def _rebuild_safe_element(
    source: ET.Element,
    *,
    is_root: bool = False,
    css_rules: list[tuple[str, str]] | None = None,
) -> ET.Element | None:
    """递归按白名单标签与属性重建安全 SVG DOM 节点；非法节点及其整棵子树将被丢弃，并将安全 <style> 规则内联。"""
    elem_ns, local_tag = _split_clark_name(source.tag)
    if elem_ns and elem_ns != _SVG_NS:
        return None

    normalized_tag = local_tag.lower()
    if is_root and normalized_tag != "svg":
        raise SVGSanitizationError(f"SVG 根节点必须为 <svg>，当前为 <{local_tag}>")
    if normalized_tag not in ALLOWED_SVG_TAGS:
        return None

    clean_attrs: dict[str, str] = {}
    for raw_key, raw_val in source.attrib.items():
        attr_ns, attr_local = _split_clark_name(raw_key)
        sanitized = _sanitize_attr_value(attr_ns, attr_local, str(raw_val))
        if sanitized is not None:
            k, v = sanitized
            clean_attrs[k] = v

    # 将原 <style> 块里通过白名单消毒的规则内联进元素的 style 属性（防止丢弃 <style> 后 .wire 隐身或 .box 变黑）
    if css_rules:
        inlined = _inline_css_rules_for_elem(source, normalized_tag, css_rules)
        if inlined:
            existing_style = clean_attrs.get("style", "").strip()
            clean_attrs["style"] = f"{inlined}; {existing_style}" if existing_style else inlined

    out_tag = _CANONICAL_TAG_NAME.get(normalized_tag, normalized_tag)
    clean_elem = ET.Element(f"{{{_SVG_NS}}}{out_tag}", clean_attrs)
    if normalized_tag in _TEXT_CONTAINER_TAGS and source.text is not None:
        clean_elem.text = source.text

    for child in list(source):
        clean_child = _rebuild_safe_element(child, is_root=False, css_rules=css_rules)
        if clean_child is not None:
            if normalized_tag in _TEXT_CONTAINER_TAGS and child.tail is not None:
                clean_child.tail = child.tail
            clean_elem.append(clean_child)

    return clean_elem


def _preprocess_and_validate_xml_header(raw_svg: str) -> str:
    """预处理代码围栏并在 XML 解析前拦截 DOCTYPE/ENTITY（XXE）及危险处理指令。"""
    if not isinstance(raw_svg, str):
        raise SVGSanitizationError("待消毒的 SVG 内容必须为字符串")
    if "\x00" in raw_svg:
        raise SVGSanitizationError("SVG 输入包含非法空字节")

    cleaned = raw_svg.lstrip("\ufeff").strip()
    matched_fence = _SVG_FENCE_RE.match(cleaned)
    if matched_fence:
        cleaned = matched_fence.group(1).strip()

    if not cleaned:
        raise SVGSanitizationError("SVG 内容不能为空")
    if len(cleaned) > _MAX_SVG_CHARS:
        raise SVGSanitizationError("SVG 内容体积超过安全限制")

    # 在交由 XML 解析器前立即拒绝一切 DTD / 实体定义，彻底拦截 XXE 与实体扩展炸弹
    if _DTD_OR_ENTITY_RE.search(cleaned):
        raise SVGSanitizationError("检测到不允许的 DOCTYPE 或 ENTITY 声明，已拒绝存在 XXE 风险的 SVG")

    # 校验 XML 处理指令：仅允许标准 <?xml ...?> 声明，拦截如 <?xml-stylesheet ...?> 等注入
    for pi_match in _PROCESSING_INSTRUCTION_RE.finditer(cleaned):
        pi_body = pi_match.group(1).strip()
        if not re.match(r"(?i)^xml(?:\s+|$)", pi_body):
            raise SVGSanitizationError("检测到不允许的 XML 处理指令，已拒绝该 SVG 输入")
        if "stylesheet" in pi_body.lower() or "href" in pi_body.lower():
            raise SVGSanitizationError("检测到不安全的 XML 处理指令参数，已拒绝该 SVG 输入")

    return _XML_DECLARATION_RE.sub("", cleaned, count=1).strip()


def _estimate_text_width(content: str, font_size: float) -> float:
    width = 0.0
    for ch in content:
        if ord(ch) > 127:
            width += font_size * 1.02
        else:
            width += font_size * 0.62
    return width


def _parse_float_attr(val: str | None) -> float | None:
    if not val:
        return None
    m = re.match(r"^\s*(-?\d+(?:\.\d+)?)", str(val))
    if not m:
        return None
    try:
        return float(m.group(1))
    except ValueError:
        return None


_TRANSLATE_RE = re.compile(r"translate\(\s*(-?\d+(?:\.\d+)?)(?:[\s,]+(-?\d+(?:\.\d+)?))?\s*\)")


def _extract_translate_offset(transform_val: str | None) -> tuple[float, float]:
    if not transform_val:
        return 0.0, 0.0
    dx, dy = 0.0, 0.0
    for m in _TRANSLATE_RE.finditer(str(transform_val)):
        try:
            dx += float(m.group(1))
            dy += float(m.group(2)) if m.group(2) is not None else 0.0
        except ValueError:
            pass
    return dx, dy


def _auto_expand_clipped_viewbox(root: ET.Element) -> None:
    """若 <text> 标签实际全局坐标（含父级 <g transform='translate(...)'>）超出 viewBox 边界，自动温和外扩防文字裁切。"""
    vb_raw = str(root.attrib.get("viewBox") or "").strip()
    if not vb_raw:
        return
    parts = re.split(r"[\s,]+", vb_raw)
    if len(parts) != 4:
        return
    try:
        vx, vy, vw, vh = (float(p) for p in parts)
    except ValueError:
        return
    if vw <= 0 or vh <= 0:
        return

    min_x, min_y = vx, vy
    max_x, max_y = vx + vw, vy + vh

    def _walk(elem: ET.Element, off_x: float, off_y: float) -> None:
        nonlocal min_x, min_y, max_x, max_y
        dx, dy = _extract_translate_offset(elem.attrib.get("transform"))
        cur_x, cur_y = off_x + dx, off_y + dy
        _, local = _split_clark_name(elem.tag)
        if local.lower() == "text":
            x_raw = _parse_float_attr(elem.attrib.get("x"))
            y_raw = _parse_float_attr(elem.attrib.get("y"))
            txt = "".join(elem.itertext()).strip()
            if x_raw is not None and y_raw is not None and txt:
                gx, gy = cur_x + x_raw, cur_y + y_raw
                fs = _parse_float_attr(elem.attrib.get("font-size")) or 12.0
                fs = max(8.0, min(fs, 36.0))
                tw = _estimate_text_width(txt, fs)
                anchor = str(elem.attrib.get("text-anchor") or "start").strip().lower()
                if anchor == "middle":
                    left_x, right_x = gx - tw / 2.0, gx + tw / 2.0
                elif anchor == "end":
                    left_x, right_x = gx - tw, gx
                else:
                    left_x, right_x = gx, gx + tw
                top_y = gy - fs
                bot_y = gy + fs * 0.35
                pad = 10.0
                if left_x - pad < min_x:
                    min_x = max(vx - 120.0, left_x - pad)
                if right_x + pad > max_x:
                    max_x = min(vx + vw + 140.0, right_x + pad)
                if top_y - pad < min_y:
                    min_y = max(vy - 60.0, top_y - pad)
                if bot_y + pad > max_y:
                    max_y = min(vy + vh + 60.0, bot_y + pad)
        for child in list(elem):
            _walk(child, cur_x, cur_y)

    _walk(root, 0.0, 0.0)

    if min_x < vx or min_y < vy or max_x > vx + vw or max_y > vy + vh:
        new_w = round(max_x - min_x, 1)
        new_h = round(max_y - min_y, 1)
        new_x = round(min_x, 1)
        new_y = round(min_y, 1)
        root.attrib["viewBox"] = f"{new_x:g} {new_y:g} {new_w:g} {new_h:g}"
        # 若首个子元素为铺满旧画布的纯背景 rect，同步拉伸覆盖新画布避免留白边
        children = list(root)
        if children:
            _, first_local = _split_clark_name(children[0].tag)
            if first_local.lower() == "rect":
                rw = _parse_float_attr(children[0].attrib.get("width"))
                rh = _parse_float_attr(children[0].attrib.get("height"))
                rx = _parse_float_attr(children[0].attrib.get("x")) or 0.0
                ry = _parse_float_attr(children[0].attrib.get("y")) or 0.0
                if rw is not None and rh is not None and abs(rw - vw) <= 4 and abs(rh - vh) <= 4 and abs(rx - vx) <= 4 and abs(ry - vy) <= 4:
                    children[0].attrib["x"] = f"{new_x:g}"
                    children[0].attrib["y"] = f"{new_y:g}"
                    children[0].attrib["width"] = f"{new_w:g}"
                    children[0].attrib["height"] = f"{new_h:g}"


def sanitize_svg(raw_svg: str) -> str:
    """使用 XML DOM 解析器按严格白名单标签与属性重建干净 SVG，内联安全样式、修正渐变大小写并自动外扩防文字裁切。"""
    xml_body = _preprocess_and_validate_xml_header(raw_svg)
    try:
        parsed_root = ET.fromstring(xml_body)
    except ET.ParseError as exc:
        raise SVGSanitizationError(f"SVG XML 解析失败: {exc}") from exc

    css_rules = _extract_safe_css_rules(parsed_root)
    clean_root = _rebuild_safe_element(parsed_root, is_root=True, css_rules=css_rules)
    if clean_root is None:
        raise SVGSanitizationError("SVG 根节点未能通过命名空间或标签白名单校验")

    # 兜底补充 viewBox，防止仅写 width/height 时在窄屏或 PDF 中被裁切
    if "viewBox" not in clean_root.attrib:
        w_m = re.match(r"^\s*(\d+(?:\.\d+)?)", str(clean_root.attrib.get("width") or ""))
        h_m = re.match(r"^\s*(\d+(?:\.\d+)?)", str(clean_root.attrib.get("height") or ""))
        if w_m and h_m:
            clean_root.attrib["viewBox"] = f"0 0 {w_m.group(1)} {h_m.group(1)}"

    _auto_expand_clipped_viewbox(clean_root)
    return ET.tostring(clean_root, encoding="unicode")


_SVG_EXTRACT_RE = re.compile(r"(?is)<svg\b[^>]*>.*?</svg>")
_BARE_AMP_RE = re.compile(r"&(?!(?:amp|lt|gt|quot|apos|#\d+|#x[0-9a-fA-F]+);)")
_TEXT_TAG_CONTENT_RE = re.compile(r"(?is)(<(?:text|tspan)\b[^>]*>)(.*?)(</(?:text|tspan)>)")
_FIGURE_REFERENCE_RE = re.compile(
    r"(?:如图所示|如图[甲乙丙丁戊己1-9一二三四]?|下图|右图|左图|上图|图示|图中|"
    r"图[（(][甲乙丙丁1-9a-dA-D][）)]|图\s*[甲乙丙丁1-9]|看图|观察.{0,4}图|"
    r"按要求完成.{0,6}作图|在图.{0,6}(?:画|标)|请.{0,4}画出|示意图如下|电路图如下|装置图如下|光路图如下)"
)


def _escape_inner_lt_in_text_nodes(svg_str: str) -> str:
    """修复 <text>R1 < R2</text> 中未转义的 '<' 导致 XML 解析失败而丢失插图的问题（保留内部 <tspan>）。"""
    def _repl(match: re.Match[str]) -> str:
        open_tag, body, close_tag = match.group(1), match.group(2), match.group(3)
        # 仅转义非合法 tspan 子标签的裸 '<'
        fixed = re.sub(r"<(?!/?tspan\b)", "&lt;", body, flags=re.IGNORECASE)
        return f"{open_tag}{fixed}{close_tag}"

    return _TEXT_TAG_CONTENT_RE.sub(_repl, svg_str)


def safe_sanitize_svg(raw_svg: str) -> str:
    """带温和 XML 容错修复的安全 SVG 消毒入口（修复裸 & 与 <text> 内裸 <，仍严格保留白名单与 XSS/XXE 拦截）。"""
    text = (raw_svg or "").strip()
    if not text:
        return ""
    try:
        return sanitize_svg(text)
    except SVGSanitizationError:
        pass

    # 若混有外围说明文字，先提取 <svg>...</svg> 块；仍先拦截 DOCTYPE/ENTITY
    if _DTD_OR_ENTITY_RE.search(text):
        return ""
    m = _SVG_EXTRACT_RE.search(text)
    candidate = m.group(0).strip() if m else text
    candidate = _BARE_AMP_RE.sub("&amp;", candidate)
    candidate = _escape_inner_lt_in_text_nodes(candidate)
    try:
        return sanitize_svg(candidate)
    except SVGSanitizationError:
        return ""


def text_references_figure(stem_md: str, options: list[str] | None = None) -> bool:
    """判断题目或例题文本是否引用了插图/示意图/作图原图（用于防止有图题丢失插图）。"""
    combined = str(stem_md or "")
    if options:
        combined += "\n" + "\n".join(str(o or "") for o in options)
    return bool(_FIGURE_REFERENCE_RE.search(combined))


def audit_svg_quality(svg_str: str, stem_md: str = "") -> list[str]:
    """对物理/理科 SVG 插图做自动质检，检出残缺电路、无绕向螺线管、缺图甲/图乙、缺刻度尺刻度等典型坏图问题。"""
    text = (svg_str or "").strip()
    if not text:
        return []
    try:
        root = ET.fromstring(text)
    except ET.ParseError:
        return ["SVG 语法损坏"]

    stem = str(stem_md or "")
    shape_tags = {"line", "rect", "circle", "ellipse", "path", "polygon", "polyline"}
    line_count = 0
    path_count = 0
    circle_count = 0
    primitive_count = 0
    invisible_lines = 0
    unfilled_classed_shapes = 0
    texts: list[str] = []
    path_ds: list[str] = []
    horiz_wires: list[tuple[float, float, float]] = []
    hollow_comps: list[tuple[float, float, float, float]] = []

    vb_parts = re.split(r"[\s,]+", str(root.attrib.get("viewBox") or "").strip())
    vb_w = float(vb_parts[2]) if len(vb_parts) == 4 and _parse_float_attr(vb_parts[2]) else 0.0
    vb_h = float(vb_parts[3]) if len(vb_parts) == 4 and _parse_float_attr(vb_parts[3]) else 0.0

    def _has_attr_or_style(el: ET.Element, prop: str) -> bool:
        if el.attrib.get(prop):
            return True
        st = str(el.attrib.get("style") or "").lower()
        return bool(re.search(rf"(?:^|;\s*){prop}\s*:", st))

    def _scan(elem: ET.Element, inherited_stroke: bool, off_x: float, off_y: float, depth: int) -> None:
        nonlocal line_count, path_count, circle_count, primitive_count, invisible_lines, unfilled_classed_shapes
        dx, dy = _extract_translate_offset(elem.attrib.get("transform"))
        cx_off, cy_off = off_x + dx, off_y + dy
        cur_stroke = inherited_stroke or _has_attr_or_style(elem, "stroke")
        _, local = _split_clark_name(elem.tag)
        tag = local.lower()
        if tag == "text":
            t = "".join(elem.itertext()).strip()
            if t:
                texts.append(t)
        elif tag in shape_tags:
            is_bg = False
            if tag == "rect" and depth <= 1 and vb_w > 0 and vb_h > 0:
                rw = _parse_float_attr(elem.attrib.get("width")) or 0.0
                rh = _parse_float_attr(elem.attrib.get("height")) or 0.0
                if abs(rw - vb_w) <= 6 and abs(rh - vb_h) <= 6:
                    is_bg = True
            if not is_bg:
                primitive_count += 1
                if tag == "line":
                    line_count += 1
                    if not cur_stroke:
                        invisible_lines += 1
                    x1, y1 = _parse_float_attr(elem.attrib.get("x1")), _parse_float_attr(elem.attrib.get("y1"))
                    x2, y2 = _parse_float_attr(elem.attrib.get("x2")), _parse_float_attr(elem.attrib.get("y2"))
                    if x1 is not None and y1 is not None and x2 is not None and y2 is not None and abs(y1 - y2) <= 2:
                        horiz_wires.append((min(x1, x2) + cx_off, max(x1, x2) + cx_off, y1 + cy_off))
                elif tag == "path":
                    path_count += 1
                    path_ds.append(str(elem.attrib.get("d") or ""))
                elif tag == "circle":
                    circle_count += 1
                    if str(elem.attrib.get("fill") or "").strip().lower() == "none":
                        ccx = _parse_float_attr(elem.attrib.get("cx"))
                        ccy = _parse_float_attr(elem.attrib.get("cy"))
                        cr = _parse_float_attr(elem.attrib.get("r"))
                        if ccx is not None and ccy is not None and cr is not None and cr >= 8:
                            hollow_comps.append((ccx + cx_off - cr, ccx + cx_off + cr, ccy + cy_off - cr, ccy + cy_off + cr))
                elif tag == "rect":
                    if str(elem.attrib.get("fill") or "").strip().lower() == "none":
                        rx = _parse_float_attr(elem.attrib.get("x"))
                        ry = _parse_float_attr(elem.attrib.get("y"))
                        rw = _parse_float_attr(elem.attrib.get("width"))
                        rh = _parse_float_attr(elem.attrib.get("height"))
                        if rx is not None and ry is not None and rw is not None and rh is not None and 20 <= rw <= 90 and 12 <= rh <= 45:
                            hollow_comps.append((rx + cx_off, rx + cx_off + rw, ry + cy_off, ry + cy_off + rh))
                if elem.attrib.get("class") and not cur_stroke and not _has_attr_or_style(elem, "fill"):
                    unfilled_classed_shapes += 1
        for child in list(elem):
            _scan(child, cur_stroke, cx_off, cy_off, depth + 1)

    _scan(root, False, 0.0, 0.0, 0)

    joined_texts = " ".join(texts)
    issues: list[str] = []

    if invisible_lines >= 2 or unfilled_classed_shapes >= 2:
        issues.append("SVG 依赖已丢失的 CSS class 且缺少显式 stroke/fill，导致导线隐身或元件发黑")

    if primitive_count < 3:
        issues.append("图形过于简略，缺少核心结构图元")

    # 1. 电路图/电学仪器完整性与穿心导线检测（覆盖未直写“电路”二字但涉及电源/开关/滑变/电表的电学题）
    is_electric_stem = "家庭电路" not in stem and any(
        k in stem for k in ("电路", "闭合开关", "滑动变阻器", "电压表", "电流表", "电源电压")
    )
    if is_electric_stem:
        if any(k in stem for k in ("两灯", "灯泡", "电灯", "开关", "电阻", "电表", "电压表", "电流表", "滑动变阻器")):
            if primitive_count < 6:
                issues.append("电路图元件严重残缺（缺少电源、开关或负载符号与闭合导线）")
            elif any(k in stem for k in ("两灯", "L_1", "L₁", "L1")) and circle_count < 2 and "L" not in joined_texts:
                issues.append("电路图未完整画出两盏灯泡（需在白底圆圈内画×并标注 L₁、L₂）及电源开关")
        # 仅在题干明确是电路结构（非纯电压表/电流表表盘读数图，且非“用电压表检测电路故障”外接探测题）时检查对应电表/滑片/电源符号
        is_dial_only = bool(
            re.search(r"(?:电压表|电流表)的?示数如图所示", stem)
            or (("电压表" in stem or "电流表" in stem) and "示数" in stem and "指针" in stem and "闭合开关" not in stem)
        )
        is_handheld_v_probe = "电压表检测" in stem or "电压表检查" in stem or ("电压表" in stem and "分别测得" in stem)
        if not is_dial_only:
            # 提到的电表/电源/滑片必须在图中出现
            if ("V_1" in stem or "V₁" in stem or "V1" in stem) and ("V_2" in stem or "V₂" in stem or "V2" in stem):
                if ("V₁" not in joined_texts and "V1" not in joined_texts) or ("V₂" not in joined_texts and "V2" not in joined_texts):
                    issues.append("题干提到电压表 V₁、V₂，但电路图中未画出对应电压表")
            elif "电压表" in stem and not is_handheld_v_probe and "V" not in joined_texts:
                issues.append("题干提到电压表，但插图中缺少电压表 V")
            if "电流表" in stem and "A" not in joined_texts:
                issues.append("题干提到电流表，但插图中缺少电流表 A")
            if ("滑片" in stem or "滑动变阻器" in stem) and "P" not in joined_texts:
                issues.append("题干提到滑动变阻器滑片 P，但插图缺少标准滑变符号及滑片 P")
            if "电源" in stem and not any(k in joined_texts for k in ("+", "-", "＋", "－", "电源", "U", "220")):
                issues.append("电路图缺少电源符号（长细正极+与短粗负极-）")
        # 检测透明空心元件被横穿导线一穿而过
        wire_cuts = 0
        for lx1, lx2, ly in horiz_wires:
            for bx1, bx2, by1, by2 in hollow_comps:
                if by1 + 3 <= ly <= by2 - 3 and lx1 < bx1 + 2 and lx2 > bx2 - 2:
                    wire_cuts += 1
        if wire_cuts > 0:
            issues.append("导线直接穿过了电阻/灯泡/电表内部（元件需用白色 fill='#ffffff' 覆盖或导线在元件边缘断开）")

    # 2. 家庭电路作图题检测（开关+灯泡+三孔插座缺少清晰标注或结构）
    if "三孔插座" in stem and ("开关" in stem or "灯泡" in stem):
        if "开关" not in joined_texts and "插座" not in joined_texts:
            issues.append("家庭电路元件缺少“开关”“灯泡”“三孔插座”中文标注及接线点")

    # 3. 通电螺线管绕向检测：仅画单条 Q 波浪线无法用右手螺旋定则判断 N/S 极
    if "螺线管" in stem:
        single_wave_only = path_count == 1 and line_count < 3 and any("Q" in d or "q" in d for d in path_ds)
        if single_wave_only or (line_count + path_count) < 5:
            issues.append("通电螺线管未清楚画出正面/背面线圈绕向、电源连接与电流箭头，无法用右手螺旋定则判别磁极")

    # 4. 图甲/图乙双图检测
    if "图甲" in stem and "图乙" in stem:
        if "甲" not in joined_texts or "乙" not in joined_texts:
            issues.append("题干引用了“图甲”与“图乙”，但插图未分别完整绘制并标注“图甲”“图乙”")

    # 5. 刻度尺读数题检测
    if "刻度尺" in stem and any(k in stem for k in ("分度值", "读数", "长度", "测量")):
        if line_count < 8:
            issues.append("刻度尺插图缺少清晰主/副刻度线与数值标注")

    # 6. 电能表读数图检测：最后一位小数位须有独立红框/分格区分，不能把 5 位数字挤在同一个白框内
    if "电能表" in stem and "示数" in stem:
        rect_cnt = sum(1 for el in root.iter() if _split_clark_name(el.tag)[1].lower() == "rect")
        if rect_cnt < 5:
            issues.append("电能表表盘缺少 5 格数字窗口（前 4 位整数黑框 + 最后 1 位小数红框）")

    return issues


_URL_FRAGMENT_EXTRACT_RE = re.compile(r"url\(\s*#([A-Za-z_][A-Za-z0-9_.:-]*)\s*\)", re.IGNORECASE)
_POLY_COORD_RE = re.compile(r"-?\d+(?:\.\d+)?")
_PATH_TOKEN_RE = re.compile(r"[MmLlHhVvZz]|-?\d+(?:\.\d+)?")


def _extract_first_stop_color(grad_elem: ET.Element) -> str:
    for child in grad_elem.iter():
        _, local = _split_clark_name(child.tag)
        if local.lower() != "stop":
            continue
        sc = str(child.attrib.get("stop-color") or "").strip()
        if sc:
            return sc
        st = str(child.attrib.get("style") or "")
        m = re.search(r"stop-color\s*:\s*([^;]+)", st, flags=re.IGNORECASE)
        if m and m.group(1).strip():
            return m.group(1).strip()
    return "#e2e8f0"


def _extract_marker_color(marker_elem: ET.Element) -> str | None:
    for child in marker_elem.iter():
        _, local = _split_clark_name(child.tag)
        if local.lower() in ("path", "polygon", "polyline", "circle", "rect"):
            for prop in ("fill", "stroke"):
                val = str(child.attrib.get(prop) or "").strip()
                if val and val.lower() not in ("none", "transparent"):
                    return val
    return None


def _extract_segment_endpoints(elem: ET.Element, local_tag: str) -> tuple[tuple[float, float], tuple[float, float]] | None:
    """提取 <line>、<polyline> 或简单直线 <path> 的首尾方向段，供 PyMuPDF 渲染补画 <marker> 箭头。"""
    if local_tag == "line":
        x1 = _parse_float_attr(elem.attrib.get("x1"))
        y1 = _parse_float_attr(elem.attrib.get("y1"))
        x2 = _parse_float_attr(elem.attrib.get("x2"))
        y2 = _parse_float_attr(elem.attrib.get("y2"))
        if None not in (x1, y1, x2, y2):
            return (x1, y1), (x2, y2)  # type: ignore[return-value]
        return None
    if local_tag == "polyline":
        nums = [float(x) for x in _POLY_COORD_RE.findall(str(elem.attrib.get("points") or ""))]
        if len(nums) >= 4:
            return (nums[-4], nums[-3]), (nums[-2], nums[-1])
        return None
    if local_tag == "path":
        tokens = _PATH_TOKEN_RE.findall(str(elem.attrib.get("d") or ""))
        pts: list[tuple[float, float]] = []
        i = 0
        cmd = ""
        cx, cy = 0.0, 0.0
        while i < len(tokens):
            tk = tokens[i]
            if tk in "MmLlHhVvZz":
                cmd = tk
                i += 1
                continue
            try:
                if cmd in ("M", "L") and i + 1 < len(tokens):
                    cx, cy = float(tokens[i]), float(tokens[i + 1])
                    pts.append((cx, cy))
                    i += 2
                elif cmd in ("m", "l") and i + 1 < len(tokens):
                    cx += float(tokens[i])
                    cy += float(tokens[i + 1])
                    pts.append((cx, cy))
                    i += 2
                elif cmd == "H":
                    cx = float(tokens[i])
                    pts.append((cx, cy))
                    i += 1
                elif cmd == "h":
                    cx += float(tokens[i])
                    pts.append((cx, cy))
                    i += 1
                elif cmd == "V":
                    cy = float(tokens[i])
                    pts.append((cx, cy))
                    i += 1
                elif cmd == "v":
                    cy += float(tokens[i])
                    pts.append((cx, cy))
                    i += 1
                else:
                    break
            except ValueError:
                break
        if len(pts) >= 2:
            return pts[-2], pts[-1]
    return None


def _make_arrow_polygon(tip: tuple[float, float], tail: tuple[float, float], color: str, size: float = 8.5) -> ET.Element | None:
    dx = tip[0] - tail[0]
    dy = tip[1] - tail[1]
    dist = math.hypot(dx, dy)
    if dist < 1e-3:
        return None
    ux, uy = dx / dist, dy / dist
    px, py = -uy, ux
    bx, by = tip[0] - ux * size, tip[1] - uy * size
    half_w = size * 0.44
    p1 = f"{tip[0]:.1f},{tip[1]:.1f}"
    p2 = f"{bx + px * half_w:.1f},{by + py * half_w:.1f}"
    p3 = f"{bx - px * half_w:.1f},{by - py * half_w:.1f}"
    return ET.Element(f"{{{_SVG_NS}}}polygon", {"points": f"{p1} {p2} {p3}", "fill": color})


def render_svg_to_png_bytes(svg_str: str, *, dpi: int = 144) -> bytes | None:
    """将静态 SVG 渲染为高清白底 PNG 字节流（专供视觉模型图文一致性审查与抽检，不修改存储原 SVG）。

    兼容 PyMuPDF nanosvg 的两项已知局限：
    1) 将 <linearGradient>/<radialGradient> 的 url(#id) 展平为首停靠点纯色，防止渲染为全黑块；
    2) 为使用 marker-end/marker-start 的直线与折线在临时副本上补画实心箭头三角形，确保箭头清晰可见。
    """
    clean_svg = safe_sanitize_svg(svg_str)
    if not clean_svg:
        return None
    try:
        import pymupdf  # 延迟导入避免非渲染场景开销
    except Exception:
        return None

    try:
        orig_root = ET.fromstring(clean_svg)
        root = copy.deepcopy(orig_root)

        # 1. 收集渐变首色映射与 marker 颜色映射
        grad_colors: dict[str, str] = {}
        marker_colors: dict[str, str] = {}
        for el in root.iter():
            _, local = _split_clark_name(el.tag)
            low = local.lower()
            eid = str(el.attrib.get("id") or "").strip()
            if not eid:
                continue
            if low in ("lineargradient", "radialgradient"):
                grad_colors[eid] = _extract_first_stop_color(el)
            elif low == "marker":
                mc = _extract_marker_color(el)
                if mc:
                    marker_colors[eid] = mc

        # 2. 替换渐变 url(#id) 为纯色，并为 marker-end/marker-start 补画实心箭头
        def _patch_tree(parent: ET.Element) -> None:
            new_arrows: list[ET.Element] = []
            for child in list(parent):
                _, local = _split_clark_name(child.tag)
                low = local.lower()

                if grad_colors:
                    for attr in ("fill", "stroke"):
                        val = str(child.attrib.get(attr) or "")
                        if "url(#" in val.lower():
                            m = _URL_FRAGMENT_EXTRACT_RE.search(val)
                            if m and m.group(1) in grad_colors:
                                child.attrib[attr] = grad_colors[m.group(1)]
                    st = str(child.attrib.get("style") or "")
                    if "url(#" in st.lower():
                        child.attrib["style"] = _URL_FRAGMENT_EXTRACT_RE.sub(
                            lambda m: grad_colors.get(m.group(1), m.group(0)),
                            st,
                        )

                if low in ("line", "polyline", "path"):
                    seg = _extract_segment_endpoints(child, low)
                    if seg is not None:
                        p_start, p_end = seg
                        fallback_color = str(child.attrib.get("stroke") or "").strip() or "#1e293b"
                        if fallback_color.lower() in ("none", "transparent"):
                            fallback_color = "#1e293b"
                        me = str(child.attrib.get("marker-end") or "")
                        if me:
                            m = _URL_FRAGMENT_EXTRACT_RE.search(me)
                            col = marker_colors.get(m.group(1), fallback_color) if m else fallback_color
                            poly = _make_arrow_polygon(p_end, p_start, col)
                            if poly is not None:
                                if child.attrib.get("transform"):
                                    poly.attrib["transform"] = child.attrib["transform"]
                                new_arrows.append(poly)
                        ms = str(child.attrib.get("marker-start") or "")
                        if ms:
                            m = _URL_FRAGMENT_EXTRACT_RE.search(ms)
                            col = marker_colors.get(m.group(1), fallback_color) if m else fallback_color
                            poly = _make_arrow_polygon(p_start, p_end, col)
                            if poly is not None:
                                if child.attrib.get("transform"):
                                    poly.attrib["transform"] = child.attrib["transform"]
                                new_arrows.append(poly)

                _patch_tree(child)

            for arrow in new_arrows:
                parent.append(arrow)

        _patch_tree(root)

        # 3. 规范画布尺寸并补白底
        vb_parts = re.split(r"[\s,]+", str(root.attrib.get("viewBox") or "").strip())
        vx, vy, vw, vh = 0.0, 0.0, 400.0, 240.0
        if len(vb_parts) == 4:
            try:
                vx, vy, vw, vh = (float(p) for p in vb_parts)
            except ValueError:
                pass
        if vw <= 0:
            vw = 400.0
        if vh <= 0:
            vh = 240.0
        root.attrib["viewBox"] = f"{vx:g} {vy:g} {vw:g} {vh:g}"
        w_attr = str(root.attrib.get("width") or "").strip()
        h_attr = str(root.attrib.get("height") or "").strip()
        if not w_attr or "%" in w_attr:
            root.attrib["width"] = f"{vw:g}"
        if not h_attr or "%" in h_attr:
            root.attrib["height"] = f"{vh:g}"

        bg = ET.Element(
            f"{{{_SVG_NS}}}rect",
            {"x": f"{vx:g}", "y": f"{vy:g}", "width": f"{vw:g}", "height": f"{vh:g}", "fill": "#ffffff"},
        )
        root.insert(0, bg)

        svg_bytes = ET.tostring(root, encoding="utf-8", xml_declaration=False)
        svg_doc = pymupdf.open(stream=svg_bytes, filetype="svg")
        try:
            pdf_bytes = svg_doc.convert_to_pdf()
        finally:
            svg_doc.close()

        pdf_doc = pymupdf.open("pdf", pdf_bytes)
        try:
            if len(pdf_doc) == 0:
                return None
            pix = pdf_doc[0].get_pixmap(dpi=dpi, alpha=False)
            return pix.tobytes("png")
        finally:
            pdf_doc.close()
    except Exception:
        return None
