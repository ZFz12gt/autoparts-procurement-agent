"""混合路由：规则先判，拿不准才问模型。

旧的 test_hybrid_review.py 有 15 条用例守着这套逻辑。这里保留同样的几条底线：
确定的意图不花模型调用、模型判不准时保守进评审、超时不算失败。
"""

from __future__ import annotations

import asyncio

import pytest

from autoparts.agent.harness.config import (
    DEFAULT_CONFIG,
    HarnessConfig,
    ReviewPolicy,
    TaskType,
)
from autoparts.agent.harness.router import classify, route, route_async


def config(**review: object) -> HarnessConfig:
    from dataclasses import replace

    return replace(DEFAULT_CONFIG, review=replace(ReviewPolicy(), **review))  # type: ignore[arg-type]


def answering(word: str, calls: list[str] | None = None) -> object:
    async def _classify(prompt: str) -> str:
        if calls is not None:
            calls.append(prompt)
        return word

    return _classify


LONG_AMBIGUOUS = "这个件还能撑多久" * 8  # 没关键词、但超过 min_length（50）


def test_rules_still_decide_when_keywords_hit() -> None:
    calls: list[str] = []

    decision = asyncio.run(
        route_async("帮我下个采购单", config(strategy="hybrid"), answering("analysis", calls))
    )

    assert decision.task_type is TaskType.ORDER
    assert calls == []  # 意图明确就不花这次调用
    assert "命中" in decision.reason


def test_short_question_does_not_call_the_model() -> None:
    calls: list[str] = []

    asyncio.run(route_async("库存够吗", config(strategy="hybrid"), answering("x", calls)))

    assert calls == []


def test_ambiguous_long_question_is_classified_by_the_model() -> None:
    decision = asyncio.run(
        route_async(LONG_AMBIGUOUS, config(strategy="hybrid"), answering("analysis"))
    )

    assert decision.task_type is TaskType.ANALYSIS
    assert decision.should_review is True  # analysis 必审
    assert "模型判为" in decision.reason


def test_model_uncertainty_falls_back_to_review() -> None:
    """判不准时宁可多评审一次：猜错的代价是写操作没过审。"""
    decision = asyncio.run(
        route_async(LONG_AMBIGUOUS, config(strategy="hybrid"), answering("uncertain"))
    )

    assert decision.task_type is TaskType.DEFAULT
    assert decision.should_review is True
    assert "保守" in decision.reason


def test_rules_strategy_never_calls_the_model() -> None:
    calls: list[str] = []

    decision = asyncio.run(
        route_async(LONG_AMBIGUOUS, config(strategy="rules"), answering("analysis", calls))
    )

    assert calls == []
    assert decision.task_type is TaskType.DEFAULT


def test_classifier_timeout_is_treated_as_uncertain() -> None:
    async def slow(_prompt: str) -> str:
        await asyncio.sleep(5)
        return "analysis"

    assert asyncio.run(classify("问题", slow, deadline=0.05)) is None


def test_classifier_garbage_output_is_uncertain() -> None:
    assert asyncio.run(classify("问题", answering("我觉得像是分析类"))) is None
    assert asyncio.run(classify("问题", answering(""))) is None


def test_classifier_accepts_prefix_shapes() -> None:
    """模型常回「analysis。」或「ANALYSIS」：去掉标点、忽略大小写再匹配。"""
    for raw in ("analysis", "Analysis.", "ANALYSIS\n"):
        assert asyncio.run(classify("问题", answering(raw))) is TaskType.ANALYSIS


def test_no_classifier_keeps_pure_rules() -> None:
    decision = asyncio.run(route_async(LONG_AMBIGUOUS, config(strategy="hybrid"), None))

    assert decision == route(LONG_AMBIGUOUS, config(strategy="hybrid"))


@pytest.mark.parametrize("mode", ["always", "never"])
def test_explicit_modes_ignore_the_classifier(mode: str) -> None:
    calls: list[str] = []

    asyncio.run(
        route_async(LONG_AMBIGUOUS, config(mode=mode, strategy="hybrid"), answering("x", calls))
    )

    assert calls == []  # 「永远评审 / 不评审」是明确指令，问模型没有意义


# ---------------------------------------------------------------- trivial 放行与来源标记


def test_greeting_is_not_reviewed_even_when_long_enough() -> None:
    """寒暄没有可验收的事实，评审它只是白花一次模型调用。"""
    decision = route("你好，我是老张，很高兴认识你", config())

    assert decision.should_review is False


def test_business_keyword_triggers_review_even_when_short() -> None:
    """「查一下 A 供应商信用」只有八个字，但它是业务请求，必须评审。

    只看长度阈值时这类短问题会被跳过——而它们恰好是最容易给错答案的一类。
    """
    decision = route("查一下 A 供应商信用", config())

    assert decision.should_review is True


def test_action_keyword_in_default_task_still_triggers_review() -> None:
    """「把文件导出一下」落在 default 类型里，但它是动作词，同样要评审。"""
    decision = route("把文件导出一下", config())

    assert decision.task_type is TaskType.DEFAULT
    assert decision.should_review is True


def test_source_marks_where_the_decision_came_from() -> None:
    assert route("帮我下个采购单", config()).source == "rule"
    assert route("帮我下个采购单", config(mode="always")).source == "explicit"


def test_model_source_is_recorded_when_the_classifier_decides() -> None:
    decision = asyncio.run(
        route_async(LONG_AMBIGUOUS, config(strategy="hybrid"), answering("analysis"))
    )

    assert decision.source == "model"


def test_uncertain_classifier_marks_fallback() -> None:
    decision = asyncio.run(
        route_async(LONG_AMBIGUOUS, config(strategy="hybrid"), answering("不确定"))
    )

    assert decision.source == "fallback"
    assert decision.should_review is True


# ---------------------------------------------------------------- 多轮指代（对齐参考实现）


def test_follow_up_needs_the_previous_turn() -> None:
    """「第二家呢」单看什么都判不出来，有上文就必须回头看一眼。"""
    decision = route("第二家呢", config(), context="对比一下 A 和 B 两家供应商的报价")

    assert decision.should_review is True
    assert "指代" in decision.reason


def test_the_same_follow_up_without_context_is_skipped() -> None:
    """没有上文时它就是个短句：硬猜任务类型只会走错分支。"""
    assert route("第二家呢", config()).should_review is False


def test_short_follow_up_asks_the_classifier() -> None:
    calls: list[str] = []

    decision = asyncio.run(
        route_async(
            "第二家呢",
            config(strategy="hybrid"),
            answering("supplier", calls),
            context="A 和 B 两家供应商的报价对比",
        )
    )

    assert calls, "短追问本身说不清任务类型，这正是值得问模型的场景"
    assert decision.task_type is TaskType.SUPPLIER
    assert "A 和 B 两家供应商的报价对比" in calls[0]
    assert decision.should_review is True


# ---------------------------------------------------------------- 路由结论的一致性


def test_context_note_uses_the_route_decision_from_state() -> None:
    """注入给模型的「本轮任务类型」必须和流开始前那次路由一致。

    中间件自己拿单句重判会对追问判成 default——模型自以为在闲聊，实际正在评审。
    """
    from langchain_core.messages import HumanMessage

    from autoparts.agent.harness.middlewares import ContextInjectionMiddleware

    note = ContextInjectionMiddleware(DEFAULT_CONFIG).note(
        {
            "messages": [HumanMessage("第二家呢")],
            "route_decision": {
                "task_type": "supplier",
                "reason": "指代上文，需要评审",
                "source": "rule",
                "review": True,
            },
        }
    )

    assert "supplier" in note
    assert "指代上文" in note


def test_context_note_falls_back_to_rules_without_a_route_decision() -> None:
    """CLI 直接调图、单测里没有 route_decision 时仍然要有话说。"""
    from langchain_core.messages import HumanMessage

    from autoparts.agent.harness.middlewares import ContextInjectionMiddleware

    note = ContextInjectionMiddleware(DEFAULT_CONFIG).note(
        {"messages": [HumanMessage("帮我下个采购单")]}
    )

    assert "order" in note
