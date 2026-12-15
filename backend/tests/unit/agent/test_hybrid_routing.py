"""混合路由：规则先判，拿不准才问模型。

只守四条底线：明确的意图不花模型调用、模型判不准时保守进评审、
超时/胡说都不算失败、追问要带上文。其余分支组合不再逐个铺用例。
"""

from __future__ import annotations

import asyncio
from dataclasses import replace

from autoparts.agent.harness.config import (
    DEFAULT_CONFIG,
    HarnessConfig,
    ReviewPolicy,
    TaskType,
)
from autoparts.agent.harness.router import classify, route, route_async


def config(**review: object) -> HarnessConfig:
    return replace(DEFAULT_CONFIG, review=replace(ReviewPolicy(), **review))  # type: ignore[arg-type]


def answering(word: str, calls: list[str] | None = None) -> object:
    async def _classify(prompt: str) -> str:
        if calls is not None:
            calls.append(prompt)
        return word

    return _classify


LONG_AMBIGUOUS = "这个件还能撑多久" * 8  # 没关键词、但超过 min_length（50）


def test_rules_decide_obvious_intents_without_calling_the_model() -> None:
    calls: list[str] = []
    order = asyncio.run(
        route_async("帮我下个采购单", config(strategy="hybrid"), answering("analysis", calls))
    )
    assert order.task_type is TaskType.ORDER
    assert calls == []
    assert "命中" in order.reason

    assert route("你好，我是老张，很高兴认识你", config()).should_review is False
    assert route("查一下 A 供应商信用", config()).should_review is True
    action = route("把文件导出一下", config())
    assert action.task_type is TaskType.DEFAULT and action.should_review is True


async def test_ambiguous_long_question_asks_the_classifier() -> None:
    analysis = await route_async(LONG_AMBIGUOUS, config(strategy="hybrid"), answering("analysis"))
    assert analysis.task_type is TaskType.ANALYSIS
    assert analysis.should_review is True
    assert analysis.source == "model"
    assert "模型判为" in analysis.reason

    assert await classify("问题", answering("Analysis.")) is TaskType.ANALYSIS
    assert await classify("问题", answering("我觉得像是分析类")) is None

    async def slow(_prompt: str) -> str:
        await asyncio.sleep(1)
        return "analysis"

    assert await classify("问题", slow, deadline=0.01) is None

    uncertain = await route_async(LONG_AMBIGUOUS, config(strategy="hybrid"), answering("uncertain"))
    assert uncertain.task_type is TaskType.DEFAULT
    assert uncertain.should_review is True
    assert uncertain.source == "fallback"


async def test_rules_only_strategy_and_explicit_modes_never_call_the_model() -> None:
    calls: list[str] = []
    decision = await route_async(
        LONG_AMBIGUOUS, config(strategy="rules"), answering("analysis", calls)
    )
    assert calls == [] and decision.task_type is TaskType.DEFAULT

    for mode in ("always", "never"):
        calls.clear()
        explicit = await route_async(
            LONG_AMBIGUOUS, config(strategy="hybrid", mode=mode), answering("x", calls)
        )
        assert calls == []
        assert explicit.source == "explicit"

    assert await route_async(LONG_AMBIGUOUS, config(strategy="hybrid"), None) == route(
        LONG_AMBIGUOUS, config(strategy="hybrid")
    )


async def test_follow_up_uses_context_for_review_and_classification() -> None:
    context = "对比一下 A 和 B 两家供应商的报价"
    decision = route("第二家呢", config(), context=context)
    assert decision.should_review is True and "指代" in decision.reason
    assert route("第二家呢", config()).should_review is False

    calls: list[str] = []
    asked = await route_async(
        "第二家呢", config(strategy="hybrid"), answering("supplier", calls), context=context
    )
    assert calls and context in calls[0]
    assert asked.task_type is TaskType.SUPPLIER and asked.should_review is True


def test_context_note_uses_route_decision_or_falls_back_to_rules() -> None:
    from langchain_core.messages import HumanMessage

    from autoparts.agent.harness.middlewares import ContextInjectionMiddleware

    middleware = ContextInjectionMiddleware(DEFAULT_CONFIG)
    note = middleware.note(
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
    assert "supplier" in note and "指代上文" in note

    fallback = middleware.note({"messages": [HumanMessage("帮我下个采购单")]})
    assert "order" in fallback
