"""应用装配里的决策：哪些东西缺了必须退出，哪些缺了可以降级。"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest

from autoparts.agent.harness.config import DEFAULT_CONFIG, ReviewPolicy
from autoparts.api import app as app_module
from autoparts.settings import Settings


def settings_without_key() -> Settings:
    """没有密钥 = None（空字符串会被校验器拒掉，那正是「配错了要报错」的场景）。"""
    return Settings(deepseek_api_key=None, prompts_dir=Path("."))


def test_rules_strategy_never_builds_a_grader(monkeypatch: pytest.MonkeyPatch) -> None:
    """规则档评审压根不需要模型：连构建都不该尝试（省一次配置校验）。"""

    def boom(*args: object, **kwargs: object) -> None:
        raise AssertionError("rules 档不该去造评审模型")

    monkeypatch.setattr(app_module, "get_thinking_model", boom)
    config = replace(DEFAULT_CONFIG, review=ReviewPolicy(strategy="rules"))

    assert app_module._make_reviewer(config, settings_without_key()) is not None


def test_missing_key_degrades_to_rules_instead_of_failing() -> None:
    """评审模型缺密钥 → 降级成规则档继续服务（和「提示词缺失必须退出」相反）。"""
    reviewer = app_module._make_reviewer(DEFAULT_CONFIG, settings_without_key())

    assert reviewer is not None


def test_hybrid_strategy_tries_to_build_a_grader(monkeypatch: pytest.MonkeyPatch) -> None:
    used: list[object] = []

    def fake(settings: object) -> object:
        used.append(settings)
        return object()

    monkeypatch.setattr(app_module, "get_thinking_model", fake)

    app_module._make_reviewer(DEFAULT_CONFIG, settings_without_key())

    assert used  # hybrid 档确实尝试过
