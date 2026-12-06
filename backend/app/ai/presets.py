"""内置免费 AI 预设、本地免 Key Ollama 与主流付费 AI 提供商元数据（零模型名硬编码，所有模型列表均通过 API 实时获取）。"""

from __future__ import annotations

from typing import Any, Literal

ProtocolType = Literal["openai", "gemini", "vertex", "ollama"]
TierType = Literal["free", "local_free", "paid"]

BUILTIN_AI_PROVIDERS: list[dict[str, Any]] = [
    # ---------- 免费 AI 默认预设 ----------
    {
        "id": "zhipu_free",
        "name": "智谱清言（免费档）",
        "tier": "free",
        "protocol": "openai",
        "base_url": "https://open.bigmodel.cn/api/paas/v4",
        "requires_key": True,
        "supports_vision": True,
        "badge": "免费推荐 · 国内直连",
        "description": "智谱官方免费档（已自动过滤收费模型）：免费文本 glm-4.5-flash / glm-4.7-flash / glm-4-flash，免费视觉 glm-4.6v-flash / glm-4v-flash。",
        "signup_url": "https://open.bigmodel.cn/",
    },
    {
        "id": "gemini_free",
        "name": "Google Gemini AI Studio（免费层）",
        "tier": "free",
        "protocol": "gemini",
        "base_url": "https://generativelanguage.googleapis.com/v1beta",
        "requires_key": True,
        "supports_vision": True,
        "badge": "免费强推理 · 原生视觉",
        "description": "Google AI Studio 免费层（已自动过滤无免费额度的 Pro/Omni/下线模型）：文本与视觉一体化，推荐 gemini-3.6-flash / gemini-3.5-flash-lite。",
        "signup_url": "https://aistudio.google.com/apikey",
    },
    {
        "id": "siliconflow_free",
        "name": "硅基流动 SiliconFlow（免费模型）",
        "tier": "free",
        "protocol": "openai",
        "base_url": "https://api.siliconflow.cn/v1",
        "requires_key": True,
        "supports_vision": True,
        "badge": "免费开源 · 国内高速",
        "description": "已自动过滤 Pro/ 等收费模型，保留 Qwen2.5-7B / Qwen3-8B / GLM-4-9B 与免费视觉 Qwen2.5-VL-7B / GLM-4.1V-9B。",
        "signup_url": "https://cloud.siliconflow.cn/",
    },
    {
        "id": "groq_free",
        "name": "Groq（极速免费层）",
        "tier": "free",
        "protocol": "openai",
        "base_url": "https://api.groq.com/openai/v1",
        "requires_key": True,
        "supports_vision": True,
        "badge": "免费额度 · 极速推理",
        "description": "提供每日免费推理额度，通过 /models 接口实时同步可用模型。",
        "signup_url": "https://console.groq.com/keys",
    },
    {
        "id": "ollama_local",
        "name": "本机 Ollama（离线免 Key）",
        "tier": "local_free",
        "protocol": "ollama",
        "base_url": "http://127.0.0.1:11434",
        "requires_key": False,
        "supports_vision": True,
        "badge": "本地免费 · 零密钥隐私",
        "description": "自动调用本机 /api/tags 接口探测已安装的开源免费模型，无需 API Key。",
        "signup_url": "https://ollama.com/",
    },
    # ---------- 付费 / 旗舰 AI 预设 ----------
    {
        "id": "vertex_ai",
        "name": "Google Cloud Vertex AI（消费 GCP 赠金）",
        "tier": "paid",
        "protocol": "vertex",
        "base_url": "https://aiplatform.googleapis.com/v1/publishers/google",
        "requires_key": True,
        "supports_vision": True,
        "badge": "GCP $300/$100 赠金直扣",
        "description": "直连 Google Cloud Vertex AI，自动消费 $300 迎新赠金与 $100 开发者赠金。支持粘贴 Vertex AI API Key（AQ.../AIza...）或 GCP Service Account JSON 密钥全文（也可填本机 JSON 路径）。",
        "signup_url": "https://console.cloud.google.com/vertex-ai/studio/settings/api-keys",
    },
    {
        "id": "gemini_paid",
        "name": "Google Gemini（付费旗舰）",
        "tier": "paid",
        "protocol": "gemini",
        "base_url": "https://generativelanguage.googleapis.com/v1beta",
        "requires_key": True,
        "supports_vision": True,
        "badge": "旗舰推理 · 原生协议",
        "description": "原生 Google Gemini 付费配置，通过 API 实时获取当前账号可用的全部模型。",
        "signup_url": "https://aistudio.google.com/",
    },
    {
        "id": "deepseek",
        "name": "DeepSeek 深度求索",
        "tier": "paid",
        "protocol": "openai",
        "base_url": "https://api.deepseek.com/v1",
        "requires_key": True,
        "supports_vision": False,
        "badge": "高性价比 · 理科强项",
        "description": "高性价比中文推理模型，通过 /models 接口实时拉取可用模型。",
        "signup_url": "https://platform.deepseek.com/",
    },
    {
        "id": "openai",
        "name": "OpenAI",
        "tier": "paid",
        "protocol": "openai",
        "base_url": "https://api.openai.com/v1",
        "requires_key": True,
        "supports_vision": True,
        "badge": "全球主流 · 多模态",
        "description": "通过 OpenAI /v1/models 接口动态获取当前账号可用模型。",
        "signup_url": "https://platform.openai.com/",
    },
    {
        "id": "qwen_dashscope",
        "name": "阿里通义千问（百炼）",
        "tier": "paid",
        "protocol": "openai",
        "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
        "requires_key": True,
        "supports_vision": True,
        "badge": "国内主流 · 视觉强项",
        "description": "阿里云百炼 OpenAI 兼容接口，动态拉取可用文本与视觉模型。",
        "signup_url": "https://bailian.console.aliyun.com/",
    },
    {
        "id": "kimi",
        "name": "月之暗面 Kimi",
        "tier": "paid",
        "protocol": "openai",
        "base_url": "https://api.moonshot.cn/v1",
        "requires_key": True,
        "supports_vision": True,
        "badge": "长文本强项",
        "description": "通过 /v1/models 接口动态获取可用长文本与视觉模型。",
        "signup_url": "https://platform.moonshot.cn/",
    },
    {
        "id": "custom",
        "name": "自定义兼容接口",
        "tier": "paid",
        "protocol": "openai",
        "base_url": "",
        "requires_key": True,
        "supports_vision": True,
        "badge": "自由扩展",
        "description": "任意第三方中转站、自建 vLLM 或私有兼容接口，支持自动从 /models 接口拉取模型。",
        "signup_url": "",
    },
]

BUILTIN_PROVIDER_MAP: dict[str, dict[str, Any]] = {p["id"]: p for p in BUILTIN_AI_PROVIDERS}


def build_default_ai_settings() -> dict[str, Any]:
    """生成开箱默认 AI 设置（不写死任何具体模型 ID，模型列表完全由 API 接口动态发现）。"""
    providers: dict[str, dict[str, Any]] = {}
    for p in BUILTIN_AI_PROVIDERS:
        providers[p["id"]] = {
            "id": p["id"],
            "name": p["name"],
            "tier": p["tier"],
            "protocol": p["protocol"],
            "base_url": p["base_url"],
            "text_model": "",
            "vision_model": "",
            "strong_model": "",
            "discovered_models": [],
            "enabled": p["tier"] in ("free", "local_free"),
            "timeout_seconds": 90.0,
        }
    return {
        "active_text_provider": "gemini_free",
        "active_vision_provider": "gemini_free",
        "active_strong_provider": "",
        "fallback_provider": "ollama_local",
        "providers": providers,
    }
