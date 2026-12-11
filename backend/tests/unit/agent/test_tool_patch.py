"""悬空 tool_call 的补洞。

为什么值得单独测：这条路径平时**永远不执行**（拒绝/超限/异常都已经写了 ToolMessage），
所以它坏了也没人会发现——直到某天历史里真缺了一条工具结果，请求被 400 拒掉，
而错误信息里根本看不出是哪一轮漏的。
"""

from __future__ import annotations

import asyncio
import json

from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langgraph.checkpoint.memory import InMemorySaver
from tests.fakes import ScriptedChatModel

from autoparts.agent.harness.config import DEFAULT_CONFIG
from autoparts.agent.harness.middlewares import build_middlewares
from autoparts.agent.harness.tool_patch import (
    PatchToolCallsMiddleware,
    patch_dangling_tool_calls,
)
from autoparts.agent.runtime import build_agent


def dangling(call_id: str = "call-1", name: str = "inventory_query") -> AIMessage:
    """AI 说要调工具，但后面没有结果——这就是会让下一次请求 400 的形态。"""
    return AIMessage(
        content="",
        tool_calls=[{"name": name, "args": {}, "id": call_id, "type": "tool_call"}],
    )


def answered(call_id: str = "call-1", name: str = "inventory_query") -> ToolMessage:
    return ToolMessage(content='{"ok":true}', tool_call_id=call_id, name=name)


# ---------------------------------------------------------------- 纯函数


def test_repairs_a_dangling_call() -> None:
    messages = [HumanMessage(content="查库存"), dangling(), AIMessage(content="好的")]

    repaired = patch_dangling_tool_calls(messages)

    assert repaired is not None
    assert [type(item).__name__ for item in repaired] == [
        "HumanMessage",
        "AIMessage",
        "ToolMessage",
        "AIMessage",
    ]
    filler = repaired[2]
    assert isinstance(filler, ToolMessage)
    assert filler.tool_call_id == "call-1"
    assert filler.status == "error"


def test_repair_content_is_a_failure_envelope_with_a_hint() -> None:
    """补出来的结果要和「用户拒绝」同形，模型才知道该向用户解释而不是重试。"""
    repaired = patch_dangling_tool_calls([dangling()])
    assert repaired is not None
    filler = repaired[1]
    assert isinstance(filler, ToolMessage)
    payload = json.loads(str(filler.content))
    assert payload["ok"] is False
    assert payload["hint"]
    assert "inventory_query" in payload["message"]


def test_a_healthy_history_is_untouched() -> None:
    """正常回合里它必须一次都不触发：返回 None，调用方连状态都不用写。"""
    healthy = [HumanMessage(content="查库存"), dangling(), answered()]

    assert patch_dangling_tool_calls(healthy) is None


def test_repair_is_idempotent() -> None:
    """补完之后再扫一遍不能又补一条：否则每轮都多一条消息，越滚越多。"""
    once = patch_dangling_tool_calls([dangling()])
    assert once is not None

    assert patch_dangling_tool_calls(once) is None


def test_only_missing_ids_are_filled() -> None:
    """一条 AI 消息里有两次调用、只回来了一个结果：只补缺的那个。"""
    messages = [
        AIMessage(
            content="",
            tool_calls=[
                {"name": "a", "args": {}, "id": "call-1", "type": "tool_call"},
                {"name": "b", "args": {}, "id": "call-2", "type": "tool_call"},
            ],
        ),
        answered("call-1", "a"),
    ]

    repaired = patch_dangling_tool_calls(messages)

    assert repaired is not None
    filled = [item for item in repaired if isinstance(item, ToolMessage)]
    assert [item.tool_call_id for item in filled] == ["call-1", "call-2"]


def test_repairs_several_assistant_messages() -> None:
    messages = [dangling("call-1"), dangling("call-2"), HumanMessage(content="继续")]

    repaired = patch_dangling_tool_calls(messages)

    assert repaired is not None
    ids = [item.tool_call_id for item in repaired if isinstance(item, ToolMessage)]
    assert ids == ["call-1", "call-2"]


def test_plain_answers_are_ignored() -> None:
    chat = [HumanMessage(content="你好"), AIMessage(content="你好")]

    assert patch_dangling_tool_calls(chat) is None


# ---------------------------------------------------------------- 中间件


def test_middleware_returns_none_when_history_is_valid() -> None:
    middleware = PatchToolCallsMiddleware()
    state = {"messages": [HumanMessage(content="查库存"), dangling(), answered()]}

    assert middleware.before_model(state, None) is None


def test_middleware_returns_the_repaired_messages() -> None:
    middleware = PatchToolCallsMiddleware()

    update = middleware.before_model({"messages": [dangling()]}, None)

    assert update is not None
    assert len(update["messages"]) == 2


async def test_async_hook_repairs_too() -> None:
    middleware = PatchToolCallsMiddleware()

    update = await middleware.abefore_model({"messages": [dangling()]}, None)

    assert update is not None


def test_middleware_is_installed_first() -> None:
    """放最前：后面所有中间件与模型看到的都该是修好的历史。"""
    middlewares = build_middlewares(DEFAULT_CONFIG)

    assert isinstance(middlewares[0], PatchToolCallsMiddleware)


# ---------------------------------------------------------------- 真图


def test_the_model_really_sees_the_repaired_history() -> None:
    """只测纯函数不够：要证明补出来的消息真的进了模型调用参数。"""
    model = ScriptedChatModel(responses=[AIMessage(content="好的")])
    graph = build_agent(
        [],
        model=model,
        prompt="你是助手",
        middlewares=[PatchToolCallsMiddleware()],
        checkpointer=InMemorySaver(),
    ).graph

    asyncio.run(
        graph.ainvoke(
            {"messages": [HumanMessage(content="查库存"), dangling()]},
            {"configurable": {"thread_id": "t1"}},
        )
    )

    seen = model.calls[0]
    assert [type(item).__name__ for item in seen][-3:] == [
        "HumanMessage",
        "AIMessage",
        "ToolMessage",
    ]
    assert [item.tool_call_id for item in seen if isinstance(item, ToolMessage)] == ["call-1"]
