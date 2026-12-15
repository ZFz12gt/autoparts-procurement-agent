"""评审门的核心守卫：规则先判、模型档只看结论、评审自己坏了永远放行。"""

from __future__ import annotations

import asyncio
from dataclasses import replace
from typing import Any

from autoparts.agent.harness.config import DEFAULT_CONFIG, HarnessConfig, ReviewPolicy, TaskType
from autoparts.agent.harness.review_gate import ReviewGate, ReviewOutcome, Verdict
from autoparts.shared.errors import BusinessError


class FakeGrader:
    def __init__(self, content: Any = '{"verdict": "satisfied", "reason": "ok"}') -> None:
        self.content = content
        self.calls: list[Any] = []

    async def ainvoke(self, input: Any, **kwargs: Any) -> Any:
        self.calls.append(input)
        return type("R", (), {"content": self.content})()


class SlowGrader(FakeGrader):
    async def ainvoke(self, input: Any, **kwargs: Any) -> Any:
        self.calls.append(input)
        await asyncio.sleep(1)
        return type("R", (), {"content": self.content})()


class BoomGrader(FakeGrader):
    async def ainvoke(self, input: Any, **kwargs: Any) -> Any:
        raise RuntimeError("上游模型 502")


class AppErrorGrader(FakeGrader):
    async def ainvoke(self, input: Any, **kwargs: Any) -> Any:
        raise BusinessError("评审额度用尽", hint="稍后再试")


def config_with(**review: Any) -> HarnessConfig:
    return replace(DEFAULT_CONFIG, review=replace(ReviewPolicy(), **review))


GOOD_ANSWER = "当前有 3 条低于安全库存，合计缺口 12 件。"


async def test_rules_catch_obvious_problems_and_never_call_the_model() -> None:
    cases = [
        ("查库存", "", "回答为空"),
        ("查库存", "好的", "过短"),
        ("查一下库存还有多少", "库存看起来很充足", "没有任何数据"),
        ("统计这个月的采购金额", "本月采购额整体表现正常，没有异常波动", "没有任何数据"),
    ]
    for question, answer, expected in cases:
        outcome = await ReviewGate(config_with(strategy="rules")).evaluate(
            question=question, answer=answer
        )
        assert outcome.verdict is Verdict.NEEDS_REVISION
        assert expected in outcome.reason
        assert outcome.by == "rules"

    grader = FakeGrader()
    gate = ReviewGate(config_with(strategy="rules"), grader=grader)
    passed = await gate.evaluate(question="查一下低库存", answer=GOOD_ANSWER)
    assert passed.verdict is Verdict.SATISFIED and passed.passed is True
    assert grader.calls == []


async def test_hybrid_defers_to_the_model_with_composed_rubric() -> None:
    grader = FakeGrader(
        '好的，结论如下：\n{"verdict": "needs_revision", "reason": "没有说明数据来源"}\n'
    )
    gate = ReviewGate(config_with(strategy="hybrid"), grader=grader)

    outcome = await gate.evaluate(
        question="给我分析一下采购趋势", answer=GOOD_ANSWER, task_type=TaskType.ANALYSIS
    )

    assert outcome.verdict is Verdict.NEEDS_REVISION
    assert outcome.reason == "没有说明数据来源"
    assert outcome.by == "model" and outcome.latency_ms >= 0
    assert len(grader.calls) == 1
    prompt = str(grader.calls[0][-1].content)
    assert "验收标准" in prompt and "对数据做了清洗与汇总" in prompt and GOOD_ANSWER in prompt


async def test_hybrid_rules_win_without_asking_the_model() -> None:
    grader = FakeGrader()
    gate = ReviewGate(config_with(strategy="hybrid"), grader=grader)

    outcome = await gate.evaluate(question="查库存", answer="")

    assert outcome.verdict is Verdict.NEEDS_REVISION
    assert grader.calls == []


async def test_caller_rubric_replaces_composed_standard_and_is_marked_explicit() -> None:
    grader = FakeGrader()
    gate = ReviewGate(config_with(strategy="hybrid"), grader=grader)

    outcome = await gate.evaluate(
        question="给我分析一下采购趋势",
        answer=GOOD_ANSWER,
        task_type=TaskType.ANALYSIS,
        rubric="1. 必须给出同比数字",
    )

    prompt = str(grader.calls[0][-1].content)
    assert "1. 必须给出同比数字" in prompt
    assert "对数据做了清洗与汇总" not in prompt
    assert outcome.by == "explicit" and outcome.verdict is Verdict.SATISFIED


async def test_local_rules_run_before_the_caller_rubric() -> None:
    grader = FakeGrader()
    gate = ReviewGate(config_with(strategy="hybrid"), grader=grader)

    outcome = await gate.evaluate(question="查库存", answer="", rubric="1. 有出处")

    assert outcome.verdict is Verdict.NEEDS_REVISION
    assert grader.calls == []


async def test_grader_failures_degrade_to_pass() -> None:
    degraded = [
        (config_with(strategy="hybrid", timeout_seconds=0.01), SlowGrader(), "超时"),
        (config_with(strategy="hybrid"), BoomGrader(), "502"),
        (config_with(strategy="hybrid"), AppErrorGrader(), "额度用尽"),
        (config_with(strategy="hybrid"), FakeGrader("我看这个回答挺好"), ""),
        (config_with(strategy="hybrid"), FakeGrader('{"verdict": "maybe"}'), ""),
        (config_with(strategy="hybrid"), FakeGrader("{verdict: pass}"), "不是合法 JSON"),
        (config_with(strategy="hybrid"), FakeGrader([{"type": "text", "text": "no json"}]), ""),
    ]
    for cfg, grader, reason_part in degraded:
        outcome = await ReviewGate(cfg, grader=grader).evaluate(
            question="查库存", answer=GOOD_ANSWER
        )
        assert outcome.verdict is Verdict.GRADER_ERROR
        assert outcome.passed is True
        assert reason_part in outcome.reason


async def test_failed_is_terminal_and_legacy_words_are_understood() -> None:
    gate = ReviewGate(
        config_with(strategy="hybrid"),
        grader=FakeGrader('{"verdict": "failed", "reason": "答的不是这个问题"}'),
    )
    outcome = await gate.evaluate(question="查库存", answer=GOOD_ANSWER)
    assert outcome.verdict is Verdict.FAILED and outcome.passed is True

    legacy = ReviewGate(config_with(strategy="hybrid"), grader=FakeGrader('{"verdict": "pass"}'))
    assert (await legacy.evaluate(question="查库存", answer=GOOD_ANSWER)).verdict is (
        Verdict.SATISFIED
    )
    revise = ReviewGate(
        config_with(strategy="hybrid"),
        grader=FakeGrader('{"verdict": "revise", "reason": "缺号"}'),
    )
    assert (await revise.evaluate(question="查库存", answer=GOOD_ANSWER)).verdict is (
        Verdict.NEEDS_REVISION
    )


async def test_no_review_model_or_never_mode_stays_safe() -> None:
    never = ReviewGate(config_with(mode="never"), grader=FakeGrader())
    assert await never.evaluate(question="下单", answer="") == ReviewOutcome(
        Verdict.SATISFIED, "评审已关闭", by="policy"
    )

    no_grader = ReviewGate(config_with(strategy="hybrid"))
    fallback = await no_grader.evaluate(question="查库存", answer=GOOD_ANSWER)
    assert fallback.verdict is Verdict.SATISFIED and fallback.by == "rules"

    explicit = await no_grader.evaluate(question="查库存", answer=GOOD_ANSWER, rubric="1. 有出处")
    assert explicit.verdict is Verdict.SATISFIED and "未执行" in explicit.reason
