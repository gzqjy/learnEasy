"""本地离线 OCR 插件适配器（MinerU / PaddleOCR / 通用 HTTP 服务）与动态图像解析路由器。"""

from __future__ import annotations

import base64
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
import ipaddress
import logging
import re
from typing import Any
from urllib.parse import (
    SplitResult,
    parse_qsl,
    quote,
    quote_plus,
    unquote,
    unquote_plus,
    urlencode,
    urlsplit,
    urlunsplit,
)

import httpx

from app.config.loader import ConfigLoader
from app.llm import LLMRouter, TokenUsage
from app.parser.base import (
    BasePageImageParser,
    PageImageParserType,
    ParsedPageResult,
    QualityFlag,
    VlmPageImageParser,
)

logger = logging.getLogger(__name__)

_FIGURE_HINTS: tuple[str, ...] = ("![", "[教材配图", "[配图", "[插图", "[示意图", "[图表", "<svg")
_VALID_QUALITY_FLAGS: frozenset[str] = frozenset({"ok", "low_confidence", "needs_review"})
_SENSITIVE_QUERY_KEYS: frozenset[str] = frozenset(
    {"api_key", "apikey", "key", "token", "access_token", "api_token", "secret", "auth"}
)
_BEARER_TOKEN_RE = re.compile(r"(?i)(Bearer\s+)([^\s\"',;]+)")
_DIRECT_TEXT_KEYS: tuple[str, ...] = (
    "markdown_content",
    "md_content",
    "markdown",
    "text",
    "content",
    "md",
)
_NESTED_OBJ_KEYS: tuple[str, ...] = ("data", "result", "output", "response", "prunedResult")
_COLLECTION_KEYS: tuple[str, ...] = (
    "results",
    "ocrResults",
    "pages",
    "items",
    "outputs",
    "files",
    "documents",
)
_LINE_LIST_KEYS: tuple[str, ...] = ("rec_texts", "texts", "lines")


class OcrPluginError(RuntimeError):
    """本地离线 OCR 插件配置异常、网络通信故障或响应解析失败时抛出的业务异常。"""


def _sanitize_ocr_url(url: str) -> str:
    """对 OCR 服务端点 URL 中的用户凭据与敏感查询参数执行脱敏替换为 [REDACTED]。"""
    if not url:
        return ""
    try:
        parts = urlsplit(url)
        netloc = parts.netloc
        if "@" in netloc:
            _, host_part = netloc.rsplit("@", 1)
            netloc = f"[REDACTED]@{host_part}"
        query = parts.query
        if query:
            pairs = parse_qsl(query, keep_blank_values=True)
            masked_pairs = [
                (
                    k,
                    "[REDACTED]" if k.lower() in _SENSITIVE_QUERY_KEYS and v else v,
                )
                for k, v in pairs
            ]
            query = urlencode(masked_pairs)
        return urlunsplit((parts.scheme, netloc, parts.path, query, parts.fragment))
    except Exception:
        return "[REDACTED_URL]"


def _sanitize_ocr_text(text: str, *secrets: str) -> str:
    """将异常消息或响应体摘要中的明文 api_token、URL 凭据与 Bearer 令牌彻底脱敏。"""
    if not text:
        return ""
    sanitized = text
    unique_secrets = sorted({s.strip() for s in secrets if s and s.strip()}, key=len, reverse=True)
    for secret in unique_secrets:
        if secret in sanitized:
            sanitized = sanitized.replace(secret, "[REDACTED]")
    sanitized = _BEARER_TOKEN_RE.sub(r"\1[REDACTED]", sanitized)
    return sanitized


def _add_secret_variants(sink: set[str], raw_val: str | None) -> None:
    """为单个敏感凭据值收录原文、百分号编解码与加号编解码全形态，防回显绕过。"""
    if not raw_val:
        return
    stripped = raw_val.strip()
    if not stripped:
        return
    decoded_variants = {
        stripped,
        unquote(stripped),
        unquote_plus(stripped),
    }
    for item in decoded_variants:
        cleaned = item.strip()
        if not cleaned:
            continue
        sink.add(cleaned)
        sink.add(quote(cleaned, safe=""))
        sink.add(quote_plus(cleaned))


def _collect_ocr_secrets(api_token: str, parsed_url: SplitResult | None) -> list[str]:
    """从 api_token 与 URL userinfo / 敏感查询参数中汇总待脱敏的所有编码/解码变体。"""
    collected: set[str] = set()
    _add_secret_variants(collected, api_token)

    if parsed_url is not None:
        _add_secret_variants(collected, parsed_url.username)
        _add_secret_variants(collected, parsed_url.password)
        if parsed_url.query:
            for q_key, q_val in parse_qsl(parsed_url.query, keep_blank_values=True):
                if q_key.lower() in _SENSITIVE_QUERY_KEYS and q_val:
                    _add_secret_variants(collected, q_val)
            for raw_pair in parsed_url.query.split("&"):
                if "=" not in raw_pair:
                    continue
                raw_k, raw_v = raw_pair.split("=", 1)
                if unquote(raw_k).strip().lower() in _SENSITIVE_QUERY_KEYS and raw_v:
                    collected.add(raw_v.strip())
                    _add_secret_variants(collected, raw_v)

    return sorted(collected, key=len, reverse=True)


def _is_loopback_endpoint(url: str) -> bool:
    """判断目标端点是否为本机回环地址，若是则自动关闭 trust_env 避免宿主机代理干扰。"""
    try:
        host = (urlsplit(url).hostname or "").strip().lower()
    except Exception:
        return False
    if not host:
        return False
    if host in {"127.0.0.1", "localhost", "::1"}:
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _coerce_bool(value: Any) -> bool:
    """安全将响应中的布尔标记转换为 bool。"""
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    if isinstance(value, str):
        return value.strip().lower() in {"true", "1", "yes", "是"}
    return False


def _extract_text_from_node(node: Any, *, depth: int = 0) -> str:
    """从 MinerU / PaddleOCR / Generic 多样化 JSON 结构中自适应提取规范文本。"""
    if depth > 8 or node is None:
        return ""

    if isinstance(node, str):
        return node.strip()

    if isinstance(node, (list, tuple)):
        # 兼容 PaddleOCR [text, confidence] 形式（第二项为数值或 None）
        if (
            len(node) == 2
            and isinstance(node[0], str)
            and isinstance(node[1], (int, float))
        ):
            return node[0].strip()

        parts: list[str] = []
        for item in node:
            extracted = _extract_text_from_node(item, depth=depth + 1)
            if extracted:
                parts.append(extracted)
        return "\n".join(parts).strip()

    if isinstance(node, dict):
        for key in _DIRECT_TEXT_KEYS:
            val = node.get(key)
            if isinstance(val, str) and val.strip():
                return val.strip()

        for line_key in _LINE_LIST_KEYS:
            line_val = node.get(line_key)
            if isinstance(line_val, list):
                lines = [str(x).strip() for x in line_val if isinstance(x, str) and x.strip()]
                if lines:
                    return "\n".join(lines).strip()

        for obj_key in _NESTED_OBJ_KEYS:
            if obj_key in node:
                extracted = _extract_text_from_node(node.get(obj_key), depth=depth + 1)
                if extracted:
                    return extracted

        for col_key in _COLLECTION_KEYS:
            if col_key in node:
                col_val = node.get(col_key)
                if isinstance(col_val, dict):
                    parts = []
                    for sub_val in col_val.values():
                        extracted = _extract_text_from_node(sub_val, depth=depth + 1)
                        if extracted:
                            parts.append(extracted)
                    if parts:
                        return "\n\n".join(parts).strip()
                elif isinstance(col_val, list):
                    extracted = _extract_text_from_node(col_val, depth=depth + 1)
                    if extracted:
                        return extracted

    return ""


def _extract_meta_from_payload(payload: Any, markdown_content: str) -> tuple[bool, QualityFlag]:
    """从 OCR 响应中提取可选的配图标记与质量标记，缺省时依据内容安全推断。"""
    raw_has_figures: Any = None
    raw_quality_flag: Any = None

    if isinstance(payload, dict):
        if "has_figures" in payload:
            raw_has_figures = payload.get("has_figures")
        elif isinstance(payload.get("data"), dict) and "has_figures" in payload["data"]:
            raw_has_figures = payload["data"].get("has_figures")

        if "quality_flag" in payload:
            raw_quality_flag = payload.get("quality_flag")
        elif isinstance(payload.get("data"), dict) and "quality_flag" in payload["data"]:
            raw_quality_flag = payload["data"].get("quality_flag")

    has_figures = (
        _coerce_bool(raw_has_figures)
        if raw_has_figures is not None
        else any(hint in markdown_content for hint in _FIGURE_HINTS)
    )
    flag_str = str(raw_quality_flag or "ok").strip()
    quality_flag: QualityFlag = (
        flag_str  # type: ignore[assignment]
        if flag_str in _VALID_QUALITY_FLAGS
        else "ok"
    )
    return has_figures, quality_flag


class LocalOcrHttpParser(BasePageImageParser):
    """基于本地 HTTP 接口的离线 OCR 插件适配器（支持 MinerU / PaddleOCR / Generic）。"""

    parser_type: PageImageParserType = "ocr"

    def __init__(
        self,
        config_loader: ConfigLoader,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self._config_loader = config_loader
        self._http_client = http_client

    @asynccontextmanager
    async def _borrow_client(
        self,
        timeout_seconds: float | None,
        endpoint_url: str,
        secrets: tuple[str, ...] = (),
    ) -> AsyncIterator[httpx.AsyncClient]:
        """复用注入客户端或按本机回环策略创建临时 AsyncClient。"""
        if self._http_client is not None:
            yield self._http_client
            return
        client_kwargs: dict[str, Any] = {}
        if timeout_seconds is not None:
            client_kwargs["timeout"] = timeout_seconds
        if _is_loopback_endpoint(endpoint_url):
            # 访问本机回环 OCR 服务时强制直连，屏蔽系统 HTTP/SOCKS 代理环境变量干扰
            client_kwargs["trust_env"] = False
        try:
            client = httpx.AsyncClient(**client_kwargs)
        except ImportError as exc:
            sanitized_exc = _sanitize_ocr_text(str(exc), *secrets)
            raise OcrPluginError(
                f"初始化本地 OCR HTTP 客户端失败（如启用了 SOCKS 代理请检查代理配置）: {sanitized_exc}"
            ) from exc
        async with client:
            yield client

    async def parse_page_image(
        self,
        image_bytes: bytes,
        page_no: int,
        context: dict[str, Any],
    ) -> ParsedPageResult:
        """实时读取 parser.ocr 配置并调用本地 OCR 服务提取单页 Markdown + LaTeX。"""
        if not image_bytes:
            raise ValueError(f"第 {page_no} 页图像字节为空，无法执行 OCR 解析")
        if page_no < 1:
            raise ValueError(f"页码必须大于等于 1，当前为: {page_no}")

        ocr_cfg = self._config_loader.load().parser.ocr
        endpoint_url = (ocr_cfg.endpoint_url or "").strip()
        api_token = (ocr_cfg.api_token or "").strip()
        engine_type = (ocr_cfg.engine_type or "generic").strip().lower()
        timeout_seconds = ocr_cfg.timeout_seconds

        if not endpoint_url:
            raise OcrPluginError(
                "未配置本地 OCR 服务端点 parser.ocr.endpoint_url，请在设置页、配置文件或环境变量中指定"
            )

        try:
            parsed_url = urlsplit(endpoint_url)
        except ValueError as exc:
            fallback_secrets = _collect_ocr_secrets(api_token, None)
            sanitized_exc = _sanitize_ocr_text(str(exc), *fallback_secrets)
            raise OcrPluginError(
                f"本地 OCR 服务端点 URL 格式非法: {sanitized_exc}"
            ) from exc

        all_secrets = _collect_ocr_secrets(api_token, parsed_url)
        safe_url = _sanitize_ocr_url(endpoint_url)

        if not endpoint_url.lower().startswith(("http://", "https://")):
            raise OcrPluginError(
                f"本地 OCR 服务端点 URL 格式非法，必须以 http:// 或 https:// 开头: {safe_url}"
            )

        headers: dict[str, str] = {}
        if api_token:
            headers["Authorization"] = f"Bearer {api_token}"

        post_kwargs: dict[str, Any] = {"headers": headers}
        if self._http_client is not None and timeout_seconds is not None:
            post_kwargs["timeout"] = timeout_seconds

        if engine_type == "paddleocr":
            encoded_b64 = base64.b64encode(image_bytes).decode("ascii")
            post_kwargs["json"] = {
                "image": encoded_b64,
                "images": [encoded_b64],
                "page_no": page_no,
            }
        elif engine_type == "mineru":
            post_kwargs["files"] = {
                "file": (f"page_{page_no}.png", image_bytes, "image/png"),
            }
            post_kwargs["data"] = {
                "page_no": str(page_no),
                "return_md": "true",
            }
        else:
            post_kwargs["files"] = {
                "file": (f"page_{page_no}.png", image_bytes, "image/png"),
            }
            post_kwargs["data"] = {
                "page_no": str(page_no),
                "subject": str(context.get("subject") or ""),
            }

        try:
            async with self._borrow_client(
                timeout_seconds, endpoint_url, tuple(all_secrets)
            ) as client:
                response = await client.post(endpoint_url, **post_kwargs)
        except OcrPluginError:
            raise
        except (httpx.HTTPError, httpx.InvalidURL) as exc:
            sanitized_exc = _sanitize_ocr_text(str(exc), *all_secrets)
            if isinstance(exc, httpx.TimeoutException):
                err_msg = (
                    f"本地 OCR 服务（{engine_type}）请求 {safe_url} 超时异常: {sanitized_exc}"
                )
            elif isinstance(exc, httpx.InvalidURL):
                err_msg = (
                    f"本地 OCR 服务（{engine_type}）端点 URL 无效 {safe_url}: {sanitized_exc}"
                )
            else:
                err_msg = (
                    f"本地 OCR 服务（{engine_type}）请求 {safe_url} 网络或 HTTP 异常: {sanitized_exc}"
                )
            logger.warning("%s", err_msg)
            raise OcrPluginError(err_msg) from exc

        if response.status_code < 200 or response.status_code >= 300:
            raw_preview = response.text[:2000] if response.text else ""
            sanitized_preview = _sanitize_ocr_text(raw_preview, *all_secrets)[:300]
            err_msg = (
                f"本地 OCR 服务（{engine_type}）返回异常 HTTP 状态码 {response.status_code}，"
                f"端点 {safe_url}，响应摘要: {sanitized_preview}"
            )
            logger.warning("%s", err_msg)
            raise OcrPluginError(err_msg)

        content_type = (response.headers.get("Content-Type") or "").lower()
        try:
            payload = response.json()
        except ValueError as exc:
            if "text/markdown" in content_type and response.text and response.text.strip():
                md_text = response.text.strip()
                has_figures = any(hint in md_text for hint in _FIGURE_HINTS)
                return ParsedPageResult(
                    markdown_content=md_text,
                    has_figures=has_figures,
                    quality_flag="ok",
                    usage=TokenUsage(),
                )
            sanitized_body = _sanitize_ocr_text((response.text or "")[:1000], *all_secrets)[:200]
            raise OcrPluginError(
                f"本地 OCR 服务（{engine_type}）返回了非法的 JSON 响应体: {sanitized_body}"
            ) from exc

        markdown_content = _extract_text_from_node(payload)
        if not markdown_content:
            detail_hint = ""
            if isinstance(payload, dict):
                raw_err = payload.get("error") or payload.get("message") or payload.get("msg")
                if raw_err:
                    detail_hint = f"（服务提示：{_sanitize_ocr_text(str(raw_err), *all_secrets)[:200]}）"
            raise OcrPluginError(
                f"本地 OCR 服务（{engine_type}）响应成功，但缺失有效的文本或 Markdown 字段{detail_hint}"
            )

        has_figures, quality_flag = _extract_meta_from_payload(payload, markdown_content)
        return ParsedPageResult(
            markdown_content=markdown_content,
            has_figures=has_figures,
            quality_flag=quality_flag,
            usage=TokenUsage(),
        )


class ConfiguredImageParser(BasePageImageParser):
    """按实时配置 parser.provider 在 VLM 与本地 OCR 插件间动态热切换的图像解析路由器。"""

    def __init__(
        self,
        config_loader: ConfigLoader,
        vlm_parser: BasePageImageParser,
        ocr_parser: BasePageImageParser,
    ) -> None:
        self._config_loader = config_loader
        self._vlm_parser = vlm_parser
        self._ocr_parser = ocr_parser

    def resolve_active_parser(self) -> BasePageImageParser:
        """实时读取 parser.provider，返回当前生效的图像解析器实例。"""
        provider = (self._config_loader.load().parser.provider or "vlm").strip().lower()
        if provider == "ocr":
            return self._ocr_parser
        if provider == "vlm":
            return self._vlm_parser
        raise OcrPluginError(f"不支持的图像解析提供方 parser.provider='{provider}'，仅支持 'vlm' 或 'ocr'")

    @property
    def parser_type(self) -> PageImageParserType:
        """动态反映当前活跃解析器的 parser_type（'vlm' 或 'ocr'）。"""
        return self.resolve_active_parser().parser_type

    async def parse_page_image(
        self,
        image_bytes: bytes,
        page_no: int,
        context: dict[str, Any],
    ) -> ParsedPageResult:
        """将单页图像路由至当前生效的 VLM 或本地 OCR 解析器。"""
        active_parser = self.resolve_active_parser()
        return await active_parser.parse_page_image(image_bytes, page_no, context)


def create_configured_image_parser(
    config_loader: ConfigLoader,
    llm_router: LLMRouter,
    http_client: httpx.AsyncClient | None = None,
) -> ConfiguredImageParser:
    """装配支持 VLM / 本地 OCR 实时热切换的 ConfiguredImageParser。"""
    vlm_parser = VlmPageImageParser(llm_router)
    ocr_parser = LocalOcrHttpParser(config_loader, http_client=http_client)
    return ConfiguredImageParser(config_loader, vlm_parser, ocr_parser)
