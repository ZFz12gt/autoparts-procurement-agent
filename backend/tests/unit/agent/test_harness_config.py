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
