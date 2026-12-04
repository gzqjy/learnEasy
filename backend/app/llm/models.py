"""大模型路由数据模型与异常定义。"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

# 统一三角色枚举定义
LLMRole = Literal["vision", "generation", "verification"]
VALID_LLM_ROLES: tuple[LLMRole, ...] = ("vision", "generation", "verification")


class JSONRepairError(ValueError):
    """当模型返回文本无法修复或解析为合法 JSON 对象/数组时抛出。"""


class LLMConfigError(RuntimeError):
    """当指定角色的大模型配置缺失必填项或参数非法时抛出。"""


class LLMRequestError(RuntimeError):
    """当大模型 HTTP 调用失败、响应格式异常或重试耗尽时抛出。"""


class TokenUsage(BaseModel):
    """大模型单次或累计 Token 消耗统计。"""

    model_config = ConfigDict(extra="ignore")

    prompt_tokens: int = Field(default=0, ge=0)
    completion_tokens: int = Field(default=0, ge=0)
    total_tokens: int = Field(default=0, ge=0)

    def add(self, other: TokenUsage) -> TokenUsage:
        """就地累加另一份 Token 消耗计数，并返回自身以便链式使用。"""
        if not isinstance(other, TokenUsage):
            raise TypeError("仅支持累加 TokenUsage 实例")
        self.prompt_tokens += other.prompt_tokens
        self.completion_tokens += other.completion_tokens
        self.total_tokens += other.total_tokens
        return self

    def __add__(self, other: object) -> TokenUsage:
        """支持不可变相加运算，返回新的 TokenUsage 汇总实例。"""
        if not isinstance(other, TokenUsage):
            return NotImplemented
        return TokenUsage(
            prompt_tokens=self.prompt_tokens + other.prompt_tokens,
            completion_tokens=self.completion_tokens + other.completion_tokens,
            total_tokens=self.total_tokens + other.total_tokens,
        )


class LLMResponse(BaseModel):
    """大模型统一文本/多模态调用返回结构。"""

    model_config = ConfigDict(extra="ignore")

    content: str
    model: str
    role: LLMRole
    usage: TokenUsage = Field(default_factory=TokenUsage)
