"""任务路由的测试。

规则的价值在于**可预测**：同一个问题永远走同一条分支。所以这里把四类任务、
同分场景、兜底路径、以及「什么情况下评审」的矩阵都钉住。
"""

from __future__ import annotations

from dataclasses import replace

import pytest

from autoparts.agent.harness.config import DEFAULT_CONFIG, HarnessConfig, ReviewPolicy, TaskType
from autoparts.agent.harness.router import detect_task_type, route, should_review

CONFIG = DEFAULT_CONFIG


def config_with(policy: ReviewPolicy) -> HarnessConfig:
    return replace(CONFIG, review=policy)


@pytest.mark.parametrize(
    ("message", "expected"),
    [
        ("帮我分析一下这个月的采购趋势", TaskType.ANALYSIS),
        ("对比一下曼牌和博世的机油滤清器", TaskType.ANALYSIS),
        ("给刹车片下单，数量 20", TaskType.ORDER),
        ("创建订单 PO20260601001", TaskType.ORDER),
        ("查一下刹车总泵还有多少库存", TaskType.INVENTORY),
        ("哪些件缺货了", TaskType.INVENTORY),
        ("泰明顿这家供应商信用怎么样", TaskType.SUPPLIER),
        ("有哪些货源可以做替代", TaskType.SUPPLIER),
    ],
)
def test_four_task_types_are_recognized(message: str, expected: TaskType) -> None:
    task_type, hits = detect_task_type(message, CONFIG)

    assert task_type is expected
    assert hits  # 命中词要能回显，否则排障时不知道为什么选了这类


def test_no_keyword_falls_back_to_default() -> None:
    task_type, hits = detect_task_type("你好，在吗", CONFIG)

    assert task_type is TaskType.DEFAULT
    assert hits == ()


def test_blank_message_is_default() -> None:
    assert detect_task_type("   ", CONFIG)[0] is TaskType.DEFAULT


def test_most_hits_wins() -> None:
    """「供应商库存不足要下单」同时命中三类，命中数多的赢。"""
    task_type, hits = detect_task_type("供应商说库存不足，需要下单采购单补货", CONFIG)

    assert task_type is TaskType.ORDER
    assert len(hits) >= 2


def test_tie_is_broken_by_priority() -> None:
    """「分析库存」各命中一次：写操作/分析优先于查询，因为它们更容易出错。"""
    task_type, _ = detect_task_type("分析库存结构", CONFIG)

    assert task_type is TaskType.ANALYSIS


def test_keywords_are_case_insensitive() -> None:
    config = replace(CONFIG, task_types={TaskType.ORDER: ("CREATE ORDER",)})

    assert detect_task_type("please create order now", config)[0] is TaskType.ORDER


def test_custom_keywords_override_defaults() -> None:
    config = replace(CONFIG, task_types={TaskType.INVENTORY: ("余量",)})

    assert detect_task_type("余量够吗", config)[0] is TaskType.INVENTORY
    assert detect_task_type("库存够吗", config)[0] is TaskType.DEFAULT


# ---------------------------------------------------------------- 评审开关


@pytest.mark.parametrize("task_type", [TaskType.ORDER, TaskType.ANALYSIS])
def test_writes_and_analysis_are_always_reviewed(task_type: TaskType) -> None:
    assert should_review(task_type, "下单", CONFIG) is True


@pytest.mark.parametrize("task_type", [TaskType.INVENTORY, TaskType.SUPPLIER, TaskType.DEFAULT])
def test_short_queries_skip_review(task_type: TaskType) -> None:
    assert should_review(task_type, "查一下库存", CONFIG) is False


def test_long_question_is_reviewed_even_for_queries() -> None:
    """长问题通常意味着多步推理，风险不按任务类型分布。"""
    long_question = "查一下库存，" + "并且说明原因" * 10

    assert should_review(TaskType.INVENTORY, long_question, CONFIG) is True


def test_never_and_always_modes_override_everything() -> None:
    never = config_with(ReviewPolicy(mode="never"))
    always = config_with(ReviewPolicy(mode="always"))

    assert should_review(TaskType.ORDER, "下单", never) is False
    assert should_review(TaskType.DEFAULT, "你好", always) is True


def test_min_length_is_configurable() -> None:
    strict = config_with(ReviewPolicy(min_length=1))

    assert should_review(TaskType.INVENTORY, "库存", strict) is True


# ---------------------------------------------------------------- 决策对象


def test_route_explains_itself() -> None:
    decision = route("哪些件缺货了", CONFIG)

    assert decision.task_type is TaskType.INVENTORY
    assert decision.should_review is False
    assert decision.matched_keywords  # 命中词
    assert "跳过评审" in decision.reason


def test_route_reason_mentions_mode_when_forced() -> None:
    assert "never" in route("下单", config_with(ReviewPolicy(mode="never"))).reason
    assert "always" in route("你好", config_with(ReviewPolicy(mode="always"))).reason


def test_route_reason_for_reviewed_short_message() -> None:
    decision = route("给刹车片下单", CONFIG)

    assert decision.should_review is True
    assert "按规则需要评审" in decision.reason


def test_route_without_keywords_says_so() -> None:
    decision = route("你好", CONFIG)

    assert "没有命中关键词" in decision.reason
