"""SVG XML DOM 白名单消毒器：拦截 XXE/实体扩展、危险标签、on* 事件与非法 URI（Review Focus #2）。"""

from __future__ import annotations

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
        "title",
        "desc",
    }
)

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


def _rebuild_safe_element(source: ET.Element, *, is_root: bool = False) -> ET.Element | None:
    """递归按白名单标签与属性重建安全 SVG DOM 节点；非法节点及其整棵子树将被丢弃。"""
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

    clean_elem = ET.Element(f"{{{_SVG_NS}}}{normalized_tag}", clean_attrs)
    if normalized_tag in _TEXT_CONTAINER_TAGS and source.text is not None:
        clean_elem.text = source.text

    for child in list(source):
        clean_child = _rebuild_safe_element(child, is_root=False)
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


def sanitize_svg(raw_svg: str) -> str:
    """使用 XML DOM 解析器按严格白名单标签与属性重建干净 SVG，彻底清除 XSS 与 XXE 载荷。"""
    xml_body = _preprocess_and_validate_xml_header(raw_svg)
    try:
        parsed_root = ET.fromstring(xml_body)
    except ET.ParseError as exc:
        raise SVGSanitizationError(f"SVG XML 解析失败: {exc}") from exc

    clean_root = _rebuild_safe_element(parsed_root, is_root=True)
    if clean_root is None:
        raise SVGSanitizationError("SVG 根节点未能通过命名空间或标签白名单校验")

    return ET.tostring(clean_root, encoding="unicode")
