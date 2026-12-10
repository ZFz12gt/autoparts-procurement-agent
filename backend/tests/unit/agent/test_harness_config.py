"""Harness 配置加载的测试。

「降级不崩」容易写，但**降级而不沉默**才是重点：配置写错时必须留下 problems，否则
运维会以为 yaml 里的改动生效了，而实际跑的是内置默认值。所以每个用例都同时断言
「没崩」和「说清了哪里错」。
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from autoparts.agent.harness.config import (
    DEFAULT_CONFIG,
    HarnessConfig,
    ReviewPolicy,
    TaskType,
    load_harness_config,
)
from autoparts.agent.harness.phases import PHASE_ORDER, Phase
from autoparts.settings import Settings

GOOD: dict[str, object] = {
    "phases": [
        {"name": "planning", "label": "规划中"},
        {"name": "executing", "label": "执行中"},
        {"name": "reviewing", "label": "审查中"},
        {"name": "result", "label": "已完成"},
    ],
    "review": {
        "mode": "auto",
        "strategy": "hybrid",
        "timeout_seconds": 5,
        "max_iterations": 2,
        "min_length": 30,
    },
    "task_types": {"order": ["下单", "采购单"], "inventory": ["库存"]},
    "rubrics": {"default": "1. 有结论", "order": "1. 字段完整"},
}


def write_config(tmp_path: Path, payload: object) -> Path:
    path = tmp_path / "harness.yaml"
    path.write_text(yaml.safe_dump(payload, allow_unicode=True), encoding="utf-8")
    return path


@pytest.fixture(autouse=True)
def _quiet(monkeypatch: pytest.MonkeyPatch) -> None:
    """降级路径会打 ERROR：测试里静音，避免污染输出（断言的是返回值不是日志）。"""
    from autoparts.agent.harness import config as config_module

    monkeypatch.setattr(config_module.logger, "error", lambda *args, **kwargs: None)


def test_repository_config_is_valid() -> None:
    """仓库自带 harness.yaml 必须能通过校验，否则部署即降级。"""
    config = load_harness_config()

    assert config.source == "file"
    assert config.degraded is False
    assert config.problems == ()


def test_repository_config_keeps_the_four_phases() -> None:
    config = load_harness_config()

    assert tuple(config.labels) == PHASE_ORDER
    assert all(label for label in config.labels.values())


def test_review_policy_fields_are_typed() -> None:
    config = load_harness_config()

    assert config.review.mode == "auto"
    assert config.review.strategy == "hybrid"
    assert config.review.timeout_seconds == 8.0
    assert config.review.max_iterations == 3


def test_task_types_only_use_known_values() -> None:
    config = load_harness_config()

    assert set(config.task_types) <= set(TaskType)
    assert "库存" in config.keywords_of(TaskType.INVENTORY)


def test_rubric_falls_back_to_default() -> None:
    config = load_harness_config()

    assert config.rubric_for(TaskType.DEFAULT) == config.rubrics["default"]
    assert config.rubric_for(TaskType.ORDER).startswith("1. 订单字段完整")


def test_missing_phase_label_falls_back_to_default(tmp_path: Path) -> None:
    """label 只影响展示：没写就用内置中文名，不至于让整份配置降级。"""
    payload = {
        **GOOD,
        "phases": [{"name": phase.value} for phase in PHASE_ORDER],
    }
    config = load_harness_config(write_config(tmp_path, payload))

    assert config.degraded is False
    assert config.labels[Phase.PLANNING] == "规划中"


def test_custom_file_overrides_defaults(tmp_path: Path) -> None:
    path = write_config(tmp_path, GOOD)
    config = load_harness_config(path)

    assert config.source == "file"
    assert config.review.timeout_seconds == 5.0
    assert config.review.max_iterations == 2
    assert config.labels[Phase.PLANNING] == "规划中"
    assert config.keywords_of(TaskType.ORDER) == ("下单", "采购单")
    assert config.rubric_for(TaskType.ORDER) == "1. 字段完整"


def test_path_can_come_from_settings(tmp_path: Path) -> None:
    path = write_config(tmp_path, GOOD)
    settings = Settings(harness_config=path)

    assert load_harness_config(settings=settings).review.min_length == 30


# ---------------------------------------------------------------- 降级路径


def test_missing_file_degrades_with_reason(tmp_path: Path) -> None:
    config = load_harness_config(tmp_path / "nope.yaml")

    assert config.degraded is True
    assert config.source == "default"
    assert "不存在" in config.problems[0]
    assert config.labels == DEFAULT_CONFIG.labels


def test_broken_yaml_degrades(tmp_path: Path) -> None:
    path = tmp_path / "harness.yaml"
    path.write_text("phases: [unclosed", encoding="utf-8")

    config = load_harness_config(path)

    assert config.degraded is True
    assert "无法解析" in config.problems[0]


def test_non_mapping_top_level_degrades(tmp_path: Path) -> None:
    path = write_config(tmp_path, ["不是 mapping"])

    assert "顶层必须是 mapping" in load_harness_config(path).problems[0]


@pytest.mark.parametrize(
    ("mutate", "expected"),
    [
        ({"phases": []}, "phases 必须是非空列表"),
        ({"phases": [{"label": "没有名字"}]}, "含 name"),
        ({"phases": ["planning"]}, "含 name"),
        (
            {"phases": [{"name": "planning"}, {"name": "result"}]},
            "必须恰好是",
        ),
        (
            {"phases": [{"name": "thinking", "label": "思考"}]},
            "不是已知阶段",
        ),
        ({"review": {"mode": "sometimes"}}, "review.mode"),
        ({"review": {"strategy": "magic"}}, "review.strategy"),
        ({"review": {"timeout_seconds": 0}}, "timeout_seconds"),
        ({"review": {"timeout_seconds": "8"}}, "必须是数字"),
        ({"review": {"max_iterations": 99}}, "max_iterations"),
        ({"review": {"min_length": -1}}, "min_length"),
        ({"review": {"max_iterations": "3"}}, "必须是整数"),
        ({"task_types": {"nonsense": ["x"]}}, "未知任务类型"),
        ({"task_types": {"default": ["x"]}}, "不能给 default"),
        ({"task_types": {"order": []}}, "非空关键词列表"),
        ({"task_types": {"order": ["  "]}}, "全是空白"),
        ({"rubrics": {"default": "   "}}, "是空的"),
        ({"rubrics": "不是 mapping"}, "rubrics 必须是 mapping"),
        ({"task_types": "不是 mapping"}, "task_types 必须是 mapping"),
        ({"review": "不是 mapping"}, "review 必须是 mapping"),
    ],
)
def test_invalid_values_degrade_with_specific_reason(
    tmp_path: Path, mutate: dict[str, object], expected: str
) -> None:
    payload = {**GOOD, **mutate}
    config = load_harness_config(write_config(tmp_path, payload))

    assert config.degraded is True
    assert any(expected in problem for problem in config.problems), config.problems


def test_all_problems_are_reported_at_once(tmp_path: Path) -> None:
    """一次只报一个问题，会让运维改五遍才能起得来。"""
    payload = {**GOOD, "review": {"mode": "sometimes"}, "task_types": {"nonsense": ["x"]}}
    config = load_harness_config(write_config(tmp_path, payload))

    assert len(config.problems) >= 2


def test_degraded_config_still_works(tmp_path: Path) -> None:
    """降级的重点：调用方拿到的是一份能用的配置，不是 None、也不抛异常。"""
    config = load_harness_config(write_config(tmp_path, {"phases": []}))

    assert isinstance(config, HarnessConfig)
    assert config.review == ReviewPolicy()
    assert config.rubric_for(TaskType.ANALYSIS)
