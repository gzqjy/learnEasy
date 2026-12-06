"""LearnEasy v2 多协议 AI 服务包。"""

from app.ai.presets import BUILTIN_AI_PROVIDERS, BUILTIN_PROVIDER_MAP, build_default_ai_settings
from app.ai.service import AIService, AIServiceError

__all__ = [
    "AIService",
    "AIServiceError",
    "BUILTIN_AI_PROVIDERS",
    "BUILTIN_PROVIDER_MAP",
    "build_default_ai_settings",
]
