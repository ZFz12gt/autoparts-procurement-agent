"""中断与审批的真实行为：起一张带 checkpointer 的图，跑到 interrupt，再恢复。

这里不看「函数返回了什么」，只看**副作用有没有发生**：
- 未审批前，写工具一次都没被执行；
- 批准后，写工具正好执行一次；
- 拒绝后，写工具没执行，但模型拿到了一个 ok=false 的信封（能向用户解释）。
"""

from __future__ import annotations

import json
from typing import Any

from langchain_core.messages import AIMessage, ToolMessage
from langchain_core.tools import tool
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command

from autoparts.agent.harness.approval import ApprovalMiddleware
from autoparts.agent.runtime import build_agent
from fakes import ScriptedChatModel


class Recorder:
    """记录工具什么时候真的被调用了——审批的全部意义就在这个列表是否为空。"""

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self.tools = [self._order_create(), self._part_query()]

    def _order_create(self) -> Any:
        calls = self.calls

        @tool
        def order_create(part_id: int, quantity: int) -> str:
            """创建采购订单。"""
            calls.append({"part_id": part_id, "quantity": quantity})
            return json.dumps({"ok": True, "data": {"orderNo": "PO20260601001"}})

        return order_create

    def _part_query(self) -> Any:
        calls = self.calls

        @tool
        def part_query(keyword: str) -> str:
            """查询零部件。"""
            calls.append({"keyword": keyword})
            return json.dumps({"ok": True, "data": {"rows": []}})

        return part_query


def scripted(*messages: AIMessage) -> ScriptedChatModel:
    return ScriptedChatModel(responses=list(messages))


def order_call(part_id: int = 3, quantity: int = 20) -> AIMessage:
    return AIMessage(
        content="",
        tool_calls=[
            {
                "name": "order_create",
                "args": {"part_id": part_id, "quantity": quantity},
                "id": "call-1",
                "type": "tool_call",
            }
        ],
    )


def graph_with(recorder: Recorder, model: ScriptedChatModel) -> Any:
    runtime = build_agent(
        recorder.tools,
        model=model,
        prompt="你是采购助手",
        middlewares=[ApprovalMiddleware()],
        checkpointer=InMemorySaver(),
    )
    return runtime.graph


CONFIG = {"configurable": {"thread_id": "turn-1"}}


async def test_write_tool_waits_for_approval() -> None:
    recorder = Recorder()
    graph = graph_with(recorder, scripted(order_call(), AIMessage(content="已下单")))

    result = await graph.ainvoke({"messages": [("user", "下单 20 件")]}, config=CONFIG)

    assert recorder.calls == []  # 关键：还没执行
    interrupts = result["__interrupt__"]
    assert len(interrupts) == 1
    payload = interrupts[0].value
    assert payload["kind"] == "approval"
    assert payload["tool"] == "order_create"
    assert payload["arguments"] == {"part_id": 3, "quantity": 20}


async def test_approval_executes_the_tool_once() -> None:
    recorder = Recorder()
    graph = graph_with(recorder, scripted(order_call(), AIMessage(content="已下单")))

    await graph.ainvoke({"messages": [("user", "下单 20 件")]}, config=CONFIG)
    result = await graph.ainvoke(Command(resume="approve"), config=CONFIG)

    assert recorder.calls == [{"part_id": 3, "quantity": 20}]
    assert result["messages"][-1].content == "已下单"


async def test_rejection_blocks_the_tool_and_tells_the_model() -> None:
    recorder = Recorder()
    graph = graph_with(recorder, scripted(order_call(), AIMessage(content="好的，已取消")))

    await graph.ainvoke({"messages": [("user", "下单 20 件")]}, config=CONFIG)
    result = await graph.ainvoke(Command(resume="reject"), config=CONFIG)

    assert recorder.calls == []

    denial = next(m for m in result["messages"] if isinstance(m, ToolMessage))
    assert denial.status == "error"
    payload = json.loads(str(denial.content))
    assert payload["ok"] is False
    assert "拒绝" in payload["message"]
    assert payload["hint"]  # 模型要能照着 hint 安抚用户


async def test_read_tool_is_not_interrupted() -> None:
    """只读工具不中断：查个库存不该弹审批框。"""
    recorder = Recorder()
    query = AIMessage(
        content="",
        tool_calls=[
            {"name": "part_query", "args": {"keyword": "刹车"}, "id": "c1", "type": "tool_call"}
        ],
    )
    graph = graph_with(recorder, scripted(query, AIMessage(content="找到 0 条")))

    result = await graph.ainvoke({"messages": [("user", "查刹车")]}, config=CONFIG)

    assert "__interrupt__" not in result
    assert recorder.calls == [{"keyword": "刹车"}]


async def test_rejection_is_not_retried_by_the_model() -> None:
    """模型读到拒绝信封后继续对话，而不是又调一次同一个工具。"""
    recorder = Recorder()
    graph = graph_with(recorder, scripted(order_call(), AIMessage(content="已取消")))

    await graph.ainvoke({"messages": [("user", "下单 20 件")]}, config=CONFIG)
    await graph.ainvoke(Command(resume="reject"), config=CONFIG)

    assert recorder.calls == []
