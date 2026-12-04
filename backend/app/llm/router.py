"""统一 OpenAI 兼容三角色 LLMRouter（配置继承、并发限流、指数退避重试与严格脱敏）。"""

from __future__ import annotations

import asyncio
import base64
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
import logging
import re
import time
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
import weakref

import httpx

from app.config.loader import ConfigLoader
from app.config.models import LLMRoleConfig
from app.config.secrets_store import SecretsStore
from app.llm.json_repair import parse_structured_json
from app.llm.models import (
    LLMConfigError,
    LLMRequestError,
    LLMResponse,
    LLMRole,
    TokenUsage,
    VALID_LLM_ROLES,
)

logger = logging.getLogger(__name__)

# 可退避重试的 HTTP 状态码（限流 429 与服务端 5xx）
_RETRYABLE_STATUS_CODES: frozenset[int] = frozenset({429})
_SENSITIVE_QUERY_KEYS: frozenset[str] = frozenset({"api_key", "apikey", "key", "token", "access_token"})
_BEARER_TOKEN_RE = re.compile(r"(?i)(Bearer\s+)([^\s\"']+)")


def _sanitize_url(url: str) -> str:
    """对 URL 查询参数中的潜在密钥字段做脱敏处理。"""
    if not url or "?" not in url:
        return url
    try:
        parts = urlsplit(url)
        pairs = parse_qsl(parts.query, keep_blank_values=True)
        masked_pairs = [
            (
                key,
                SecretsStore.mask_secret(val) if key.lower() in _SENSITIVE_QUERY_KEYS and val else val,
            )
            for key, val in pairs
        ]
        return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(masked_pairs), parts.fragment))
    except Exception:
        return url


def _sanitize_text(text: str, *secrets: str) -> str:
    """对错误文本或日志消息中的明文 API Key 与 Bearer 凭据执行全面脱敏掩码。"""
    sanitized = text
    unique_secrets = sorted({s.strip() for s in secrets if s and s.strip()}, key=len, reverse=True)
    for secret in unique_secrets:
        masked = SecretsStore.mask_secret(secret)
        if len(secret) >= 4:
            sanitized = sanitized.replace(secret, masked)
        else:
            sanitized = re.sub(rf"(?i)(Bearer\s+){re.escape(secret)}", rf"\1{masked}", sanitized)

    def _mask_bearer(match: re.Match[str]) -> str:
        prefix, token = match.group(1), match.group(2)
        return f"{prefix}{SecretsStore.mask_secret(token)}"

    return _BEARER_TOKEN_RE.sub(_mask_bearer, sanitized)


def _build_chat_completions_url(base_url: str) -> str:
    """按 OpenAI 兼容规范构造 /chat/completions 请求地址。"""
    normalized = base_url.strip().rstrip("/")
    if normalized.endswith("/chat/completions"):
        return normalized
    return f"{normalized}/chat/completions"


def _is_loopback_endpoint(url: str) -> bool:
    """判断目标端点是否为本机回环服务（如本地 Ollama/vLLM 或本地测试桩）。"""
    try:
        host = (urlsplit(url).hostname or "").strip().lower()
    except Exception:
        return False
    return host in {"127.0.0.1", "localhost", "::1"}


def _is_retryable_status(status_code: int) -> bool:
    """判断 HTTP 状态码是否属于可退避重试的限流或临时服务故障。"""
    return status_code in _RETRYABLE_STATUS_CODES or 500 <= status_code < 600


def _compute_backoff_seconds(attempt: int, response: httpx.Response | None = None) -> float:
    """计算指数退避等待秒数（2^attempt），并尊重服务端 Retry-After 提示。"""
    base_delay = float(1 << attempt)
    if response is None:
        return base_delay
    raw_retry_after = response.headers.get("Retry-After")
    if not raw_retry_after:
        return base_delay
    try:
        parsed = float(raw_retry_after.strip())
        if parsed > 0:
            return max(base_delay, parsed)
    except ValueError:
        pass
    return base_delay


def _extract_message_content(payload: dict[str, Any]) -> str:
    """从 OpenAI 兼容响应体提取助手文本内容。"""
    choices = payload.get("choices")
    if not isinstance(choices, list) or not choices:
        raise LLMRequestError("大模型响应缺少有效的 choices 字段")

    first_choice = choices[0]
    if not isinstance(first_choice, dict):
        raise LLMRequestError("大模型响应 choices[0] 结构无效")

    message = first_choice.get("message")
    if not isinstance(message, dict):
        raise LLMRequestError("大模型响应缺少 message 对象")

    content = message.get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        text_parts: list[str] = []
        for item in content:
            if isinstance(item, dict) and item.get("type") == "text" and isinstance(item.get("text"), str):
                text_parts.append(item["text"])
        return "".join(text_parts)
    if content is None:
        refusal = message.get("refusal")
        if refusal:
            raise LLMRequestError(f"大模型拒绝返回有效内容: {refusal}")
        return ""
    return str(content)


def _extract_token_usage(payload: dict[str, Any]) -> TokenUsage:
    """从响应 usage 字段提取非负 TokenUsage 计数。"""
    raw_usage = payload.get("usage")
    if not isinstance(raw_usage, dict):
        return TokenUsage()

    prompt_tokens = max(0, int(raw_usage.get("prompt_tokens") or 0))
    completion_tokens = max(0, int(raw_usage.get("completion_tokens") or 0))
    raw_total = raw_usage.get("total_tokens")
    total_tokens = (
        max(0, int(raw_total)) if raw_total is not None else prompt_tokens + completion_tokens
    )
    return TokenUsage(
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        total_tokens=total_tokens,
    )


class LLMRouter:
    """统一 OpenAI 兼容三角色（vision / generation / verification）大模型路由客户端。"""

    def __init__(
        self,
        config_loader: ConfigLoader,
        http_client: httpx.AsyncClient | None = None,
        sleep_func: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._config_loader = config_loader
        self._http_client = http_client
        self._sleep_func = sleep_func
        self._semaphores_by_loop: weakref.WeakKeyDictionary[
            asyncio.AbstractEventLoop, dict[tuple[LLMRole, int], asyncio.Semaphore]
        ] = weakref.WeakKeyDictionary()

    def resolve_role_config(self, role: LLMRole) -> LLMRoleConfig:
        """动态解析指定角色的大模型配置，缺省字段自动回退到 llm.default。"""
        if role not in VALID_LLM_ROLES:
            raise LLMConfigError(f"不支持的 LLM 角色: {role}，合法角色为 {VALID_LLM_ROLES}")

        settings = self._config_loader.load()
        default_cfg = settings.llm.default
        role_cfg: LLMRoleConfig = getattr(settings.llm, role)

        merged_base_url = role_cfg.base_url.strip() or default_cfg.base_url.strip()
        merged_api_key = role_cfg.api_key.strip() or default_cfg.api_key.strip()
        merged_model = role_cfg.model.strip() or default_cfg.model.strip()
        merged_timeout = (
            role_cfg.timeout_seconds
            if role_cfg.timeout_seconds is not None
            else default_cfg.timeout_seconds
        )
        merged_retries = (
            role_cfg.max_retries
            if role_cfg.max_retries is not None
            else default_cfg.max_retries
        )
        merged_temperature = (
            role_cfg.temperature
            if role_cfg.temperature is not None
            else default_cfg.temperature
        )
        merged_concurrency = (
            role_cfg.max_concurrency
            if role_cfg.max_concurrency is not None
            else default_cfg.max_concurrency
        )

        if not merged_base_url:
            raise LLMConfigError(
                f"LLM 角色 '{role}' 缺少必填配置 base_url（且 llm.default.base_url 为空）"
            )
        if not merged_base_url.lower().startswith(("http://", "https://")):
            raise LLMConfigError(
                f"LLM 角色 '{role}' 的 base_url 必须以 http:// 或 https:// 开头"
            )
        if not merged_model:
            raise LLMConfigError(
                f"LLM 角色 '{role}' 缺少必填配置 model（且 llm.default.model 为空）"
            )
        if merged_timeout is not None and merged_timeout <= 0:
            raise LLMConfigError(f"LLM 角色 '{role}' 的 timeout_seconds 必须大于 0")
        if merged_retries is not None and merged_retries < 0:
            raise LLMConfigError(f"LLM 角色 '{role}' 的 max_retries 不能为负数")
        if merged_concurrency is not None and merged_concurrency < 1:
            raise LLMConfigError(f"LLM 角色 '{role}' 的 max_concurrency 必须大于等于 1")

        return LLMRoleConfig(
            base_url=merged_base_url,
            api_key=merged_api_key,
            model=merged_model,
            timeout_seconds=merged_timeout,
            max_retries=merged_retries,
            temperature=merged_temperature,
            max_concurrency=merged_concurrency,
        )

    @asynccontextmanager
    async def _acquire_concurrency_slot(
        self, role: LLMRole, max_concurrency: int | None
    ) -> AsyncIterator[None]:
        """按当前事件循环与角色动态获取并发信号量，未配置上限时不加限制。"""
        if max_concurrency is None:
            yield
            return
        loop = asyncio.get_running_loop()
        loop_semaphores = self._semaphores_by_loop.get(loop)
        if loop_semaphores is None:
            loop_semaphores = {}
            self._semaphores_by_loop[loop] = loop_semaphores

        cache_key = (role, max_concurrency)
        semaphore = loop_semaphores.get(cache_key)
        if semaphore is None:
            semaphore = asyncio.Semaphore(max_concurrency)
            loop_semaphores[cache_key] = semaphore

        async with semaphore:
            yield

    @asynccontextmanager
    async def _borrow_client(
        self, timeout_seconds: float | None, endpoint: str
    ) -> AsyncIterator[httpx.AsyncClient]:
        """复用外部注入的 AsyncClient，或按当次配置生命周期创建并安全关闭临时客户端。"""
        if self._http_client is not None:
            yield self._http_client
            return
        client_kwargs: dict[str, Any] = {}
        if timeout_seconds is not None:
            client_kwargs["timeout"] = timeout_seconds
        if _is_loopback_endpoint(endpoint):
            # 本机回环服务强制直连，防止宿主机系统外网代理环境变量干扰本地模型调用
            client_kwargs["trust_env"] = False
        try:
            client = httpx.AsyncClient(**client_kwargs)
        except ImportError as exc:
            raise LLMRequestError(
                f"初始化 HTTP 客户端失败（如启用了 SOCKS 代理请安装 httpx[socks] 或改用 HTTP 代理）: {exc}"
            ) from exc
        async with client:
            yield client

    async def chat(
        self,
        role: LLMRole,
        messages: list[dict[str, Any]],
        *,
        json_mode: bool = False,
        temperature: float | None = None,
    ) -> LLMResponse:
        """向指定角色对应的 OpenAI 兼容端点发送对话补全请求，含限流并发与指数退避重试。"""
        if not messages:
            raise ValueError("messages 列表不能为空")

        cfg = self.resolve_role_config(role)
        endpoint = _build_chat_completions_url(cfg.base_url)
        effective_temp = temperature if temperature is not None else cfg.temperature
        max_retries = cfg.max_retries if cfg.max_retries is not None else 0

        headers: dict[str, str] = {"Content-Type": "application/json"}
        if cfg.api_key:
            headers["Authorization"] = f"Bearer {cfg.api_key}"

        payload: dict[str, Any] = {
            "model": cfg.model,
            "messages": messages,
        }
        if effective_temp is not None:
            payload["temperature"] = effective_temp
        if json_mode:
            payload["response_format"] = {"type": "json_object"}

        async with self._borrow_client(cfg.timeout_seconds, endpoint) as client:
            return await self._send_with_retry(
                client=client,
                role=role,
                cfg=cfg,
                endpoint=endpoint,
                headers=headers,
                payload=payload,
                max_retries=max_retries,
            )

    async def _send_with_retry(
        self,
        *,
        client: httpx.AsyncClient,
        role: LLMRole,
        cfg: LLMRoleConfig,
        endpoint: str,
        headers: dict[str, str],
        payload: dict[str, Any],
        max_retries: int,
    ) -> LLMResponse:
        """执行带并发信号量保护与 429/5xx/超时退避重试的 HTTP 请求循环。"""
        safe_endpoint = _sanitize_url(endpoint)
        last_error_msg = ""

        for attempt in range(max_retries + 1):
            post_kwargs: dict[str, Any] = {"headers": headers, "json": payload}
            if self._http_client is not None and cfg.timeout_seconds is not None:
                post_kwargs["timeout"] = cfg.timeout_seconds

            response: httpx.Response | None = None
            try:
                async with self._acquire_concurrency_slot(role, cfg.max_concurrency):
                    response = await client.post(endpoint, **post_kwargs)
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                sanitized_exc = _sanitize_text(str(exc), cfg.api_key)
                last_error_msg = (
                    f"LLM 角色 '{role}' 请求 {safe_endpoint} 网络或超时异常: {sanitized_exc}"
                )
                logger.warning("%s（第 %d/%d 次尝试）", last_error_msg, attempt + 1, max_retries + 1)
                if attempt < max_retries:
                    await self._sleep_func(_compute_backoff_seconds(attempt))
                    continue
                raise LLMRequestError(last_error_msg) from exc

            if response.status_code == 200:
                try:
                    data = response.json()
                except ValueError as exc:
                    raise LLMRequestError(
                        f"LLM 角色 '{role}' 返回了非法的 JSON 响应体: {_sanitize_text(str(exc), cfg.api_key)}"
                    ) from exc

                if not isinstance(data, dict):
                    raise LLMRequestError(f"LLM 角色 '{role}' 响应根节点必须为 JSON 对象")

                content = _extract_message_content(data)
                usage = _extract_token_usage(data)
                model_name = str(data.get("model") or cfg.model)
                return LLMResponse(content=content, model=model_name, role=role, usage=usage)

            body_preview = _sanitize_text(response.text[:300], cfg.api_key)
            last_error_msg = (
                f"LLM 角色 '{role}' 请求失败，HTTP 状态码 {response.status_code}，"
                f"端点 {safe_endpoint}，响应摘要: {body_preview}"
            )
            if _is_retryable_status(response.status_code):
                logger.warning("%s（第 %d/%d 次尝试）", last_error_msg, attempt + 1, max_retries + 1)
                if attempt < max_retries:
                    await self._sleep_func(_compute_backoff_seconds(attempt, response))
                    continue
                raise LLMRequestError(last_error_msg)

            logger.error("%s（不可重试状态码）", last_error_msg)
            raise LLMRequestError(last_error_msg)

        raise LLMRequestError(last_error_msg or f"LLM 角色 '{role}' 请求重试耗尽")

    async def chat_json(
        self,
        role: LLMRole,
        messages: list[dict[str, Any]],
        *,
        temperature: float | None = None,
    ) -> tuple[dict[str, Any] | list[Any], TokenUsage]:
        """以 JSON 模式请求大模型并自动执行围栏/LaTeX 容错修复解析，返回结构化数据与 Token 用量。"""
        response = await self.chat(role, messages, json_mode=True, temperature=temperature)
        parsed = parse_structured_json(response.content)
        return parsed, response.usage

    async def vision_extract(
        self,
        image_bytes: bytes,
        mime_type: str,
        prompt: str,
    ) -> LLMResponse:
        """将图像字节编码为 OpenAI image_url base64 Data URI 并路由至 vision 角色解析。"""
        if not image_bytes:
            raise ValueError("图像字节数据不能为空")
        clean_mime = mime_type.strip()
        if not clean_mime:
            raise ValueError("图像 mime_type 不能为空")
        if not prompt or not prompt.strip():
            raise ValueError("视觉识别提示词 prompt 不能为空")

        encoded = base64.b64encode(image_bytes).decode("ascii")
        data_uri = f"data:{clean_mime};base64,{encoded}"
        messages: list[dict[str, Any]] = [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": prompt},
                    {"type": "image_url", "image_url": {"url": data_uri}},
                ],
            }
        ]
        return await self.chat("vision", messages)

    async def test_connection(self, role: LLMRole) -> dict[str, Any]:
        """向指定角色发送极简连通性探针，返回脱敏后的状态、模型与耗时信息。"""
        start = time.monotonic()
        raw_api_key = ""
        fallback_model = ""
        fallback_base_url = ""

        try:
            settings = self._config_loader.load()
            if role in VALID_LLM_ROLES:
                role_cfg = getattr(settings.llm, role)
                default_cfg = settings.llm.default
                raw_api_key = role_cfg.api_key.strip() or default_cfg.api_key.strip()
                fallback_model = role_cfg.model.strip() or default_cfg.model.strip()
                fallback_base_url = _sanitize_url(
                    role_cfg.base_url.strip() or default_cfg.base_url.strip()
                )
        except Exception:
            pass

        try:
            cfg = self.resolve_role_config(role)
            raw_api_key = cfg.api_key
            fallback_model = cfg.model
            fallback_base_url = _sanitize_url(cfg.base_url)

            response = await self.chat(
                role,
                [{"role": "user", "content": "Reply with OK."}],
            )
            latency_ms = round((time.monotonic() - start) * 1000.0, 2)
            return {
                "ok": True,
                "role": role,
                "model": response.model,
                "base_url": fallback_base_url,
                "latency_ms": latency_ms,
                "message": f"连接成功，模型 {response.model} 响应正常",
            }
        except (LLMConfigError, LLMRequestError) as exc:
            latency_ms = round((time.monotonic() - start) * 1000.0, 2)
            return {
                "ok": False,
                "role": role,
                "model": fallback_model,
                "base_url": fallback_base_url,
                "latency_ms": latency_ms,
                "message": _sanitize_text(str(exc), raw_api_key),
            }
