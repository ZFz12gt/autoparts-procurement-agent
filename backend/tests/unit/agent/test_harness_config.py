"""harness.yaml 的加载与降级。

只测「配置写坏之后行为是什么」这一类问题：它决定了线上改一行 yaml 是生效、
还是静默变回默认值。
"""

from __future__ import annotations

from pathlib import Path

import pytest

from autoparts.agent.harness.config import DEFAULT_CONFIG, load_harness_config
from autoparts.agent.harness.phases import PHASE_ORDER

PHASES_YAML = "".join(
    f"  - name: {phase.value}\n    label: {phase.value}\n" for phase in PHASE_ORDER
)


def write(tmp_path: Path, body: str) -> Path:
    path = tmp_path / "harness.yaml"
    path.write_text(body, encoding="utf-8")
    return path


def test_missing_file_degrades_to_defaults(tmp_path: Path) -> None:
    config = load_harness_config(tmp_path / "nope.yaml")

    assert config.degraded
    assert config.labels == DEFAULT_CONFIG.labels


def test_trace_switch_defaults_to_on(tmp_path: Path) -> None:
    """少写一段 observability 不该让阶段 trace 悄悄消失。"""
    config = load_harness_config(write(tmp_path, f"phases:\n{PHASES_YAML}"))

    assert not config.degraded
    assert config.trace_phase_transitions is True


def test_review_can_override_grader_model_and_timeouts(tmp_path: Path) -> None:
    """评审的模型和两个超时都能单独调：grader 可以降级到便宜模型，
    分类器的超时又比 grader 急（用户在等第一帧）。"""
    config = load_harness_config(
        write(
            tmp_path,
            f"phases:\n{PHASES_YAML}\nreview:\n"
            "  model: deepseek-chat\n"
            "  timeout_seconds: 12\n"
            "  router_timeout_seconds: 3\n",
        )
    )

    assert not config.degraded
    assert config.review.model == "deepseek-chat"
    assert config.review.timeout_seconds == 12
    assert config.review.router_timeout_seconds == 3
    # 没写的字段保持默认，不会因为只改了模型就整份重置
    assert config.review.max_iterations == 3


def test_blank_grader_model_degrades_loudly(tmp_path: Path) -> None:
    """空字符串只会让 grader 莫名地不说话，不能当成「没配」。"""
    config = load_harness_config(
        write(tmp_path, f"phases:\n{PHASES_YAML}\nreview:\n  model: '  '\n")
    )

    assert config.degraded
    assert any("review.model" in problem for problem in config.problems)


def test_trigger_keywords_can_be_overridden(tmp_path: Path) -> None:
    config = load_harness_config(
        write(
            tmp_path,
            f"phases:\n{PHASES_YAML}\nreview:\n  trigger_keywords: [对账, 盘点]\n",
        )
    )

    assert not config.degraded
    assert config.review.trigger_keywords == ("对账", "盘点")


def test_empty_trigger_keywords_degrades_loudly(tmp_path: Path) -> None:
    """空表不等于「用默认」：它等于把关键词触发整段关掉，不能静默生效。"""
    config = load_harness_config(
        write(tmp_path, f"phases:\n{PHASES_YAML}\nreview:\n  trigger_keywords: []\n")
    )

    assert config.degraded
    assert any("trigger_keywords" in problem for problem in config.problems)
    assert config.review.trigger_keywords  # 降级后仍然是内置表


def test_trace_switch_can_be_turned_off(tmp_path: Path) -> None:
    config = load_harness_config(
        write(
            tmp_path,
            f"phases:\n{PHASES_YAML}\nobservability:\n  trace_phase_transitions: false\n",
        )
    )

    assert not config.degraded
    assert config.trace_phase_transitions is False


@pytest.mark.parametrize("bad", ["no", 1, 0, None, [], {}])
def test_bad_trace_switch_degrades_loudly(tmp_path: Path, bad: object) -> None:
    """非布尔值不能当成 false 用：那会让「关掉」和「写错了」长得一模一样。"""
    config = load_harness_config(
        write(
            tmp_path,
            f"phases:\n{PHASES_YAML}\nobservability:\n  trace_phase_transitions: {bad!r}\n",
        )
    )

    assert config.degraded
    assert any("trace_phase_transitions" in problem for problem in config.problems)
    assert config.trace_phase_transitions is True
