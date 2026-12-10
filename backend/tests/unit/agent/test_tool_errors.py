"""工具异常兜底：失败要变成「模型能读懂的回复」，不是一帧 error。"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from typing import Any, cast

import pytest
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from autoparts.agent.harness.tool_errors import ToolErrorMiddleware
from autoparts.agent.runtime import build_agent
from autoparts.shared.errors import BusinessError, ParamError
from fakes import ScriptedChatModel

REQUEST = cast(Any, SimpleNamespace(tool_call={"name": "boom", "id": "c1", "args": {}}))


async def ok_handler(_request: Any) -> str:
    return "fine"


def failing(exc: BaseException) -> Any:
    async def _handler(_request: Any) -> str:
        raise exc

    return _handler


async def test_success_passes_through() -> None:
    result = await ToolErrorMiddleware().awrap_tool_call(REQUEST, ok_handler)

    assert result == "fine"


async def test_param_error_becomes_a_param_envelope() -> None:
    middleware = ToolErrorMiddleware()
    handler = failing(ParamError("格式不对", hint="换成 markdown"))

    message = await middleware.awrap_tool_call(REQUEST, handler)

    assert isinstance(message, ToolMessage)
    assert message.status == "error"
    assert message.tool_call_id == "c1"
    payload = json.loads(str(message.content))
    assert payload["ok"] is False
    assert payload["error_type"] == "param"
    assert payload["hint"] == "换成 markdown"


async def test_business_error_keeps_its_message() -> None:
    handler = failing(BusinessError("订单已锁定", hint="先解冻"))

    message = await ToolErrorMiddleware().awrap_tool_call(REQUEST, handler)

    payload = json.loads(str(cast(ToolMessage, message).content))
    assert payload["error_type"] == "business"
    assert "锁定" in payload["message"]


async def test_unexpected_exception_is_system_level_without_traceback() -> None:
    handler = failing(RuntimeError("connection reset by peer"))

    message = await ToolErrorMiddleware().awrap_tool_call(REQUEST, handler)

    payload = json.loads(str(cast(ToolMessage, message).content))
    assert payload["error_type"] == "system"
    assert "Traceback" not in str(message.content)


def test_sync_path_behaves_the_same() -> None:
    def handler(_request: Any) -> str:
        raise ParamError("同步也要兜住")

    message = ToolErrorMiddleware().wrap_tool_call(REQUEST, handler)

    assert isinstance(message, ToolMessage)
    assert json.loads(str(message.content))["error_type"] == "param"


def test_sync_path_also_handles_unexpected_crashes() -> None:
    def handler(_request: Any) -> str:
        raise RuntimeError("socket closed")

    message = ToolErrorMiddleware().wrap_tool_call(REQUEST, handler)

    payload = json.loads(str(cast(ToolMessage, message).content))
    assert payload["error_type"] == "system"
    assert "Traceback" not in str(payload)


# ---------------------------------------------------------------- 在真图里


def boom_model() -> ScriptedChatModel:
    return ScriptedChatModel(
        responses=[
            AIMessage(
                content="",
                tool_calls=[{"name": "boom", "args": {}, "id": "c1", "type": "tool_call"}],
            ),
            AIMessage(content="参数不对，我换个格式重来。"),
        ]
    )


@pytest.fixture
def failing_tool() -> Any:
    from langchain_core.tools import tool

    @tool("boom")
    def boom() -> str:
        """总是失败的工具。"""
        raise ParamError("不支持的格式", hint="可选 markdown/csv")

    return boom


async def test_agent_survives_a_failing_tool(failing_tool: Any) -> None:
    """这是被真 bug 逼出来的：一次工具失败曾让整条 SSE 流直接变成 error 帧。"""
    runtime = build_agent(
        [failing_tool],
        model=boom_model(),
        prompt="测试",
        middlewares=[ToolErrorMiddleware()],
    )

    state = await runtime.graph.ainvoke({"messages": [HumanMessage("导出 PDF")]})

    tool_messages = [m for m in state["messages"] if isinstance(m, ToolMessage)]
    assert len(tool_messages) == 1
    assert tool_messages[0].status == "error"
    assert json.loads(str(tool_messages[0].content))["hint"] == "可选 markdown/csv"
    # 模型看到了失败信封，继续给出了回答——回合没死
    assert state["messages"][-1].content == "参数不对，我换个格式重来。"


async def test_cancellation_is_not_swallowed(failing_tool: Any) -> None:
    """CancelledError 是控制流，不能被兜成一条消息，否则中断就恢复不了。"""

    async def cancelling(_request: Any) -> str:
        raise asyncio.CancelledError

    with pytest.raises(asyncio.CancelledError):
        await ToolErrorMiddleware().awrap_tool_call(REQUEST, cancelling)


# ---------------------------------------------------------------- 失败收集


def test_failures_are_tracked_per_scope() -> None:
    """前端要看到红色的工具卡片：被兜住的失败必须能被路由层补一帧 tool_end。"""
    from autoparts.agent.harness.tool_errors import (
        collected_failures,
        track_failures,
    )

    with track_failures() as bucket:
        assert collected_failures() == []
        asyncio.run(
            ToolErrorMiddleware().awrap_tool_call(REQUEST, failing(ParamError("坏了")))
        )
        assert len(bucket) == 1
        name, preview = bucket[0]
        assert name == "boom"
        assert json.loads(preview)["ok"] is False

    assert collected_failures() == []  # 退出后干净，不泄漏到下一个请求
