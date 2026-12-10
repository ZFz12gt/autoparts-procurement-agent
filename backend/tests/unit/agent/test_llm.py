"""LLM 工厂的测试。

不联网、不真调模型：只验证「传出去的参数对不对」和「缺密钥时是不是当场报错」。
这两件事出错的表现分别是「模型行为莫名其妙」和「第一次对话才 401」，都很难查。
"""

from __future__ import annotations

from typing import Any

import pytest

from autoparts.agent.config import (
    PROFILES,
    THINKING_PROFILE,
    TOOL_PROFILE,
    LlmProfile,
    LlmPurpose,
    profile_for,
)
from autoparts.agent.llm import (
    build_chat_model,
    get_thinking_model,
    get_tool_model,
    require_tool_support,
)
from autoparts.domain.errors import DomainError
from autoparts.settings import Settings
from autoparts.shared.errors import ConfigError

VALID_KEY = "sk-1234567890abcdef"


def make_settings(**overrides: Any) -> Settings:
    return Settings(**{"deepseek_api_key": VALID_KEY, **overrides})


# ---------------------------------------------------------------- profile 策略


def test_two_profiles_with_different_jobs() -> None:
    assert TOOL_PROFILE.supports_tools is True
    assert THINKING_PROFILE.supports_tools is False
    assert TOOL_PROFILE.model != THINKING_PROFILE.model
    # 工具调用要稳定，温度压得低；推理模型不吃温度，必须是 None
    assert TOOL_PROFILE.temperature == 0.2
    assert THINKING_PROFILE.temperature is None


def test_profiles_are_reachable_by_purpose() -> None:
    assert profile_for(LlmPurpose.TOOL_USE) is TOOL_PROFILE
    assert profile_for(LlmPurpose.THINKING) is THINKING_PROFILE
    assert set(PROFILES) == set(LlmPurpose)


@pytest.mark.parametrize(
    ("overrides", "expected"),
    [
        ({"model": "  "}, "模型名"),
        ({"max_tokens": 0}, "max_tokens"),
        ({"temperature": 2.5}, "temperature"),
        ({"temperature": 0.5, "supports_tools": False}, "不支持工具调用"),
    ],
)
def test_profile_rejects_incoherent_settings(overrides: dict[str, Any], expected: str) -> None:
    base: dict[str, Any] = {
        "purpose": LlmPurpose.TOOL_USE,
        "model": "deepseek-chat",
        "temperature": 0.2,
        "max_tokens": 1024,
        "supports_tools": True,
        "note": "",
    }
    with pytest.raises(DomainError) as excinfo:
        LlmProfile(**{**base, **overrides})
    assert expected in str(excinfo.value)


# ---------------------------------------------------------------- 参数传递


def test_tool_model_passes_expected_arguments() -> None:
    model = get_tool_model(make_settings())

    assert model.model_name == "deepseek-chat"
    assert model.temperature == 0.2
    assert model.max_tokens == 2048
    assert model.streaming is True


def test_thinking_model_omits_temperature() -> None:
    """reasoner 不吃 temperature：传 0 只会让人以为调过参。"""
    model = get_thinking_model(make_settings())

    assert model.model_name == "deepseek-reasoner"
    assert model.max_tokens == 4096
    assert getattr(model, "temperature", None) is None


def test_missing_key_fails_when_building_the_model() -> None:
    """缺密钥必须在这里炸，而不是在用户发出第一条消息时返回 401。"""
    with pytest.raises(ConfigError) as excinfo:
        get_tool_model(Settings())

    assert "DEEPSEEK_API_KEY" in str(excinfo.value)


def test_key_is_taken_from_settings_not_from_the_environment() -> None:
    model = get_tool_model(make_settings(deepseek_api_key="sk-another-key-0123"))

    assert model.api_key.get_secret_value() == "sk-another-key-0123"


def test_build_chat_model_uses_the_injected_settings() -> None:
    profile = TOOL_PROFILE
    model = build_chat_model(profile, make_settings())

    assert model.max_tokens == profile.max_tokens


# ---------------------------------------------------------------- 提前拦截


def test_tool_support_check_passes_for_tool_profile() -> None:
    require_tool_support(TOOL_PROFILE)  # 不抛就是通过


def test_tool_support_check_blocks_thinking_profile() -> None:
    with pytest.raises(ConfigError) as excinfo:
        require_tool_support(THINKING_PROFILE)

    assert "不支持工具调用" in str(excinfo.value)
    assert excinfo.value.hint  # 告诉人该换成哪个 profile
