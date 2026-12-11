"""模型工厂：这里错一个参数，全项目的调用都跟着错。

这个文件是补出来的：`llm.py` 之前一条用例都没有，于是 `llm_base_url` 配了也没被传下去
（``ChatDeepSeek`` 只认自己的默认值），一直到真机跑全链路才暴露——配了网关却还在打官方站点。
"""

from __future__ import annotations

import pytest

from autoparts.agent.config import THINKING_PROFILE, TOOL_PROFILE
from autoparts.agent.llm import (
    build_chat_model,
    get_thinking_model,
    get_tool_model,
    require_tool_support,
)
from autoparts.settings import Settings
from autoparts.shared.errors import ConfigError


def settings(**overrides: object) -> Settings:
    base: dict[str, object] = {
        "deepseek_api_key": "sk-test-1234567890",
        "llm_base_url": "http://127.0.0.1:8899",
    }
    base.update(overrides)
    return Settings(**base)  # type: ignore[arg-type]


def test_base_url_is_passed_through() -> None:
    """配了网关就必须打到网关。漏传这一项时，本地替身模型/内网网关全都用不上。"""
    model = build_chat_model(TOOL_PROFILE, settings=settings())

    # 传的是别名 base_url，落在字段 api_base 上（openai_api_base 要等建 client 才填）
    assert model.api_base == "http://127.0.0.1:8899"


def test_api_key_and_model_come_from_settings_and_profile() -> None:
    model = build_chat_model(TOOL_PROFILE, settings=settings())

    assert model.model_name == TOOL_PROFILE.model
    assert model.max_tokens == TOOL_PROFILE.max_tokens
    assert model.streaming is True


def test_tool_profile_carries_its_temperature() -> None:
    model = build_chat_model(TOOL_PROFILE, settings=settings())

    assert model.temperature == TOOL_PROFILE.temperature


def test_thinking_profile_has_no_temperature() -> None:
    """reasoner 不吃 temperature：传了只是噪音，所以字段是 None 而不是 0。"""
    model = build_chat_model(THINKING_PROFILE, settings=settings())

    assert THINKING_PROFILE.temperature is None
    assert model.model_name == THINKING_PROFILE.model


def test_missing_key_fails_here_not_at_the_first_call() -> None:
    with pytest.raises(ConfigError):
        build_chat_model(TOOL_PROFILE, settings=settings(deepseek_api_key=None))


def test_require_tool_support_accepts_the_tool_profile() -> None:
    require_tool_support(TOOL_PROFILE)  # 不抛就是通过


def test_require_tool_support_rejects_the_thinking_profile() -> None:
    with pytest.raises(ConfigError, match="不支持工具调用"):
        require_tool_support(THINKING_PROFILE)


def test_tool_model_is_the_one_that_can_bind_tools() -> None:
    assert get_tool_model(settings=settings()).model_name == TOOL_PROFILE.model


def test_thinking_model_does_not_require_tool_support() -> None:
    assert get_thinking_model(settings=settings()).model_name == THINKING_PROFILE.model
