"""中间件的单测。

钩子是普通方法，所以直接喂 state 调用，不用起图——这样每个断言都能说清「输入什么、
期望什么」。图的整体行为（阶段事件出现在 SSE 里、预热真的省掉一轮工具调用）放在集成测试。
"""

from __future__ import annotations

from dataclasses import replace
from datetime import date
from typing import Any

import pytest
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage

from autoparts.agent.harness.config import DEFAULT_CONFIG, HarnessConfig, ReviewPolicy
from autoparts.agent.harness.middlewares import (
    ContextInjectionMiddleware,
    HarnessPhaseMiddleware,
    WarmMemoryMiddleware,
    build_middlewares,
    warm_memory_from_tool,
)
from autoparts.agent.harness.phases import Phase
from autoparts.shared.errors import InfrastructureError

TODAY = date(2026, 6, 1)


def state_of(*messages: Any, **extra: Any) -> dict[str, Any]:
    return {"messages": list(messages), **extra}


# ---------------------------------------------------------------- 阶段


def phase_middleware(config: HarnessConfig = DEFAULT_CONFIG) -> HarnessPhaseMiddleware:
    return HarnessPhaseMiddleware(config, today=lambda: TODAY)


def test_turn_starts_in_planning() -> None:
    update = phase_middleware().before_agent(state_of(HumanMessage("查库存")), None)

    assert update == {"phase": "planning", "phase_label": "规划中"}


def test_planning_then_executing_then_result() -> None:
    mw = phase_middleware()
    state = state_of(HumanMessage("查库存"))

    state.update(mw.before_agent(state, None) or {})
    state.update(mw.before_model(state, None) or {})
    assert state["phase"] == "executing"

    state["messages"].append(AIMessage(content="有 3 条低库存"))
    state.update(mw.after_model(state, None) or {})
    assert state["phase"] == "result"  # 单点查询不评审，直接出结果

    assert mw.after_agent(state, None) is None  # 已经是终态：不重复发事件


def test_reviewed_task_goes_through_reviewing() -> None:
    """写操作/分析类要先进入审查，再出结果。"""
    mw = phase_middleware()
    state = state_of(HumanMessage("帮我分析一下低库存"))
    state.update(mw.before_agent(state, None) or {})
    state.update(mw.before_model(state, None) or {})
    state["messages"].append(AIMessage(content="库存偏低"))
    update = mw.after_model(state, None)

    assert update == {"phase": "reviewing", "phase_label": "审查中"}


def test_pending_tool_calls_keep_the_phase_in_executing() -> None:
    """模型刚要调工具，回合还没结束：不能提前进入审查/结果。"""
    mw = phase_middleware()
    state = state_of(
        HumanMessage("查库存"),
        AIMessage(
            content="",
            tool_calls=[{"name": "inventory_warning", "args": {}, "id": "c1", "type": "tool_call"}],
        ),
    )
    state.update(mw.before_agent(state, None) or {})
    state.update(mw.before_model(state, None) or {})

    assert mw.after_model(state, None) is None


def test_same_phase_is_not_re_emitted() -> None:
    """一次回合里模型可能被调多轮：阶段没变就不该再发一帧。"""
    mw = phase_middleware()
    state = state_of(HumanMessage("查库存"), phase="executing")

    assert mw.before_model(state, None) is None


def test_illegal_transition_is_skipped_not_raised() -> None:
    """阶段只是可观测性：脏 state 不该让用户的提问 500。"""
    mw = phase_middleware()
    state = state_of(HumanMessage("查库存"), phase="result")

    assert mw.before_model(state, None) is None
    assert mw.after_agent(state, None) is None


def test_unknown_phase_value_in_state_is_ignored() -> None:
    mw = phase_middleware()
    state = state_of(HumanMessage("查库存"), phase="做梦")

    assert mw.before_agent(state, None) == {"phase": "planning", "phase_label": "规划中"}


def test_phase_label_comes_from_config() -> None:
    config = replace(DEFAULT_CONFIG, labels={**DEFAULT_CONFIG.labels, Phase.PLANNING: "规划"})

    update = HarnessPhaseMiddleware(config).before_agent(state_of(HumanMessage("hi")), None)

    assert update is not None
    assert update["phase_label"] == "规划"


# ---------------------------------------------------------------- 上下文注入


def test_context_note_carries_today_and_task_type() -> None:
    mw = ContextInjectionMiddleware(DEFAULT_CONFIG, today=lambda: TODAY)

    update = mw.before_agent(state_of(HumanMessage("帮我分析低库存")), None)

    assert update is not None
    note = update["messages"][0]
    assert isinstance(note, SystemMessage)
    assert "2026-06-01" in note.content
    assert "analysis" in note.content


def test_context_note_is_injected_only_once() -> None:
    mw = ContextInjectionMiddleware(DEFAULT_CONFIG, today=lambda: TODAY)
    first = mw.before_agent(state_of(HumanMessage("查库存")), None)
    assert first is not None

    state = state_of(HumanMessage("查库存"), *first["messages"])
    assert mw.before_agent(state, None) is None


def test_context_note_without_user_message_still_works() -> None:
    mw = ContextInjectionMiddleware(DEFAULT_CONFIG, today=lambda: TODAY)

    update = mw.before_agent(state_of(), None)

    assert update is not None
    assert "default" in update["messages"][0].content


# ---------------------------------------------------------------- 记忆预热


async def test_warm_memory_injects_fetched_facts() -> None:
    async def provider() -> str:
        return "当前 3 条低于安全库存，合计缺口 12 件。"

    mw = WarmMemoryMiddleware(provider)

    update = await mw.abefore_agent(state_of(HumanMessage("要补什么")), None)

    assert update is not None
    assert "缺口 12 件" in update["messages"][0].content


async def test_warm_memory_empty_result_injects_nothing() -> None:
    async def provider() -> str:
        return "   "

    assert await WarmMemoryMiddleware(provider).abefore_agent(state_of(), None) is None


@pytest.mark.parametrize(
    "boom", [InfrastructureError("ERP 挂了", hint="稍后重试"), RuntimeError("socket closed")]
)
async def test_warm_memory_failure_is_swallowed(boom: Exception) -> None:
    """预热是优化，不是前置条件：失败就当没有这块上下文。"""
    async def provider() -> str:
        raise boom

    assert await WarmMemoryMiddleware(provider).abefore_agent(state_of(), None) is None


async def test_warm_memory_is_not_injected_twice() -> None:
    calls = 0

    async def provider() -> str:
        nonlocal calls
        calls += 1
        return "缺口 12 件"

    mw = WarmMemoryMiddleware(provider)
    first = await mw.abefore_agent(state_of(HumanMessage("hi")), None)
    assert first is not None
    second = await mw.abefore_agent(state_of(*first["messages"]), None)

    assert second is None
    assert calls == 1


async def test_warm_memory_from_a_failing_tool_payload() -> None:
    class Tool:
        name = "inventory_warning"

        async def ainvoke(self, args: Any, **kwargs: Any) -> str:
            return '{"ok": false, "data": null}'

    provider = warm_memory_from_tool(Tool())  # type: ignore[arg-type]
    assert provider is not None

    assert await WarmMemoryMiddleware(provider).abefore_agent(state_of(), None) is None


async def test_warm_memory_from_a_real_payload() -> None:
    class Tool:
        name = "inventory_warning"

        async def ainvoke(self, args: Any, **kwargs: Any) -> str:
            return '{"ok": true, "data": {"total": 3, "totalShortage": 12}}'

    provider = warm_memory_from_tool(Tool())  # type: ignore[arg-type]
    assert provider is not None
    text = await provider()

    assert "3 条" in text
    assert "12 件" in text


def test_no_tool_means_no_warm_memory() -> None:
    """降级模式（工具没连上）不该尝试预热。"""
    assert warm_memory_from_tool(None) is None


# ---------------------------------------------------------------- 装配顺序


def test_middleware_order() -> None:
    """上下文 → 预热 → 阶段 → 审批 → 异常兜底。模型第一眼要看到日期，阶段要最后观察
    最终状态，审批最贴近工具（它要包住工具执行本身），异常兜底再包一层。"""
    async def provider() -> str:
        return "事实"

    middlewares = build_middlewares(DEFAULT_CONFIG, warm_memory=provider)

    assert [type(middleware).__name__ for middleware in middlewares] == [
        "ContextInjectionMiddleware",
        "WarmMemoryMiddleware",
        "HarnessPhaseMiddleware",
        "ApprovalMiddleware",
        "ToolErrorMiddleware",
    ]


def test_warm_memory_is_optional() -> None:
    middlewares = build_middlewares(DEFAULT_CONFIG)

    assert [type(middleware).__name__ for middleware in middlewares] == [
        "ContextInjectionMiddleware",
        "HarnessPhaseMiddleware",
        "ApprovalMiddleware",
        "ToolErrorMiddleware",
    ]


def test_review_mode_never_still_builds_phases() -> None:
    """关掉评审只影响评审，不影响阶段：进度条照样要有。"""
    config = replace(DEFAULT_CONFIG, review=ReviewPolicy(mode="never"))

    assert len(build_middlewares(config)) == 4


def test_rule_decision_skips_non_text_messages() -> None:
    """历史里可能有内容块格式的消息（非字符串）：跳过它继续找真正的提问。"""
    mw = ContextInjectionMiddleware(DEFAULT_CONFIG, today=lambda: TODAY)
    state = state_of(
        HumanMessage(content=[{"type": "text", "text": "旧消息"}]),
        HumanMessage("帮我分析低库存"),
    )

    update = mw.before_agent(state, None)

    assert update is not None
    assert "analysis" in update["messages"][0].content


def test_after_model_without_any_ai_message_still_finishes() -> None:
    """只有用户消息（模型还没回）：不算「还有工具要调」，直接进结果。"""
    mw = phase_middleware()
    state = state_of(HumanMessage("查库存"), phase="executing")

    update = mw.after_model(state, None)

    assert update is not None
    assert update["phase_label"] == "已完成"


def test_approval_can_be_turned_off_for_embedded_use() -> None:
    """嵌进别的系统（自己做审批）时可以关掉：这是显式开关，不是默认。"""
    middlewares = build_middlewares(DEFAULT_CONFIG, approval=False)

    assert [type(middleware).__name__ for middleware in middlewares] == [
        "ContextInjectionMiddleware",
        "HarnessPhaseMiddleware",
        "ToolErrorMiddleware",
    ]
