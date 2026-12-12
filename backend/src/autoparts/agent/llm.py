"""LLM 工厂：把 profile + 配置变成可调用的模型对象。

这里只做三件事：取密钥、按 profile 传参、把「能不能绑工具」提前判断掉。
所有 Agent 都从这里拿模型，没有第二个地方 new ChatDeepSeek——否则「评审用的模型
温度是多少」这种问题要翻三份代码才能回答。
"""

from __future__ import annotations

from dataclasses import replace

from langchain_core.language_models import BaseChatModel
from langchain_deepseek import ChatDeepSeek

from ..settings import Settings, get_settings
from ..shared.errors import ConfigError
from .config import THINKING_PROFILE, TOOL_PROFILE, LlmProfile

__all__ = ["build_chat_model", "get_thinking_model", "get_tool_model", "require_tool_support"]


def build_chat_model(profile: LlmProfile, settings: Settings | None = None) -> BaseChatModel:
    """按 profile 构造模型。缺密钥在这里报错，而不是在第一次调用时 401。"""
    resolved = settings or get_settings()
    kwargs: dict[str, object] = {
        "model": profile.model,
        "max_tokens": profile.max_tokens,
        "streaming": True,
        "api_key": resolved.require_llm_key().get_secret_value(),
        # 必须显式传：不传的话它只认 OPENAI_BASE_URL / 自己的默认值，
        # settings 里的 llm_base_url 就成了摆设——配了网关却打到了官方站点。
        "base_url": resolved.llm_base_url,
    }
    # reasoner 不吃 temperature，传了是噪音：显式不传，而不是传 0 假装调过
    if profile.temperature is not None:
        kwargs["temperature"] = profile.temperature
    return ChatDeepSeek(**kwargs)  # type: ignore[arg-type]


def require_tool_support(profile: LlmProfile) -> None:
    """绑工具前先判断。等到 ``bind_tools()`` 报错，堆栈已经在 Agent 循环深处了。"""
    if not profile.supports_tools:
        raise ConfigError(
            f"{profile.model} 不支持工具调用，不能用于 Agent 主循环",
            hint="主循环用 TOOL_PROFILE（需 supports_tools=True）；推理轮用 THINKING_PROFILE",
        )


def get_tool_model(settings: Settings | None = None) -> BaseChatModel:
    """Agent 主循环用的模型（可绑 23 个工具）。"""
    resolved = settings or get_settings()
    # 只换名字，不换调用姿态：能不能绑工具、温度多少由 profile 说了算，
    # 所以换成 qwen-plus / kimi-k2 这类兼容模型时，主循环行为仍是同一套。
    profile = _with_model(TOOL_PROFILE, resolved.llm_model)
    require_tool_support(profile)
    return build_chat_model(profile, resolved)


def get_thinking_model(
    settings: Settings | None = None, *, model: str | None = None
) -> BaseChatModel:
    """评审/分析用的模型（不绑工具，单次调用）。

    ``model`` 来自 ``harness.yaml: review.model``：评审是一次性的打分调用，没有必须
    用推理模型的理由，换成便宜的对话模型是实打实的省钱。它没写具体名字时，才看
    ``LLM_THINKING_MODEL``——流程配置的优先级高于部署配置。
    其余参数（温度、max_tokens、不绑工具）跟随 THINKING_PROFILE：只换模型名，不换调用姿态。
    """
    resolved = settings or get_settings()
    profile = _with_model(THINKING_PROFILE, model or resolved.llm_thinking_model)
    return build_chat_model(profile, resolved)


def _with_model(profile: LlmProfile, model: str | None) -> LlmProfile:
    """把 profile 里的模型名换成配置值；没配就原样返回。

    不用把模型名做成字段级自由配置：``supports_tools`` 与 ``temperature`` 不能从
    一个字符串推导出来，能力声明必须留在代码里（见 ``agent/config.py``）。
    """
    return profile if not model else replace(profile, model=model)
