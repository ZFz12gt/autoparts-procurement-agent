"""Agent 最小闭环的集成测试：真工具 + 假模型。

模型换成脚本化的（否则同一个问题两次跑法不同），其余全是真链路：
Agent 主循环 → LangChain 工具 → MCP 客户端 → MCP Server → 仓储 → 假 ERP。
这条测试过了，才说明「查低库存」这件事在链路层面是通的。
"""

from __future__ import annotations

import json
from typing import Any

from fastmcp import FastMCP
from langchain_core.messages import AIMessage, ToolMessage

from autoparts.agent.mcp_tools import open_tools
from autoparts.agent.runtime import ask, build_agent
from fakes import ScriptedChatModel


def tool_call(name: str, args: dict[str, Any] | None = None) -> dict[str, Any]:
    return {"name": name, "args": args or {}, "id": f"call-{name}", "type": "tool_call"}


def last_tool_payload(model: ScriptedChatModel) -> dict[str, Any]:
    tool_messages = [message for message in model.calls[1] if isinstance(message, ToolMessage)]
    assert tool_messages, "模型第二轮必须拿到工具结果"
    return json.loads(str(tool_messages[0].content))


async def test_agent_answers_low_stock_question(mcp_server: FastMCP) -> None:
    """「查一下低库存」——整条链路上最少需要几步。"""
    model = ScriptedChatModel(
        responses=[
            AIMessage(content="", tool_calls=[tool_call("inventory_warning")]),
            AIMessage(content="当前有 3 条低于安全库存，合计缺口 12 件。"),
        ]
    )

    async with open_tools(mcp_server) as tools:
        answer = await ask(build_agent(tools, model=model), "查一下低库存")

    assert "3 条" in answer
    payload = last_tool_payload(model)
    assert payload["ok"] is True
    assert payload["data"]["total"] == 3
    assert payload["data"]["totalShortage"] == 12


async def test_agent_passes_real_arguments_to_the_tool(mcp_server: FastMCP) -> None:
    model = ScriptedChatModel(
        responses=[
            AIMessage(content="", tool_calls=[tool_call("part_query", {"id": 1})]),
            AIMessage(content="机油滤清器采购价 25.50 元。"),
        ]
    )

    async with open_tools(mcp_server) as tools:
        await ask(build_agent(tools, model=model), "机油滤清器多少钱")

    assert last_tool_payload(model)["data"]["purchasePrice"] == "25.50"


async def test_agent_sees_business_failure_and_reports_it(mcp_server: FastMCP) -> None:
    """业务拒绝走信封；模型必须看到 error_type/hint，而不是一个空结果。"""
    model = ScriptedChatModel(
        responses=[
            AIMessage(content="", tool_calls=[tool_call("order_set_status", {
                "id": 3, "status": "已完成"
            })]),
            AIMessage(content="这单还是待审核，只能先审核，不能直接完成。"),
        ]
    )

    async with open_tools(mcp_server) as tools:
        answer = await ask(build_agent(tools, model=model), "把 3 号单标记完成")

    payload = last_tool_payload(model)
    assert payload["ok"] is False
    assert payload["error_type"] == "business"
    assert "已审核" in payload["hint"]
    assert "只能先审核" in answer


async def test_agent_works_without_tools(mcp_server: FastMCP) -> None:
    """MCP 不可用时降级成无工具模式：模型仍能回答，只是答不了数据问题。"""
    model = ScriptedChatModel(responses=[AIMessage(content="现在查不了库存，请稍后再试。")])

    answer = await ask(build_agent([], model=model), "查一下低库存")

    assert "查不了" in answer
    assert len(model.calls[0]) == 2  # system + user，没有工具消息
