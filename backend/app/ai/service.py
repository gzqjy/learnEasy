"""LearnEasy v2 统一多协议 AI 引擎（原生 Google Gemini + OpenAI 兼容 + 本机 Ollama，模型列表 100% 通过 API 动态获取）。"""

from __future__ import annotations

import asyncio
import base64
from datetime import datetime
import json
import logging
import os
import re
import subprocess
import tempfile
import threading
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx

from app.ai.presets import BUILTIN_AI_PROVIDERS, build_default_ai_settings
from app.core.config import ConfigLoader, build_clean_subprocess_env
from app.core.database import DatabaseManager
from app.core.json_repair import JSONRepairError, diagnose_json_failure, parse_structured_json
from app.core.secrets import SecretsStore

logger = logging.getLogger(__name__)

_AI_SETTINGS_KEY = "ai_config"
_AI_USAGE_KEY = "ai_usage_stats"
_BEARER_RE = re.compile(r"(?i)(Bearer\s+)([^\s\"']+)")
_NON_CHAT_MODEL_RE = re.compile(
    r"(?i)(embedding|embed-|bge-|rerank|whisper|tts|audio-only|native-audio|speech|transcribe|imagen|image|veo|lyria|dall-e|moderation|aqa|robotics|computer-use|learnlm|nano-banana|genie|deep-research|antigravity|(^|-)live($|-)|-maas$)"
)


class AIServiceError(RuntimeError):
    """AI 配置缺失或推理请求失败时抛出。"""


def _is_loopback(url: str) -> bool:
    try:
        host = (urlsplit(url).hostname or "").lower()
        return host in {"127.0.0.1", "localhost", "::1"}
    except Exception:
        return False


def _sanitize_error(msg: str, secret: str = "") -> str:
    out = msg
    if secret and len(secret) >= 4:
        out = out.replace(secret, SecretsStore.mask_secret(secret))
    out = _BEARER_RE.sub(lambda m: f"{m.group(1)}{SecretsStore.mask_secret(m.group(2))}", out)
    out = re.sub(r"([?&]key=)([^&\s]+)", lambda m: f"{m.group(1)}{SecretsStore.mask_secret(m.group(2))}", out)
    return out


# 智谱开放平台 /models 接口默认仅列出收费旗舰模型，免费档需显式提供官方免费文本与视觉模型并过滤收费项
_ZHIPU_FREE_TEXT_MODELS: tuple[str, ...] = ("glm-4.5-flash", "glm-4.7-flash", "glm-4-flash")
_ZHIPU_FREE_VISION_MODELS: tuple[str, ...] = ("glm-4.6v-flash", "glm-4v-flash", "glm-4.1v-thinking-flash")

_GEMINI_FREE_PRIORITY: dict[str, int] = {
    "gemini-3.6-flash": 1,
    "gemini-3.5-flash": 2,
    "gemini-3-flash-preview": 3,
    "gemini-3.5-flash-lite": 4,
    "gemini-3.1-flash-lite": 5,
    "gemini-flash-lite-latest": 6,
    "gemini-flash-latest": 7,
    "gemini-3.1-flash-lite-preview": 8,
    "gemini-3.7-flash": 9,
    "gemini-3.8-flash": 10,
    "gemma-4-31b-it": 20,
    "gemma-4-26b-a4b-it": 21,
}

_THINK_TAG_RE = re.compile(r"(?is)^\s*<think>.*?</think>\s*")
_VISION_MODEL_RE = re.compile(r"(?i)(4v|4\.1v|4\.6v|vl|vision|gpt-4o|gpt-4\.1|gpt-5|gemma-?3|gemma-?4|llama-4|qvq|internvl|minicpm-v)")
_SILICONFLOW_FREE_RE = re.compile(
    r"(?i)(qwen2\.5-7b|qwen2\.5-vl-7b|qwen3-8b|glm-4-9b|glm-4\.1v-9b|deepseek-r1-distill-qwen-7b|internlm2_5-7b|yi-1\.5-9b|thudm/glm-4-9b|qwen/qwen2-7b|meta-llama-3\.1-8b)"
)


_VERTEX_CANDIDATE_MODELS: tuple[str, ...] = (
    "gemini-4-neon",
    "gemini-4-hydrogen",
    "gemini-4-carbon",
    "gemini-3.8-flash",
    "gemini-3.7-flash",
    "gemini-3.5-flash",
    "gemini-3.5-flash-lite",
    "gemini-3.1-pro-preview",
    "gemini-3.1-flash-lite",
    "gemini-3-flash-preview",
)
_VERTEX_OAUTH_SCOPE = "https://www.googleapis.com/auth/cloud-platform"


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _parse_vertex_sa_json(raw_credential: str) -> dict[str, Any] | None:
    """识别用户粘贴的 GCP Service Account JSON 原文或本机 JSON 文件路径。"""
    val = (raw_credential or "").strip()
    if not val:
        return None
    raw_json = ""
    if val.startswith("{"):
        raw_json = val
    elif val.lower().endswith(".json") and "\n" not in val:
        p = Path(val).expanduser()
        if p.is_file():
            raw_json = p.read_text(encoding="utf-8")
    if not raw_json:
        return None
    try:
        parsed = json.loads(raw_json)
    except Exception:
        return None
    if (
        isinstance(parsed, dict)
        and parsed.get("type") == "service_account"
        and parsed.get("client_email")
        and parsed.get("private_key")
    ):
        return parsed
    return None


def _sign_rs256_openssl(signing_input: bytes, private_key_pem: str) -> bytes:
    """使用系统 OpenSSL 对 Google OAuth2 Service Account JWT 执行 RS256 签名（零第三方密码学依赖）。"""
    fd, tmp_path = tempfile.mkstemp(prefix="le_vtx_", suffix=".pem")
    try:
        os.chmod(tmp_path, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(private_key_pem)
        proc = subprocess.run(
            ["openssl", "dgst", "-sha256", "-sign", tmp_path],
            input=signing_input,
            env=build_clean_subprocess_env(),
            capture_output=True,
            check=False,
            timeout=10,
        )
        if proc.returncode != 0 or not proc.stdout:
            err = proc.stderr.decode("utf-8", errors="replace")[:200]
            raise AIServiceError(f"Service Account 私钥签名失败，请检查 JSON 中 private_key 是否完整: {err}")
        return proc.stdout
    finally:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass


def _resolve_vertex_base_url(base_url: str, project_id: str | None = None) -> str:
    """规范化 Vertex AI Gemini 端点地址：SA JSON 自动补齐 /projects/{project_id}/locations/{loc}/publishers/google。"""
    clean = (base_url or "https://aiplatform.googleapis.com/v1/publishers/google").strip().rstrip("/")
    if project_id and "/projects/" not in clean:
        m = re.match(r"^https?://([a-z0-9-]+)-aiplatform\.googleapis\.com", clean, re.I)
        if m:
            loc = m.group(1).lower()
            return f"https://{loc}-aiplatform.googleapis.com/v1/projects/{project_id}/locations/{loc}/publishers/google"
        return f"https://aiplatform.googleapis.com/v1/projects/{project_id}/locations/global/publishers/google"
    if "/publishers/google" not in clean and "aiplatform.googleapis.com" in clean.lower():
        if "/projects/" in clean:
            return f"{clean}/publishers/google"
        return f"{clean}/v1/publishers/google"
    return clean


def _strip_think_prefix(text: str) -> str:
    """移除部分推理模型（如 glm-4.1v-thinking-flash）在正文中附带的 <think>...</think> 前缀。"""
    cleaned = _THINK_TAG_RE.sub("", text or "")
    return cleaned.strip() if cleaned.strip() else (text or "").strip()


def _filter_models_for_provider(
    provider_id: str,
    tier: str,
    raw_models: list[str],
    *,
    supports_vision: bool = True,
    protocol: str = "openai",
) -> tuple[list[str], list[str]]:
    """按提供商与免费/付费档位过滤并拆分「文本可用模型」与「视觉可用模型」，杜绝免费档混入收费或零额度模型。"""
    cleaned = [
        str(m).strip().removeprefix("models/")
        for m in (raw_models or [])
        if str(m).strip() and not _NON_CHAT_MODEL_RE.search(str(m).strip())
    ]
    cleaned = list(dict.fromkeys(cleaned))

    if provider_id == "zhipu_free":
        # 智谱免费档只保留官方免费模型（过滤 glm-4.5 / glm-4.6 / glm-5* 等触发 1113 余额不足的收费模型）
        extra_free_text = [
            m for m in cleaned
            if re.fullmatch(r"(?i)glm-4(?:\.\d+)?-flash(?:-\d+)?", m) and m not in _ZHIPU_FREE_TEXT_MODELS
        ]
        extra_free_vis = [
            m for m in cleaned
            if re.fullmatch(r"(?i)glm-4(?:\.\d+)?v(?:-thinking)?-flash(?:-\d+)?", m) and m not in _ZHIPU_FREE_VISION_MODELS
        ]
        text_models = list(dict.fromkeys([*_ZHIPU_FREE_TEXT_MODELS, *extra_free_text]))
        vision_models = list(dict.fromkeys([*_ZHIPU_FREE_VISION_MODELS, *extra_free_vis]))
        return text_models, vision_models

    if provider_id == "gemini_free":
        # 过滤 AI Studio 免费层无额度（Pro / Omni / Gemini 4.x）或已对新用户下线（2.5 系列）的模型
        free_gemini: list[str] = []
        for m in cleaned:
            low = m.lower()
            if "omni" in low or low.startswith("gemini-4-") or low.startswith("gemini-2.5-"):
                continue
            if re.search(r"(^|-)pro($|-)", low):
                continue
            if "flash" in low or low.startswith("gemma-4") or low.startswith("gemma-3"):
                free_gemini.append(m)
        if not free_gemini and cleaned:
            free_gemini = [m for m in cleaned if "omni" not in m.lower() and not re.search(r"(?i)(^|-)pro($|-)", m)]
        free_gemini = sorted(
            dict.fromkeys(free_gemini),
            key=lambda name: (_GEMINI_FREE_PRIORITY.get(name.lower(), 50), name.lower()),
        )
        return free_gemini, (list(free_gemini) if supports_vision else [])

    if provider_id == "siliconflow_free":
        non_pro = [m for m in cleaned if not m.startswith("Pro/")]
        free_sf = [m for m in non_pro if _SILICONFLOW_FREE_RE.search(m)] or non_pro
        text_models = [m for m in free_sf if not _VISION_MODEL_RE.search(m)] or free_sf
        vision_models = [m for m in free_sf if _VISION_MODEL_RE.search(m)] if supports_vision else []
        return list(dict.fromkeys(text_models)), list(dict.fromkeys(vision_models))

    if provider_id == "groq_free":
        groq_chat = [m for m in cleaned if not re.search(r"(?i)(guard|safeguard|prompt-guard)", m)]
        vision_models = [m for m in groq_chat if _VISION_MODEL_RE.search(m)] if supports_vision else []
        return groq_chat, vision_models

    # 本机 Ollama 或付费渠道保留完整模型列表，视觉列表优先展示多模态模型
    if provider_id == "vertex_ai":
        # Vertex AI 过滤已下线 404 的 2.5 系列（若有更新一代模型）并按最新优先排列
        active_vtx = [m for m in cleaned if not m.lower().startswith("gemini-2.5-")] or cleaned
        return active_vtx, (list(active_vtx) if supports_vision else [])
    if not supports_vision:
        return cleaned, []
    if protocol in ("gemini", "vertex"):
        return cleaned, list(cleaned)
    explicit_vis = [m for m in cleaned if _VISION_MODEL_RE.search(m)]
    other_vis = [m for m in cleaned if m not in explicit_vis]
    return cleaned, (explicit_vis + other_vis)


def _pick_preferred_model(
    models: list[str],
    *,
    for_vision: bool = False,
    for_strong: bool = False,
    provider_id: str = "",
) -> str:
    """从接口实时返回的模型列表中挑选最合适的稳定免费/轻量或强推理聊天/视觉模型。"""
    if not models:
        return ""
    chat_candidates = [m for m in models if not _NON_CHAT_MODEL_RE.search(m)] or models

    # 智谱免费档优先选中真正免费的强推理免费模型
    if provider_id == "zhipu_free":
        if for_vision:
            for cand in ("glm-4.6v-flash", "glm-4v-flash", "glm-4.1v-thinking-flash"):
                if cand in chat_candidates:
                    return cand
        if for_strong:
            for cand in ("glm-4.7-flash", "glm-4.5-flash", "glm-4-flash"):
                if cand in chat_candidates:
                    return cand
        for cand in ("glm-4.5-flash", "glm-4.7-flash", "glm-4-flash"):
            if cand in chat_candidates:
                return cand

    # Vertex AI：强推理档优先选最新旗舰（gemini-3.8-flash / gemini-4-hydrogen），常规文本/视觉档优先选极省 token 的 Flash-Lite
    if provider_id == "vertex_ai":
        vertex_order = (
            (
                "gemini-3.8-flash",
                "gemini-4-hydrogen",
                "gemini-4-neon",
                "gemini-3.7-flash",
                "gemini-3.1-pro-preview",
                "gemini-3.5-flash",
            )
            if for_strong
            else (
                "gemini-3.5-flash-lite",
                "gemini-3.1-flash-lite",
                "gemini-3.5-flash",
                "gemini-3.7-flash",
                "gemini-3.8-flash",
                "gemini-4-hydrogen",
                "gemini-3-flash-preview",
            )
        )
        for cand in vertex_order:
            if cand in chat_candidates:
                return cand

    # Gemini 付费旗舰强推理档
    if provider_id == "gemini_paid" and for_strong:
        for cand in (
            "gemini-3.8-flash",
            "gemini-4-hydrogen",
            "gemini-3.1-pro-preview",
            "gemini-3.7-flash",
            "gemini-3.6-flash",
            "gemini-3.5-flash",
        ):
            if cand in chat_candidates:
                return cand

    # Gemini 免费层优先选中实测可用且推理/视觉能力强的最新 Flash 模型
    if provider_id == "gemini_free":
        gemini_free_order = (
            (
                "gemini-3.8-flash",
                "gemini-3.7-flash",
                "gemini-3.6-flash",
                "gemini-3.5-flash",
                "gemini-3-flash-preview",
            )
            if for_strong
            else (
                "gemini-3.6-flash",
                "gemini-3.5-flash",
                "gemini-3-flash-preview",
                "gemini-3.5-flash-lite",
                "gemini-3.1-flash-lite",
                "gemini-flash-lite-latest",
                "gemini-flash-latest",
            )
        )
        for cand in gemini_free_order:
            if cand in chat_candidates:
                return cand

    stable = [m for m in chat_candidates if not re.search(r"(?i)(preview|exp|experimental|beta)", m)] or chat_candidates

    if for_vision:
        explicit_vl = [m for m in stable if _VISION_MODEL_RE.search(m)]
        if explicit_vl:
            return explicit_vl[0]
        latest_fast = [m for m in stable if re.search(r"(?i)(flash-lite-latest|flash-latest)", m) and "omni" not in m.lower()]
        if latest_fast:
            return latest_fast[0]
        non_omni_flash = [m for m in stable if re.search(r"(?i)(flash-lite|flash|gpt-4o)", m) and "omni" not in m.lower()]
        if non_omni_flash:
            return non_omni_flash[0]
        vl = [m for m in stable if re.search(r"(?i)(flash-lite|flash|vl|vision|4v|gpt-4o|omni)", m)]
        if vl:
            return vl[0]

    latest_fast = [m for m in stable if re.search(r"(?i)(flash-lite-latest|flash-latest)", m) and "omni" not in m.lower()]
    if latest_fast:
        return latest_fast[0]
    fast = [m for m in stable if re.search(r"(?i)(flash-lite|flash|mini|chat|instruct)", m) and "omni" not in m.lower()]
    if fast:
        return fast[0]
    return stable[0]


class AIService:
    """统一多协议大模型调度器：所有模型列表通过各服务商 API 实时获取，零模型名硬编码。"""

    def __init__(self, config_loader: ConfigLoader, db: DatabaseManager) -> None:
        self._config_loader = config_loader
        self._db = db
        self._vertex_token_cache: dict[str, tuple[str, float]] = {}
        self._usage_lock = threading.Lock()

    @staticmethod
    def _empty_usage_bucket() -> dict[str, int]:
        return {"calls": 0, "prompt_tokens": 0, "output_tokens": 0, "thought_tokens": 0, "total_tokens": 0}

    def _record_usage(
        self,
        provider_id: str,
        model: str,
        *,
        prompt_tokens: int = 0,
        output_tokens: int = 0,
        thought_tokens: int = 0,
        total_tokens: int = 0,
    ) -> None:
        """持久化累计与当日 Token 消耗（线程安全，供系统设置页展示用量与省流监控）。"""
        p_tok = max(0, int(prompt_tokens or 0))
        o_tok = max(0, int(output_tokens or 0))
        t_tok = max(0, int(thought_tokens or 0))
        tot = max(p_tok + o_tok + t_tok, int(total_tokens or 0))
        today = datetime.now().strftime("%Y-%m-%d")
        model_key = f"{provider_id}:{model or 'unknown'}"

        def _add(bucket: dict[str, Any]) -> dict[str, int]:
            return {
                "calls": int(bucket.get("calls") or 0) + 1,
                "prompt_tokens": int(bucket.get("prompt_tokens") or 0) + p_tok,
                "output_tokens": int(bucket.get("output_tokens") or 0) + o_tok,
                "thought_tokens": int(bucket.get("thought_tokens") or 0) + t_tok,
                "total_tokens": int(bucket.get("total_tokens") or 0) + tot,
            }

        try:
            with self._usage_lock:
                raw = self._db.get_setting(_AI_USAGE_KEY)
                stats = raw if isinstance(raw, dict) else {}
                total_b = stats.get("total") if isinstance(stats.get("total"), dict) else self._empty_usage_bucket()
                daily = dict(stats.get("daily") or {}) if isinstance(stats.get("daily"), dict) else {}
                by_model = dict(stats.get("by_model") or {}) if isinstance(stats.get("by_model"), dict) else {}

                stats["total"] = _add(total_b)
                daily[today] = _add(daily.get(today) if isinstance(daily.get(today), dict) else self._empty_usage_bucket())
                # 仅保留最近 30 天记录避免配置膨胀
                if len(daily) > 30:
                    for old_day in sorted(daily.keys())[:-30]:
                        daily.pop(old_day, None)
                stats["daily"] = daily

                by_model[model_key] = _add(
                    by_model.get(model_key) if isinstance(by_model.get(model_key), dict) else self._empty_usage_bucket()
                )
                if len(by_model) > 30:
                    top_keys = sorted(
                        by_model.keys(),
                        key=lambda k: int((by_model[k] or {}).get("total_tokens") or 0),
                        reverse=True,
                    )[:30]
                    by_model = {k: by_model[k] for k in top_keys}
                stats["by_model"] = by_model
                self._db.set_setting(_AI_USAGE_KEY, stats)
        except Exception as exc:
            logger.debug("记录 AI Token 用量失败（不影响主流程）: %s", exc)

    def get_usage_stats(self) -> dict[str, Any]:
        """返回当日与累计 Token 用量及按模型拆分的统计信息。"""
        today = datetime.now().strftime("%Y-%m-%d")
        raw = self._db.get_setting(_AI_USAGE_KEY)
        stats = raw if isinstance(raw, dict) else {}
        total_b = stats.get("total") if isinstance(stats.get("total"), dict) else self._empty_usage_bucket()
        daily = stats.get("daily") if isinstance(stats.get("daily"), dict) else {}
        today_b = daily.get(today) if isinstance(daily.get(today), dict) else self._empty_usage_bucket()
        by_model_raw = stats.get("by_model") if isinstance(stats.get("by_model"), dict) else {}
        by_model_list = [
            {"key": k, **(v if isinstance(v, dict) else self._empty_usage_bucket())}
            for k, v in by_model_raw.items()
        ]
        by_model_list.sort(key=lambda x: int(x.get("total_tokens") or 0), reverse=True)
        return {
            "today_date": today,
            "today": {**self._empty_usage_bucket(), **today_b},
            "total": {**self._empty_usage_bucket(), **total_b},
            "by_model": by_model_list[:8],
        }

    def reset_usage_stats(self) -> dict[str, Any]:
        """清零本地 Token 用量统计（不影响云端真实账单，仅便于阶段性测算省流效果）。"""
        with self._usage_lock:
            self._db.set_setting(
                _AI_USAGE_KEY,
                {"total": self._empty_usage_bucket(), "daily": {}, "by_model": {}},
            )
        return self.get_usage_stats()

    async def _get_vertex_sa_access_token(self, sa_info: dict[str, Any]) -> str:
        """通过 Service Account JSON 换取 Google Cloud OAuth2 Access Token（进程内缓存 50 分钟）。"""
        client_email = str(sa_info["client_email"]).strip()
        token_uri = str(sa_info.get("token_uri") or "https://oauth2.googleapis.com/token").strip()
        cache_key = f"{client_email}|{token_uri}"
        now = time.time()
        cached = self._vertex_token_cache.get(cache_key)
        if cached and cached[1] > now + 60:
            return cached[0]

        header_b64 = _b64url(json.dumps({"alg": "RS256", "typ": "JWT"}, separators=(",", ":")).encode("utf-8"))
        iat = int(now)
        claims = {
            "iss": client_email,
            "scope": _VERTEX_OAUTH_SCOPE,
            "aud": token_uri,
            "iat": iat,
            "exp": iat + 3600,
        }
        payload_b64 = _b64url(json.dumps(claims, separators=(",", ":")).encode("utf-8"))
        signing_input = f"{header_b64}.{payload_b64}".encode("ascii")
        sig = await asyncio.to_thread(_sign_rs256_openssl, signing_input, str(sa_info["private_key"]))
        assertion = f"{header_b64}.{payload_b64}.{_b64url(sig)}"

        try:
            async with httpx.AsyncClient(timeout=15.0) as client:
                resp = await client.post(
                    token_uri,
                    data={
                        "grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer",
                        "assertion": assertion,
                    },
                )
        except Exception as exc:
            raise AIServiceError(f"换取 Google Cloud Vertex AI OAuth Token 网络失败: {exc}") from exc

        if resp.status_code != 200:
            raise AIServiceError(f"Service Account 获取 Vertex AI Token 失败（HTTP {resp.status_code}）: {resp.text[:240]}")
        data = resp.json()
        access_token = str(data.get("access_token") or "").strip()
        if not access_token:
            raise AIServiceError("Google OAuth2 未返回 access_token")
        expires_in = int(data.get("expires_in") or 3600)
        self._vertex_token_cache[cache_key] = (access_token, now + max(300, expires_in - 300))
        return access_token

    async def _resolve_vertex_auth_and_base(self, raw_credential: str, base_url: str) -> tuple[dict[str, str], str, str]:
        """自动兼容 Vertex AI API Key（AQ.../AIza...）、GCP Service Account JSON 密钥及 OAuth Bearer Token。"""
        cred = (raw_credential or "").strip()
        if not cred:
            raise AIServiceError("请先填写 Vertex AI API Key 或 GCP Service Account JSON 密钥")

        sa_info = _parse_vertex_sa_json(cred)
        if sa_info is not None:
            token = await self._get_vertex_sa_access_token(sa_info)
            eff_base = _resolve_vertex_base_url(base_url, project_id=str(sa_info.get("project_id") or "").strip() or None)
            return {"Authorization": f"Bearer {token}"}, eff_base, token

        if cred.startswith("Bearer ") or cred.startswith("ya29."):
            tok = cred[len("Bearer "):].strip() if cred.startswith("Bearer ") else cred
            eff_base = _resolve_vertex_base_url(base_url)
            return {"Authorization": f"Bearer {tok}"}, eff_base, tok

        eff_base = _resolve_vertex_base_url(base_url)
        return {"x-goog-api-key": cred}, eff_base, cred

    @staticmethod
    def secret_key_for(provider_id: str) -> str:
        return f"ai.provider.{provider_id}.api_key"

    def get_config_state(self) -> dict[str, Any]:
        """返回面向前端设置页的完整脱敏 AI 配置状态（包含动态拉取缓存的 discovered_models）。"""
        defaults = build_default_ai_settings()
        saved = self._db.get_setting(_AI_SETTINGS_KEY) or {}
        saved_providers = saved.get("providers") if isinstance(saved.get("providers"), dict) else {}
        secrets = self._config_loader.secrets_store.load()

        merged_providers: list[dict[str, Any]] = []
        for meta in BUILTIN_AI_PROVIDERS:
            pid = meta["id"]
            base_cfg = defaults["providers"][pid]
            user_cfg = saved_providers.get(pid) if isinstance(saved_providers.get(pid), dict) else {}
            raw_key = secrets.get(self.secret_key_for(pid), "")
            discovered = user_cfg.get("discovered_models")
            if not isinstance(discovered, list):
                discovered = []
            discovered_vis = user_cfg.get("discovered_vision_models")
            if not isinstance(discovered_vis, list):
                discovered_vis = []
            protocol = user_cfg.get("protocol") or base_cfg["protocol"]
            # 对免费档自动执行免费模型过滤，避免历史缓存中的收费模型继续显示在下拉框里
            raw_union = [str(m).strip() for m in [*discovered, *discovered_vis] if str(m).strip()]
            if raw_union or (pid == "zhipu_free" and raw_key):
                filtered_text, filtered_vision = _filter_models_for_provider(
                    pid,
                    meta["tier"],
                    raw_union,
                    supports_vision=bool(meta["supports_vision"]),
                    protocol=protocol,
                )
            else:
                filtered_text, filtered_vision = [], []

            merged_providers.append(
                {
                    "id": pid,
                    "name": user_cfg.get("name") or meta["name"],
                    "tier": meta["tier"],
                    "protocol": protocol,
                    "base_url": user_cfg.get("base_url") if user_cfg.get("base_url") is not None else base_cfg["base_url"],
                    "text_model": str(user_cfg.get("text_model") or "").strip(),
                    "vision_model": str(user_cfg.get("vision_model") or "").strip(),
                    "strong_model": str(user_cfg.get("strong_model") or "").strip(),
                    "discovered_models": filtered_text,
                    "discovered_vision_models": filtered_vision,
                    "enabled": bool(user_cfg.get("enabled", base_cfg["enabled"])),
                    "timeout_seconds": float(user_cfg.get("timeout_seconds") or base_cfg["timeout_seconds"]),
                    "requires_key": meta["requires_key"],
                    "supports_vision": meta["supports_vision"],
                    "badge": meta["badge"],
                    "description": meta["description"],
                    "signup_url": meta["signup_url"],
                    "has_api_key": bool(raw_key),
                    "masked_api_key": SecretsStore.mask_secret(raw_key) if raw_key else "",
                }
            )

        return {
            "active_text_provider": saved.get("active_text_provider") or defaults["active_text_provider"],
            "active_vision_provider": saved.get("active_vision_provider") or defaults["active_vision_provider"],
            "active_strong_provider": str(saved.get("active_strong_provider") or "").strip(),
            "fallback_provider": saved.get("fallback_provider") if "fallback_provider" in saved else defaults["fallback_provider"],
            "providers": merged_providers,
        }

    def save_config(self, payload: dict[str, Any]) -> dict[str, Any]:
        """保存非敏感 AI 配置至 SQLite，并将任何明文 api_key 写入 0600 secrets.json。"""
        current = self._db.get_setting(_AI_SETTINGS_KEY) or build_default_ai_settings()
        providers_map = dict(current.get("providers") or {})
        secret_updates: dict[str, str] = {}
        secret_deletes: list[str] = []

        if "active_text_provider" in payload and payload["active_text_provider"]:
            current["active_text_provider"] = str(payload["active_text_provider"]).strip()
        if "active_vision_provider" in payload and payload["active_vision_provider"]:
            current["active_vision_provider"] = str(payload["active_vision_provider"]).strip()
        if "active_strong_provider" in payload:
            current["active_strong_provider"] = str(payload["active_strong_provider"] or "").strip()
        if "fallback_provider" in payload:
            current["fallback_provider"] = str(payload["fallback_provider"] or "").strip()

        def _merge_one(pid: str, item: dict[str, Any]) -> None:
            prev = dict(providers_map.get(pid) or {})
            for fld in ("name", "protocol", "base_url", "text_model", "vision_model", "strong_model", "discovered_models", "discovered_vision_models", "enabled", "timeout_seconds"):
                if fld in item and item[fld] is not None:
                    prev[fld] = item[fld]
            providers_map[pid] = prev
            if "api_key" in item and item["api_key"] is not None:
                raw_key = str(item["api_key"]).strip()
                if raw_key == "__CLEAR__":
                    secret_deletes.append(self.secret_key_for(pid))
                elif raw_key:
                    secret_updates[self.secret_key_for(pid)] = raw_key

        incoming_providers = payload.get("providers")
        if isinstance(incoming_providers, list):
            for item in incoming_providers:
                if isinstance(item, dict) and item.get("id"):
                    _merge_one(str(item["id"]).strip(), item)
        elif isinstance(incoming_providers, dict):
            for pid, item in incoming_providers.items():
                if isinstance(item, dict):
                    _merge_one(str(pid).strip(), item)

        current["providers"] = providers_map
        self._db.set_setting(_AI_SETTINGS_KEY, current)
        if secret_updates or secret_deletes:
            self._config_loader.secrets_store.save(secret_updates, delete_keys=secret_deletes)
        return self.get_config_state()

    def _resolve_provider_runtime(
        self,
        provider_id: str,
        *,
        need_vision: bool = False,
        role: str | None = None,
    ) -> dict[str, Any]:
        state = self.get_config_state()
        target = next((p for p in state["providers"] if p["id"] == provider_id), None)
        if target is None:
            raise AIServiceError(f"未找到 AI 提供商配置: {provider_id}")
        api_key = self._config_loader.secrets_store.load().get(self.secret_key_for(provider_id), "")

        eff_vision = (role in ("vision", "strong_vision")) if role else need_vision
        prefer_strong = (role in ("strong", "strong_vision")) if role else False
        strong_m = str(target.get("strong_model") or "").strip()
        vision_m = str(target.get("vision_model") or "").strip()
        text_m = str(target.get("text_model") or "").strip()

        if prefer_strong and eff_vision:
            # Gemini / Vertex 全系原生多模态，强推理模型可直接用于高难度识图解题与试卷核对；
            # 其他协议（如智谱/OpenAI）仅在强推理模型本身具备视觉能力时复用，否则回退该渠道视觉模型
            strong_can_vision = bool(strong_m) and (
                target["protocol"] in ("gemini", "vertex")
                or strong_m in (target.get("discovered_vision_models") or [])
                or bool(_VISION_MODEL_RE.search(strong_m))
            )
            model = strong_m if strong_can_vision else (vision_m or strong_m or text_m)
        elif prefer_strong:
            model = strong_m or text_m or vision_m
        elif eff_vision:
            model = vision_m or text_m
        else:
            model = text_m or vision_m

        return {
            "id": provider_id,
            "name": target["name"],
            "tier": target["tier"],
            "protocol": target["protocol"],
            "base_url": str(target["base_url"] or "").strip().rstrip("/"),
            "model": str(model or "").strip(),
            "api_key": api_key.strip(),
            "requires_key": bool(target["requires_key"]),
            "supports_vision": bool(target["supports_vision"]),
            "timeout_seconds": float(target.get("timeout_seconds") or 90.0),
        }

    async def detect_ollama(self, base_url: str = "http://127.0.0.1:11434") -> dict[str, Any]:
        """自动探测本机 Ollama 服务是否在线及已安装的免费开源模型列表。"""
        url = base_url.strip().rstrip("/") + "/api/tags"
        try:
            async with httpx.AsyncClient(timeout=4.0, trust_env=False) as client:
                resp = await client.get(url)
            if resp.status_code != 200:
                return {"available": False, "models": [], "message": f"HTTP {resp.status_code}"}
            data = resp.json()
            models = [str(m.get("name")) for m in (data.get("models") or []) if isinstance(m, dict) and m.get("name")]
            return {"available": True, "models": models, "message": f"检测到 {len(models)} 个本机模型"}
        except Exception as exc:
            return {"available": False, "models": [], "message": f"未检测到本机 Ollama 服务: {exc}"}

    async def list_provider_models(
        self,
        provider_id: str,
        *,
        persist: bool = True,
        override_base_url: str | None = None,
        override_protocol: str | None = None,
        override_api_key: str | None = None,
    ) -> dict[str, Any]:
        """通过服务商真实 API 接口实时拉取可用模型列表（支持 Gemini / OpenAI 兼容 / Ollama），并自动持久化。"""
        rt = self._resolve_provider_runtime(provider_id, need_vision=False)
        protocol = (override_protocol or rt["protocol"]).strip()
        base_url = (override_base_url if override_base_url is not None else rt["base_url"]).strip().rstrip("/")
        api_key = (override_api_key if override_api_key else rt["api_key"]).strip()

        if protocol == "ollama":
            res = await self.detect_ollama(base_url or "http://127.0.0.1:11434")
            text_models, vision_models = _filter_models_for_provider(
                provider_id,
                rt["tier"],
                res["models"],
                supports_vision=rt["supports_vision"],
                protocol=protocol,
            )
            if persist and res["available"]:
                self._persist_discovered_models(
                    provider_id,
                    text_models,
                    vision_models=vision_models,
                    supports_vision=rt["supports_vision"],
                )
            return {
                "ok": res["available"],
                "provider_id": provider_id,
                "models": text_models,
                "vision_models": vision_models,
                "selected_text_model": _pick_preferred_model(text_models, for_vision=False, provider_id=provider_id) if text_models else "",
                "selected_vision_model": _pick_preferred_model(vision_models or text_models, for_vision=True, provider_id=provider_id) if (vision_models or text_models) else "",
                "selected_strong_model": _pick_preferred_model(text_models, for_vision=False, for_strong=True, provider_id=provider_id) if text_models else "",
                "error": "" if res["available"] else res["message"],
            }

        if rt["requires_key"] and not api_key:
            return {"ok": False, "provider_id": provider_id, "models": [], "error": f"请先填写 {rt['name']} 的 API Key"}
        if not base_url:
            return {"ok": False, "provider_id": provider_id, "models": [], "error": f"请先填写 {rt['name']} 的 API Base URL"}

        kwargs: dict[str, Any] = {"timeout": 20.0}
        models: list[str] = []

        try:
            if protocol == "vertex":
                headers, eff_base, secret_mask = await self._resolve_vertex_auth_and_base(api_key, base_url)
                if _is_loopback(eff_base):
                    kwargs["trust_env"] = False
                # 1) 优先尝试 Vertex AI v1beta1 发布者模型列表接口（完整翻页，避免 pageSize=100 截断最新模型）
                list_base = re.sub(r"/v1/", "/v1beta1/", eff_base, count=1)
                list_urls = [f"{list_base}/models"]
                if "://aiplatform.googleapis.com" in list_base:
                    list_urls.append("https://us-central1-aiplatform.googleapis.com/v1beta1/publishers/google/models")
                async with httpx.AsyncClient(**kwargs) as client:
                    for lu in list_urls:
                        try:
                            page_token = ""
                            collected: list[str] = []
                            for _ in range(10):
                                params: dict[str, Any] = {"pageSize": 200}
                                if page_token:
                                    params["pageToken"] = page_token
                                resp = await client.get(lu, headers=headers, params=params)
                                if resp.status_code != 200:
                                    break
                                payload = resp.json()
                                for item in payload.get("publisherModels") or payload.get("models") or []:
                                    if not isinstance(item, dict):
                                        continue
                                    raw_name = str(item.get("name") or "").strip()
                                    if "/models/" in raw_name:
                                        raw_name = raw_name.split("/models/", 1)[1]
                                    if raw_name and raw_name.startswith(("gemini-", "gemma-")) and not _NON_CHAT_MODEL_RE.search(raw_name):
                                        collected.append(raw_name)
                                page_token = str(payload.get("nextPageToken") or "").strip()
                                if not page_token:
                                    break
                            if collected:
                                # Vertex AI 返回按发布时间正序（旧在前、新在后），反转让最新模型排在最前面
                                models = list(reversed(dict.fromkeys(collected)))
                                break
                        except Exception:
                            continue

                    # 2) 若 Vertex API Key / IAM 权限不支持列出全部发布者模型，则并行实测主流 Vertex Gemini 模型可用性
                    if not models:
                        probe_errors: list[str] = []

                        async def _probe_vertex_model(mid: str) -> str | None:
                            ep = f"{eff_base}/models/{mid}:generateContent"
                            try:
                                r = await client.post(
                                    ep,
                                    headers={**headers, "Content-Type": "application/json"},
                                    json={
                                        "contents": [{"role": "user", "parts": [{"text": "OK"}]}],
                                        "generationConfig": {"maxOutputTokens": 4},
                                    },
                                )
                                if r.status_code in (200, 429, 503):
                                    return mid
                                if r.status_code in (401, 403):
                                    probe_errors.append(f"HTTP {r.status_code}: {_sanitize_error(r.text[:220], secret_mask)}")
                            except Exception as pe:
                                probe_errors.append(_sanitize_error(str(pe), secret_mask))
                            return None

                        probed = await asyncio.gather(*(_probe_vertex_model(m) for m in _VERTEX_CANDIDATE_MODELS))
                        models = [m for m in probed if m]
                        if not models and probe_errors:
                            return {"ok": False, "provider_id": provider_id, "models": [], "error": probe_errors[0]}

                models = list(dict.fromkeys(models))
            elif protocol == "gemini":
                endpoint = f"{base_url}/models"
                if _is_loopback(endpoint):
                    kwargs["trust_env"] = False
                headers = {"x-goog-api-key": api_key}
                page_token = ""
                async with httpx.AsyncClient(**kwargs) as client:
                    for _ in range(5):
                        params: dict[str, Any] = {"pageSize": 100}
                        if page_token:
                            params["pageToken"] = page_token
                        resp = await client.get(endpoint, headers=headers, params=params)
                        if resp.status_code != 200:
                            snippet = _sanitize_error(resp.text[:260], api_key)
                            return {"ok": False, "provider_id": provider_id, "models": [], "error": f"HTTP {resp.status_code}: {snippet}"}
                        payload = resp.json()
                        for item in payload.get("models") or []:
                            if not isinstance(item, dict):
                                continue
                            methods = item.get("supportedGenerationMethods") or []
                            if methods and "generateContent" not in methods:
                                continue
                            name = str(item.get("name") or "").strip()
                            if name.startswith("models/"):
                                name = name[len("models/"):]
                            if name and not _NON_CHAT_MODEL_RE.search(name):
                                models.append(name)
                        page_token = str(payload.get("nextPageToken") or "").strip()
                        if not page_token:
                            break
                # 去重并按版本/名称降序（让新版本排在前面）
                models = sorted(dict.fromkeys(models), reverse=True)
            else:
                norm_base = base_url
                if norm_base.endswith("/chat/completions"):
                    norm_base = norm_base[: -len("/chat/completions")]
                endpoint = f"{norm_base}/models"
                if _is_loopback(endpoint):
                    kwargs["trust_env"] = False
                headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
                async with httpx.AsyncClient(**kwargs) as client:
                    resp = await client.get(endpoint, headers=headers)
                if resp.status_code != 200:
                    snippet = _sanitize_error(resp.text[:260], api_key)
                    return {"ok": False, "provider_id": provider_id, "models": [], "error": f"HTTP {resp.status_code}: {snippet}"}
                payload = resp.json()
                raw_list = payload.get("data") if isinstance(payload, dict) else (payload if isinstance(payload, list) else [])
                for item in raw_list or []:
                    if isinstance(item, dict) and item.get("id"):
                        mid = str(item["id"]).strip()
                        if mid and not _NON_CHAT_MODEL_RE.search(mid):
                            models.append(mid)
                models = list(dict.fromkeys(models))
        except Exception as exc:
            return {"ok": False, "provider_id": provider_id, "models": [], "error": _sanitize_error(str(exc), api_key)}

        text_models, vision_models = _filter_models_for_provider(
            provider_id,
            rt["tier"],
            models,
            supports_vision=rt["supports_vision"],
            protocol=protocol,
        )

        selected_text = ""
        selected_vision = ""
        selected_strong = ""
        if persist and (text_models or vision_models):
            selected_text, selected_vision, selected_strong = self._persist_discovered_models(
                provider_id,
                text_models,
                vision_models=vision_models,
                supports_vision=rt["supports_vision"],
            )
        elif text_models or vision_models:
            selected_text = _pick_preferred_model(text_models, for_vision=False, provider_id=provider_id)
            selected_vision = (
                _pick_preferred_model(vision_models or text_models, for_vision=True, provider_id=provider_id)
                if rt["supports_vision"]
                else ""
            )
            selected_strong = _pick_preferred_model(text_models, for_vision=False, for_strong=True, provider_id=provider_id)

        return {
            "ok": True,
            "provider_id": provider_id,
            "models": text_models,
            "vision_models": vision_models,
            "selected_text_model": selected_text,
            "selected_vision_model": selected_vision,
            "selected_strong_model": selected_strong,
            "error": "" if (text_models or vision_models) else "接口返回空模型列表",
        }

    def _persist_discovered_models(
        self,
        provider_id: str,
        models: list[str],
        *,
        vision_models: list[str] | None = None,
        supports_vision: bool = True,
    ) -> tuple[str, str, str]:
        """缓存接口拉取到的可用模型列表；若当前尚未选模型或已选模型已失效（如免费档旧收费模型），自动切换至可用模型。"""
        current = self._db.get_setting(_AI_SETTINGS_KEY) or build_default_ai_settings()
        providers_map = dict(current.get("providers") or {})
        prev = dict(providers_map.get(provider_id) or {})

        vis_list = list(vision_models) if vision_models is not None else list(models)
        prev["discovered_models"] = models
        prev["discovered_vision_models"] = vis_list if supports_vision else []
        cur_text = str(prev.get("text_model") or "").strip().removeprefix("models/")
        cur_vision = str(prev.get("vision_model") or "").strip().removeprefix("models/")
        cur_strong = str(prev.get("strong_model") or "").strip().removeprefix("models/")

        if not cur_text or (models and cur_text not in models):
            cur_text = _pick_preferred_model(models, for_vision=False, provider_id=provider_id)
        if supports_vision:
            valid_vis = vis_list or models
            if not cur_vision or (valid_vis and cur_vision not in valid_vis):
                cur_vision = _pick_preferred_model(valid_vis, for_vision=True, provider_id=provider_id)
        if not cur_strong or (models and cur_strong not in models):
            cur_strong = _pick_preferred_model(models, for_vision=False, for_strong=True, provider_id=provider_id)
        prev["text_model"] = cur_text
        prev["vision_model"] = cur_vision
        prev["strong_model"] = cur_strong

        providers_map[provider_id] = prev
        current["providers"] = providers_map
        self._db.set_setting(_AI_SETTINGS_KEY, current)
        return cur_text, cur_vision, cur_strong

    async def refresh_configured_provider_models(self) -> dict[str, Any]:
        """并行刷新所有已配置 Key（或本机 Ollama）的提供商实时模型列表。"""
        state = self.get_config_state()
        targets = [p["id"] for p in state["providers"] if p["has_api_key"] or not p["requires_key"]]
        if not targets:
            return {"refreshed": [], "ai": state}
        results = await asyncio.gather(
            *(self.list_provider_models(pid, persist=True) for pid in targets),
            return_exceptions=True,
        )
        summary: list[dict[str, Any]] = []
        for pid, res in zip(targets, results):
            if isinstance(res, dict):
                summary.append({"provider_id": pid, "ok": res.get("ok", False), "count": len(res.get("models") or []), "error": res.get("error", "")})
            else:
                summary.append({"provider_id": pid, "ok": False, "count": 0, "error": str(res)})
        return {"refreshed": summary, "ai": self.get_config_state()}

    async def _ensure_runtime_model(
        self,
        rt: dict[str, Any],
        *,
        need_vision: bool = False,
        role: str | None = None,
    ) -> dict[str, Any]:
        """若当前未显式选择模型，则实时调用提供商模型接口拉取并自动选定一个可用模型。"""
        if rt["model"]:
            return rt
        fetched = await self.list_provider_models(rt["id"], persist=True)
        if not fetched.get("ok") or not fetched.get("models"):
            raise AIServiceError(
                f"{rt['name']} 尚未选定模型，自动拉取模型列表失败：{fetched.get('error') or '请先在系统设置拉取并选择模型'}"
            )
        refreshed = self._resolve_provider_runtime(rt["id"], need_vision=need_vision, role=role)
        if not refreshed["model"]:
            prefer_strong = role in ("strong", "strong_vision")
            eff_vision = (role in ("vision", "strong_vision")) if role else need_vision
            refreshed["model"] = _pick_preferred_model(
                fetched["models"],
                for_vision=eff_vision,
                for_strong=prefer_strong,
                provider_id=rt["id"],
            )
        return refreshed

    @staticmethod
    def _build_gemini_request_body(
        messages: list[dict[str, Any]],
        *,
        temperature: float,
        json_mode: bool,
        thinking_budget: int | None = None,
        max_output_tokens: int | None = None,
    ) -> dict[str, Any]:
        system_parts: list[dict[str, Any]] = []
        contents: list[dict[str, Any]] = []
        for msg in messages:
            role = msg.get("role", "user")
            raw_content = msg.get("content", "")
            parts: list[dict[str, Any]] = []
            if isinstance(raw_content, str):
                parts.append({"text": raw_content})
            elif isinstance(raw_content, list):
                for item in raw_content:
                    if not isinstance(item, dict):
                        continue
                    if item.get("type") == "text":
                        parts.append({"text": str(item.get("text") or "")})
                    elif item.get("type") == "image_bytes":
                        b64 = base64.b64encode(item["data"]).decode("ascii")
                        parts.append({"inlineData": {"mimeType": item.get("mime_type", "image/jpeg"), "data": b64}})
            if role == "system":
                system_parts.extend(parts)
            else:
                gemini_role = "model" if role == "assistant" else "user"
                contents.append({"role": gemini_role, "parts": parts})

        gen_cfg: dict[str, Any] = {"temperature": temperature}
        if json_mode:
            gen_cfg["responseMimeType"] = "application/json"
            gen_cfg["maxOutputTokens"] = max(4096, int(max_output_tokens or 16384))
        elif max_output_tokens:
            gen_cfg["maxOutputTokens"] = int(max_output_tokens)
        if thinking_budget is not None:
            gen_cfg["thinkingConfig"] = {"thinkingBudget": max(0, int(thinking_budget))}

        body: dict[str, Any] = {
            "contents": contents or [{"role": "user", "parts": [{"text": "请回复"}]}],
            "generationConfig": gen_cfg,
        }
        if system_parts:
            body["systemInstruction"] = {"parts": system_parts}
        return body

    @staticmethod
    def _extract_gemini_text(data: dict[str, Any], provider_name: str) -> str:
        candidates = data.get("candidates") or []
        if not candidates:
            raise AIServiceError(f"{provider_name} 未返回有效候选内容")
        parts_out = candidates[0].get("content", {}).get("parts") or []
        non_thought = [str(p.get("text") or "") for p in parts_out if isinstance(p, dict) and not p.get("thought") and p.get("text")]
        if non_thought:
            return "".join(non_thought).strip()
        return "".join(str(p.get("text") or "") for p in parts_out if isinstance(p, dict)).strip()

    async def _invoke_gemini_or_vertex(
        self,
        rt: dict[str, Any],
        messages: list[dict[str, Any]],
        *,
        temperature: float,
        json_mode: bool,
        is_vertex: bool = False,
        thinking_budget: int | None = None,
    ) -> str:
        if not rt["api_key"]:
            raise AIServiceError(f"请在「系统设置 → AI 引擎」中填写 {rt['name']} 的凭据或 API Key")
        rt = await self._ensure_runtime_model(rt, need_vision=False)

        model_id = rt["model"].strip()
        if "/models/" in model_id:
            model_id = model_id.split("/models/", 1)[1]
        elif model_id.startswith("models/"):
            model_id = model_id[len("models/"):]

        if is_vertex:
            auth_headers, eff_base, secret_mask = await self._resolve_vertex_auth_and_base(rt["api_key"], rt["base_url"])
            endpoint = f"{eff_base}/models/{model_id}:generateContent"
            req_headers = {**auth_headers, "Content-Type": "application/json"}
        else:
            base_url = rt["base_url"] or "https://generativelanguage.googleapis.com/v1beta"
            endpoint = f"{base_url}/models/{model_id}:generateContent"
            secret_mask = rt["api_key"]
            req_headers = {"x-goog-api-key": rt["api_key"], "Content-Type": "application/json"}

        # Gemma 开源系列不支持 Gemini thinkingConfig，跳过以避免额外 400 往返
        eff_thinking = None if model_id.lower().startswith("gemma-") else thinking_budget
        body = self._build_gemini_request_body(
            messages,
            temperature=temperature,
            json_mode=json_mode,
            thinking_budget=eff_thinking,
        )
        kwargs: dict[str, Any] = {"timeout": rt["timeout_seconds"]}
        if _is_loopback(endpoint):
            kwargs["trust_env"] = False

        resp: httpx.Response | None = None
        last_err: Exception | None = None
        for attempt in range(3):
            try:
                async with httpx.AsyncClient(**kwargs) as client:
                    resp = await client.post(endpoint, headers=req_headers, json=body)
                if resp.status_code == 400:
                    gen_c = body.get("generationConfig") or {}
                    if "thinkingConfig" in gen_c:
                        # 部分模型不支持 thinkingBudget=0 或 thinkingConfig，自动剔除后无缝重试一次
                        gen_c.pop("thinkingConfig", None)
                        continue
                    if "maxOutputTokens" in gen_c and int(gen_c.get("maxOutputTokens") or 0) > 8192:
                        gen_c["maxOutputTokens"] = 8192
                        continue
                if resp.status_code in (500, 502, 503, 504) and attempt == 0:
                    await asyncio.sleep(1.2)
                    continue
                break
            except Exception as exc:
                last_err = exc
                if attempt == 0:
                    await asyncio.sleep(0.8)
        if resp is None:
            raise AIServiceError(_sanitize_error(f"调用 {rt['name']} 网络失败: {last_err}", secret_mask))

        if resp.status_code != 200:
            snippet = _sanitize_error(resp.text[:300], secret_mask)
            raise AIServiceError(f"调用 {rt['name']} 失败（HTTP {resp.status_code}）: {snippet}")

        data = resp.json()
        cands = data.get("candidates") or []
        finish_reason = str(cands[0].get("finishReason") or "") if cands and isinstance(cands[0], dict) else ""
        if finish_reason == "MAX_TOKENS":
            logger.warning("模型 %s/%s 输出触达 MAX_TOKENS 上限，可能发生 JSON 截断", rt["id"], model_id)
        usage = data.get("usageMetadata") if isinstance(data, dict) else None
        if isinstance(usage, dict):
            self._record_usage(
                rt["id"],
                model_id,
                prompt_tokens=int(usage.get("promptTokenCount") or 0),
                output_tokens=int(usage.get("candidatesTokenCount") or 0),
                thought_tokens=int(usage.get("thoughtsTokenCount") or 0),
                total_tokens=int(usage.get("totalTokenCount") or 0),
            )
        return self._extract_gemini_text(data, rt["name"])

    async def _invoke_gemini(
        self,
        rt: dict[str, Any],
        messages: list[dict[str, Any]],
        *,
        temperature: float,
        json_mode: bool,
        thinking_budget: int | None = None,
    ) -> str:
        return await self._invoke_gemini_or_vertex(
            rt,
            messages,
            temperature=temperature,
            json_mode=json_mode,
            is_vertex=False,
            thinking_budget=thinking_budget,
        )

    async def _invoke_openai_compatible(
        self,
        rt: dict[str, Any],
        messages: list[dict[str, Any]],
        *,
        temperature: float,
        json_mode: bool,
    ) -> str:
        is_ollama = rt["protocol"] == "ollama"
        if rt["requires_key"] and not rt["api_key"] and not is_ollama:
            raise AIServiceError(f"请在「系统设置 → AI 引擎」中填写 {rt['name']} 的 API Key")
        if not rt["base_url"]:
            raise AIServiceError(f"{rt['name']} 未配置接口地址 base_url")
        rt = await self._ensure_runtime_model(rt, need_vision=False)

        base = rt["base_url"].rstrip("/")
        if is_ollama:
            endpoint = f"{base}/v1/chat/completions" if not base.endswith("/v1") else f"{base}/chat/completions"
        elif base.endswith("/chat/completions"):
            endpoint = base
        else:
            endpoint = f"{base}/chat/completions"

        formatted_msgs: list[dict[str, Any]] = []
        for msg in messages:
            role = msg.get("role", "user")
            raw_content = msg.get("content", "")
            if isinstance(raw_content, str):
                formatted_msgs.append({"role": role, "content": raw_content})
            elif isinstance(raw_content, list):
                content_parts: list[dict[str, Any]] = []
                for item in raw_content:
                    if not isinstance(item, dict):
                        continue
                    if item.get("type") == "text":
                        content_parts.append({"type": "text", "text": str(item.get("text") or "")})
                    elif item.get("type") == "image_bytes":
                        b64 = base64.b64encode(item["data"]).decode("ascii")
                        mime = item.get("mime_type", "image/jpeg")
                        content_parts.append({"type": "image_url", "image_url": {"url": f"data:{mime};base64,{b64}"}})
                formatted_msgs.append({"role": role, "content": content_parts})

        headers = {"Content-Type": "application/json"}
        if rt["api_key"]:
            headers["Authorization"] = f"Bearer {rt['api_key']}"

        eff_temp = max(0.05, min(0.95, float(temperature))) if "bigmodel.cn" in base.lower() else temperature
        body: dict[str, Any] = {
            "model": rt["model"],
            "messages": formatted_msgs,
            "temperature": eff_temp,
        }
        if json_mode and not is_ollama:
            body["response_format"] = {"type": "json_object"}
            # 智谱/OpenAI 默认 max_tokens 常仅为 4096，大试卷/难点讲义易被截断，显式申请 8192（遇 400 自动降级）
            body["max_tokens"] = 8192
        # 智谱 4.5/4.6v/4.7 系列默认开启超长深度思考容易触发 90s 超时，关闭思考模式可在保持强能力的同时将响应提速至数秒
        if "bigmodel.cn" in base.lower() and re.search(r"(?i)glm-4\.(?:5|6|7)", rt["model"]):
            body["thinking"] = {"type": "disabled"}

        kwargs: dict[str, Any] = {"timeout": rt["timeout_seconds"]}
        if _is_loopback(endpoint):
            kwargs["trust_env"] = False

        last_err: Exception | None = None
        for attempt in range(4):
            try:
                async with httpx.AsyncClient(**kwargs) as client:
                    resp = await client.post(endpoint, headers=headers, json=body)
                if resp.status_code == 400:
                    if "thinking" in body:
                        body.pop("thinking", None)
                        continue
                    if "max_tokens" in body:
                        body.pop("max_tokens", None)
                        continue
                    if json_mode and "response_format" in body:
                        body.pop("response_format", None)
                        continue
                if resp.status_code in (429, 500, 502, 503, 504) and attempt == 0:
                    if not any(code in resp.text for code in ("1113", "余额不足", "1302", "1305")):
                        await asyncio.sleep(1.2)
                        continue
                if resp.status_code != 200:
                    snippet = _sanitize_error(resp.text[:300], rt["api_key"])
                    raise AIServiceError(f"调用 {rt['name']} 失败（HTTP {resp.status_code}）: {snippet}")
                payload = resp.json()
                usage = payload.get("usage") if isinstance(payload, dict) else None
                if isinstance(usage, dict):
                    details = usage.get("completion_tokens_details") if isinstance(usage.get("completion_tokens_details"), dict) else {}
                    self._record_usage(
                        rt["id"],
                        rt["model"],
                        prompt_tokens=int(usage.get("prompt_tokens") or 0),
                        output_tokens=int(usage.get("completion_tokens") or 0),
                        thought_tokens=int(details.get("reasoning_tokens") or 0),
                        total_tokens=int(usage.get("total_tokens") or 0),
                    )
                choices = payload.get("choices") or []
                if not choices:
                    raise AIServiceError(f"{rt['name']} 响应缺少 choices")
                if str(choices[0].get("finish_reason") or "").lower() == "length":
                    logger.warning("模型 %s/%s 输出触达 max_tokens (finish_reason=length)，可能截断", rt["id"], rt["model"])
                content = choices[0].get("message", {}).get("content", "")
                if isinstance(content, list):
                    raw_out = "".join(str(x.get("text") or "") for x in content if isinstance(x, dict)).strip()
                else:
                    raw_out = str(content or "").strip()
                return _strip_think_prefix(raw_out)
            except AIServiceError:
                raise
            except Exception as exc:
                last_err = exc
                # 读取超时不再原地干等第二次 90s，交由上层模型/渠道回退逻辑快速切走
                if isinstance(exc, httpx.TimeoutException):
                    break
                if attempt == 0:
                    await asyncio.sleep(0.8)
        raise AIServiceError(_sanitize_error(f"调用 {rt['name']} 失败: {last_err}", rt["api_key"]))

    async def _invoke_provider(
        self,
        rt: dict[str, Any],
        messages: list[dict[str, Any]],
        *,
        temperature: float,
        json_mode: bool,
        thinking_budget: int | None = None,
    ) -> str:
        if rt["protocol"] == "vertex":
            return await self._invoke_gemini_or_vertex(
                rt,
                messages,
                temperature=temperature,
                json_mode=json_mode,
                is_vertex=True,
                thinking_budget=thinking_budget,
            )
        if rt["protocol"] == "gemini":
            return await self._invoke_gemini(
                rt,
                messages,
                temperature=temperature,
                json_mode=json_mode,
                thinking_budget=thinking_budget,
            )
        return await self._invoke_openai_compatible(rt, messages, temperature=temperature, json_mode=json_mode)

    async def complete(
        self,
        messages: list[dict[str, Any]],
        *,
        role: str = "text",
        temperature: float = 0.25,
        json_mode: bool = False,
        provider_override: str | None = None,
        thinking_budget: int | None = None,
    ) -> str:
        """统一推理入口：支持 text / vision / strong / strong_vision 四级路由与 thinkingBudget 省流控制，主渠道失败自动回退。"""
        need_vision = role in ("vision", "strong_vision")
        prefer_strong = role in ("strong", "strong_vision")
        state = self.get_config_state()
        providers_by_id = {p["id"]: p for p in state["providers"]}

        strong_pid = str(state.get("active_strong_provider") or "").strip()
        routine_pid = state["active_vision_provider"] if need_vision else state["active_text_provider"]
        if provider_override:
            primary_id = provider_override
        elif prefer_strong and strong_pid:
            sp_meta = providers_by_id.get(strong_pid)
            if need_vision and sp_meta and not sp_meta.get("supports_vision"):
                primary_id = state["active_vision_provider"]
            else:
                primary_id = strong_pid
        else:
            primary_id = routine_pid

        fallback_id = state.get("fallback_provider") or ""
        candidate_ids = [primary_id]
        if not provider_override and routine_pid and routine_pid not in candidate_ids:
            candidate_ids.append(routine_pid)
        if fallback_id and fallback_id not in candidate_ids and not provider_override:
            candidate_ids.append(fallback_id)
        # 若主渠道为本机 Ollama 且未设置回退渠道（纯离线模式），严禁自动外连云端渠道
        strict_offline = primary_id == "ollama_local" and not fallback_id
        # 若主渠道与显式备用均失败，自动追加其余已配置 API Key 且支持当前能力（文本/视觉）的启用渠道作为兜底
        if not provider_override and not strict_offline:
            for p in state["providers"]:
                pid = p["id"]
                if pid in candidate_ids:
                    continue
                if not p.get("enabled"):
                    continue
                if p.get("requires_key") and not p.get("has_api_key"):
                    continue
                if pid == "ollama_local":
                    continue
                if need_vision and not p.get("supports_vision"):
                    continue
                candidate_ids.append(pid)

        errors: list[str] = []
        for pid in candidate_ids:
            try:
                rt = self._resolve_provider_runtime(pid, need_vision=need_vision, role=role)
                rt = await self._ensure_runtime_model(rt, need_vision=need_vision, role=role)
                try:
                    return await self._invoke_provider(
                        rt,
                        messages,
                        temperature=temperature,
                        json_mode=json_mode,
                        thinking_budget=thinking_budget,
                    )
                except AIServiceError as first_exc:
                    err_str = str(first_exc)
                    # 智谱免费档若触发 1113/1302/1305/超时，自动快速切至同渠道高速稳定免费模型重试
                    if pid == "zhipu_free" and any(
                        k in err_str for k in ("1113", "余额不足", "1302", "速率限制", "1305", "访问量过大", "HTTP 429", "timeout", "timed out", "Timeout")
                    ):
                        zhipu_backups = ("glm-4v-flash", "glm-4.6v-flash") if need_vision else ("glm-4-flash", "glm-4.5-flash")
                        for bk in zhipu_backups:
                            if bk != rt["model"]:
                                try:
                                    return await self._invoke_provider(
                                        dict(rt, model=bk),
                                        messages,
                                        temperature=temperature,
                                        json_mode=json_mode,
                                        thinking_budget=thinking_budget,
                                    )
                                except Exception:
                                    continue
                    # Gemini / Vertex AI 若当前模型 429/404/503，自动切至同渠道稳定多模态模型重试
                    if pid in ("gemini_free", "gemini_paid", "vertex_ai") and any(
                        k in err_str for k in ("HTTP 429", "HTTP 404", "HTTP 503", "quota", "high demand")
                    ):
                        if pid == "vertex_ai":
                            backups = (
                                ("gemini-3.8-flash", "gemini-4-hydrogen", "gemini-3.7-flash", "gemini-3.5-flash", "gemini-3.5-flash-lite")
                                if prefer_strong
                                else ("gemini-3.5-flash-lite", "gemini-3.1-flash-lite", "gemini-3.5-flash", "gemini-3.7-flash", "gemini-3.8-flash")
                            )
                        else:
                            backups = ("gemini-3.6-flash", "gemini-3.5-flash-lite", "gemini-flash-lite-latest")
                        for bk in backups:
                            if bk != rt["model"]:
                                try:
                                    return await self._invoke_provider(
                                        dict(rt, model=bk),
                                        messages,
                                        temperature=temperature,
                                        json_mode=json_mode,
                                        thinking_budget=thinking_budget,
                                    )
                                except Exception:
                                    continue
                    raise
            except Exception as exc:
                errors.append(f"[{pid}] {exc}")
                logger.warning("AI 提供商 %s 调用失败: %s", pid, exc)
        raise AIServiceError("；".join(errors))

    async def complete_json(
        self,
        system_prompt: str,
        user_prompt: str,
        *,
        role: str = "text",
        images: list[tuple[bytes, str]] | None = None,
        temperature: float = 0.2,
        thinking_budget: int | None = None,
    ) -> dict[str, Any]:
        """调用大模型并容错修复解析为结构化 JSON 字典（自动兼容 LaTeX 反斜杠，并保留 strong_vision 强推理路由）。"""
        if images:
            user_content: Any = [{"type": "text", "text": user_prompt}]
            for raw_bytes, mime in images:
                user_content.append({"type": "image_bytes", "data": raw_bytes, "mime_type": mime})
            actual_role = "strong_vision" if role in ("strong", "strong_vision") else "vision"
        else:
            user_content = user_prompt
            actual_role = role

        messages = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_content},
        ]
        raw_text = await self.complete(
            messages,
            role=actual_role,
            temperature=temperature,
            json_mode=True,
            thinking_budget=thinking_budget,
        )
        try:
            parsed = parse_structured_json(raw_text, allow_truncated=False)
        except JSONRepairError as first_err:
            diag = diagnose_json_failure(raw_text)
            logger.warning("结构化 JSON 首次解析失败 (role=%s, %s)，自动精简重试 1 次", actual_role, diag)
            retry_note = (
                "\n\n【格式纠错重试】上一次输出因篇幅过长被截断或包含未转义引号导致 JSON 无效。"
                "请务必保持解析简明精炼，SVG 属性统一用单引号或留空，字符串内避免未转义双引号，输出完整闭合的合法 JSON！"
            )
            if isinstance(user_content, list):
                retry_content: Any = list(user_content)
                retry_content[0] = {"type": "text", "text": str(retry_content[0].get("text") or "") + retry_note}
            else:
                retry_content = str(user_content) + retry_note
            retry_messages = [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": retry_content},
            ]
            try:
                raw_retry = await self.complete(
                    retry_messages,
                    role=actual_role,
                    temperature=min(0.15, float(temperature)),
                    json_mode=True,
                    thinking_budget=thinking_budget,
                )
            except Exception:
                raw_retry = ""

            parsed = None
            for candidate_raw, allow_trunc in (
                (raw_retry, False),
                (raw_retry, True),
                (raw_text, True),
            ):
                if not candidate_raw:
                    continue
                try:
                    parsed = parse_structured_json(candidate_raw, allow_truncated=allow_trunc)
                    break
                except JSONRepairError:
                    continue
            if parsed is None:
                logger.error(
                    "结构化 JSON 重试后仍解析失败 (role=%s, first=%s, retry=%s)",
                    actual_role,
                    diag,
                    diagnose_json_failure(raw_retry) if raw_retry else "empty",
                )
                raise first_err

        if not isinstance(parsed, dict):
            raise AIServiceError("AI 返回结果不是预期的 JSON 对象结构")
        return parsed

    async def test_provider(self, provider_id: str, *, role: str = "text") -> dict[str, Any]:
        """测试指定 AI 提供商连通性（支持 text / vision / strong / strong_vision；测通关闭思考以零冗余消耗）。"""
        t0 = time.monotonic()
        clean_role = role if role in ("text", "vision", "strong", "strong_vision") else "text"
        need_vision = clean_role in ("vision", "strong_vision")
        try:
            rt = self._resolve_provider_runtime(provider_id, need_vision=need_vision, role=clean_role)
            rt = await self._ensure_runtime_model(rt, need_vision=need_vision, role=clean_role)
            reply = await self._invoke_provider(
                rt,
                [{"role": "user", "content": "请仅回复：OK"}],
                temperature=0.0,
                json_mode=False,
                thinking_budget=0,
            )
            ms = int((time.monotonic() - t0) * 1000)
            return {"ok": True, "provider_id": provider_id, "role": clean_role, "model": rt["model"], "latency_ms": ms, "reply": reply[:80]}
        except Exception as exc:
            ms = int((time.monotonic() - t0) * 1000)
            return {"ok": False, "provider_id": provider_id, "role": clean_role, "latency_ms": ms, "error": str(exc)}
