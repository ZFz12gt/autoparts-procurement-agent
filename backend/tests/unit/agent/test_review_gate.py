"""评审门的测试。

三档判定（通过/打回/超时）都要覆盖，而且每档都要看**调用了几次模型**：
「规则能判就不调模型」是这个设计的成本保证，光断言返回值会漏掉它。
"""

from __future__ import annotations

import asyncio
from dataclasses import replace
from typing import Any

import pytest

from autoparts.agent.harness.config import DEFAULT_CONFIG, HarnessConfig, ReviewPolicy, TaskType
from autoparts.agent.harness.review_gate import ReviewGate, ReviewOutcome, Verdict
from autoparts.shared.errors import BusinessError


class FakeGrader:
    """记录调用次数与收到的消息，按需返回固定文本。"""

    def __init__(self, content: str = '{"verdict": "pass", "reason": "ok"}') -> None:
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
        self.calls.append(input)
        raise RuntimeError("上游模型 502")


class AppErrorGrader(FakeGrader):
    async def ainvoke(self, input: Any, **kwargs: Any) -> Any:
        self.calls.append(input)
        raise BusinessError("评审额度用尽", hint="稍后再试")


def config_with(**review: Any) -> HarnessConfig:
    return replace(DEFAULT_CONFIG, review=replace(ReviewPolicy(), **review))


GOOD_ANSWER = "当前有 3 条低于安全库存，合计缺口 12 件。"


# ---------------------------------------------------------------- 规则档


@pytest.mark.parametrize(
    ("question", "answer", "expected"),
    [
        ("查库存", "", "回答为空"),
        ("查库存", "好的", "过短"),
        ("查一下库存还有多少", "库存看起来很充足", "没有任何数据"),
        ("统计这个月的采购金额", "本月采购额整体表现正常，没有异常波动", "没有任何数据"),
    ],
)
async def test_rules_catch_obvious_problems(
    question: str, answer: str, expected: str
) -> None:
    gate = ReviewGate(config_with(strategy="rules"))

    outcome = await gate.evaluate(question=question, answer=answer)

    assert outcome.verdict is Verdict.REVISE
    assert expected in outcome.reason
    assert outcome.by == "rules"


async def test_rules_pass_a_reasonable_answer() -> None:
    gate = ReviewGate(config_with(strategy="rules"))

    outcome = await gate.evaluate(question="查一下低库存", answer=GOOD_ANSWER)

    assert outcome.verdict is Verdict.PASS
    assert outcome.passed is True


async def test_rules_mode_never_calls_the_model() -> None:
    """rules 策略的全部意义就是省钱：一次模型调用都不该发生。"""
    grader = FakeGrader()
    gate = ReviewGate(config_with(strategy="rules"), grader=grader)

    await gate.evaluate(question="查库存", answer=GOOD_ANSWER)

    assert grader.calls == []


# ---------------------------------------------------------------- 模型档


async def test_hybrid_defers_to_the_model_when_rules_are_silent() -> None:
    grader = FakeGrader('{"verdict": "revise", "reason": "没有说明数据来源"}')
    gate = ReviewGate(config_with(strategy="hybrid"), grader=grader)

    outcome = await gate.evaluate(question="查一下低库存", answer=GOOD_ANSWER)

    assert outcome.verdict is Verdict.REVISE
    assert outcome.reason == "没有说明数据来源"
    assert outcome.by == "model"
    assert len(grader.calls) == 1


async def test_hybrid_rules_win_without_asking_the_model() -> None:
    """规则已经确定错的情况不再花钱问模型。"""
    grader = FakeGrader()
    gate = ReviewGate(config_with(strategy="hybrid"), grader=grader)

    outcome = await gate.evaluate(question="查库存", answer="")

    assert outcome.verdict is Verdict.REVISE
    assert grader.calls == []


async def test_rubric_and_answer_are_sent_to_the_grader() -> None:
    grader = FakeGrader()
    gate = ReviewGate(config_with(strategy="hybrid"), grader=grader)

    await gate.evaluate(
        question="给我分析一下采购趋势", answer=GOOD_ANSWER, task_type=TaskType.ANALYSIS
    )

    prompt = str(grader.calls[0][-1].content)
    assert "验收标准" in prompt
    assert "对数据做了清洗与汇总" in prompt  # analysis 的 rubric
    assert GOOD_ANSWER in prompt


# ---------------------------------------------------------------- 降级档


async def test_timeout_degrades_to_pass() -> None:
    """评审超时放行：评审是附加保障，不该变成新的故障源。"""
    gate = ReviewGate(config_with(strategy="hybrid", timeout_seconds=0.01), grader=SlowGrader())

    outcome = await gate.evaluate(question="查库存", answer=GOOD_ANSWER)

    assert outcome.verdict is Verdict.TIMEOUT
    assert outcome.passed is True
    assert "超时" in outcome.reason


async def test_grader_crash_degrades_to_pass() -> None:
    gate = ReviewGate(config_with(strategy="hybrid"), grader=BoomGrader())

    outcome = await gate.evaluate(question="查库存", answer=GOOD_ANSWER)

    assert outcome.verdict is Verdict.TIMEOUT
    assert outcome.passed is True
    assert "502" in outcome.reason


async def test_our_own_error_in_grader_degrades_without_message_dump() -> None:
    gate = ReviewGate(config_with(strategy="hybrid"), grader=AppErrorGrader())

    outcome = await gate.evaluate(question="查库存", answer=GOOD_ANSWER)

    assert outcome.verdict is Verdict.TIMEOUT
    assert "额度用尽" in outcome.reason


@pytest.mark.parametrize("content", ["我看这个回答挺好", '{"verdict": "maybe"}', "{}"])
async def test_unparseable_grader_output_degrades_to_pass(content: str) -> None:
    """看不懂就放行：解析失败时惩罚用户是最糟糕的默认值。"""
    gate = ReviewGate(config_with(strategy="hybrid"), grader=FakeGrader(content))

    outcome = await gate.evaluate(question="查库存", answer=GOOD_ANSWER)

    assert outcome.verdict is Verdict.TIMEOUT
    assert outcome.passed is True


async def test_grader_json_may_be_wrapped_in_prose() -> None:
    grader = FakeGrader('好的，结论如下：\n{"verdict": "revise", "reason": "缺订单号"}\n')
    gate = ReviewGate(config_with(strategy="hybrid"), grader=grader)

    outcome = await gate.evaluate(question="下单", answer=GOOD_ANSWER)

    assert outcome.verdict is Verdict.REVISE
    assert outcome.reason == "缺订单号"


async def test_mode_never_skips_everything() -> None:
    grader = FakeGrader()
    gate = ReviewGate(config_with(mode="never"), grader=grader)

    outcome = await gate.evaluate(question="下单", answer="")

    assert outcome == ReviewOutcome(Verdict.PASS, "评审已关闭", by="policy")
    assert grader.calls == []


async def test_hybrid_without_grader_falls_back_to_rules() -> None:
    """没注入模型（例如评审模型配置缺失）时不能炸，退回规则档。"""
    gate = ReviewGate(config_with(strategy="hybrid"))

    outcome = await gate.evaluate(question="查库存", answer=GOOD_ANSWER)

    assert outcome.verdict is Verdict.PASS
    assert outcome.by == "rules"


async def test_latency_is_recorded() -> None:
    gate = ReviewGate(config_with(strategy="hybrid"), grader=FakeGrader())

    outcome = await gate.evaluate(question="查库存", answer=GOOD_ANSWER)

    assert outcome.latency_ms >= 0
    assert outcome.by == "model"


async def test_grader_returning_block_content_is_stringified() -> None:
    """有的模型把内容包成块列表：转成字符串再找 JSON，不要直接崩。"""
    grader = FakeGrader([{"type": "text", "text": "no json here"}])
    gate = ReviewGate(config_with(strategy="hybrid"), grader=grader)

    outcome = await gate.evaluate(question="查库存", answer=GOOD_ANSWER)

    assert outcome.verdict is Verdict.TIMEOUT


async def test_malformed_json_object_degrades() -> None:
    """有花括号但不是合法 JSON（少引号）也要放行，而不是抛异常。"""
    gate = ReviewGate(config_with(strategy="hybrid"), grader=FakeGrader("{verdict: pass}"))

    outcome = await gate.evaluate(question="查库存", answer=GOOD_ANSWER)

    assert outcome.verdict is Verdict.TIMEOUT
    assert "不是合法 JSON" in outcome.reason
