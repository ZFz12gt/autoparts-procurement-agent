"""LLM 参数策略：两套 profile，而不是一个模型加一堆 if。

为什么必须分开：

- **工具调用轮**用 ``deepseek-chat``。它支持 function calling，temperature 可控，
  需要「稳定地按 schema 产出参数」，所以温度压到 0.2。
- **推理/评审轮**用 ``deepseek-reasoner``。它更强，但**不支持工具调用**，temperature
  也不生效（传了只会被忽略，给人「我调过温度」的错觉）。

如果只用一个模型名 + 按需改 temperature，混用会在 ``bind_tools()`` 那一刻才炸，
而且炸在 Agent 循环深处；所以把「这个模型能不能绑工具」变成 profile 上的显式字段，
在构造前就判断掉。
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

from ..domain.errors import DomainError

__all__ = [
    "PROFILES",
    "THINKING_PROFILE",
    "TOOL_PROFILE",
    "LlmProfile",
    "LlmPurpose",
    "profile_for",
]


class LlmPurpose(StrEnum):
    """模型用途。调用方按用途取 profile，而不是记住模型名。"""

    TOOL_USE = "tool_use"
    THINKING = "thinking"


@dataclass(frozen=True, slots=True)
class LlmProfile:
    """一份模型参数。只描述「怎么调」，不持有密钥、不持有连接。"""

    purpose: LlmPurpose
    model: str
    temperature: float | None
    max_tokens: int
    supports_tools: bool
    note: str

    def __post_init__(self) -> None:
        if not self.model.strip():
            raise DomainError("模型名不能为空")
        if self.max_tokens <= 0:
            raise DomainError(f"max_tokens 必须 > 0，收到 {self.max_tokens}")
        if self.temperature is not None and not 0 <= self.temperature <= 2:
            raise DomainError(f"temperature 必须在 0~2 之间，收到 {self.temperature}")
        if not self.supports_tools and self.temperature is not None:
            # 不支持工具调用的模型（reasoner）同时也不吃 temperature：写个数字进去，
            # 只会让人以为自己在调参。
            raise DomainError(
                f"{self.model} 不支持工具调用，也不吃 temperature，"
                f"应显式写 None 而不是 {self.temperature}"
            )


#: 工具调用轮：稳定产出结构化参数比「有创意」重要。
TOOL_PROFILE = LlmProfile(
    purpose=LlmPurpose.TOOL_USE,
    model="deepseek-chat",
    temperature=0.2,
    max_tokens=2048,
    supports_tools=True,
    note="Agent 主循环：规划 + 调工具 + 汇总，温度低以保证参数稳定",
)

#: 推理轮：用于 Rubric 评审与复杂对比，不绑工具。
THINKING_PROFILE = LlmProfile(
    purpose=LlmPurpose.THINKING,
    model="deepseek-reasoner",
    temperature=None,
    max_tokens=4096,
    supports_tools=False,
    note="评审/分析单次调用，不复用 Agent 循环，避免和工具 schema 打架",
)

PROFILES: dict[LlmPurpose, LlmProfile] = {
    LlmPurpose.TOOL_USE: TOOL_PROFILE,
    LlmPurpose.THINKING: THINKING_PROFILE,
}


def profile_for(purpose: LlmPurpose) -> LlmProfile:
    return PROFILES[LlmPurpose(purpose)]
