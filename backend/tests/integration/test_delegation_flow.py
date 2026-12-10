"""委派在真实回合里的表现：主 Agent 调委派工具 → 子 Agent 查数据 → 结论回主对话。"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import httpx
from fastmcp import FastMCP
from langchain_core.messages import AIMessage

from autoparts.agent.subagents import DELEGATE_TOOL
from autoparts.api.app import create_app
from autoparts.api.session import InMemoryConversationStore
from fakes import ScriptedChatModel


@asynccontextmanager
async def api(mcp_server: FastMCP, model: ScriptedChatModel) -> AsyncIterator[httpx.AsyncClient]:
    app = create_app(tool_source=mcp_server, model=model, store=InMemoryConversationStore())
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://api.test") as client:
            yield client


async def read_events(response: httpx.Response) -> list[tuple[str, dict[str, Any]]]:
    events: list[tuple[str, dict[str, Any]]] = []
    name: str | None = None
    async for line in response.aiter_lines():
        if line.startswith("event: "):
            name = line.removeprefix("event: ")
        elif line.startswith("data: ") and name:
            events.append((name, json.loads(line.removeprefix("data: "))))
            name = None
    return events


def analysis_model() -> ScriptedChatModel:
    """主 Agent 先委派，再由子 Agent 给结论，最后主 Agent 收尾。"""
    return ScriptedChatModel(
        responses=[
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "name": DELEGATE_TOOL,
                        "args": {"task": "统计本月采购总额"},
                        "id": "c1",
                        "type": "tool_call",
                    }
                ],
            ),
            AIMessage(content="本月共 3 单，总额 2119.00 元。"),
            AIMessage(content="本月采购总额 2119.00 元，共 3 单。"),
        ]
    )


async def test_delegation_shows_up_as_a_tool_call(mcp_server: FastMCP) -> None:
    async with api(mcp_server, analysis_model()) as client, client.stream(
        "POST", "/api/chat", json={"message": "统计下这个月采购总额"}
    ) as response:
        events = await read_events(response)

    tool_start = next(data for name, data in events if name == "tool_start")
    assert tool_start["name"] == DELEGATE_TOOL
    assert tool_start["arguments"] == {"task": "统计本月采购总额"}

    tool_end = next(data for name, data in events if name == "tool_end")
    assert tool_end["ok"] is True
    assert "2119" in str(tool_end["preview"])  # 子 Agent 的结论原样回传


async def test_final_answer_comes_from_the_main_agent(mcp_server: FastMCP) -> None:
    async with api(mcp_server, analysis_model()) as client, client.stream(
        "POST", "/api/chat", json={"message": "统计下这个月采购总额"}
    ) as response:
        events = await read_events(response)

    done = next(data for name, data in events if name == "done")
    assert done["answer"] == "本月采购总额 2119.00 元，共 3 单。"


async def test_delegation_does_not_need_approval(mcp_server: FastMCP) -> None:
    """委派本身只读：它不该弹出审批，否则用户会以为要下单。"""
    async with api(mcp_server, analysis_model()) as client, client.stream(
        "POST", "/api/chat", json={"message": "统计下这个月采购总额"}
    ) as response:
        events = await read_events(response)

    assert "approval" not in [name for name, _ in events]


async def test_delegate_tool_is_on_the_main_agent(mcp_server: FastMCP) -> None:
    """委派工具只在主 Agent 手里；子 Agent 拿到的是只读工具表（单测里断言过）。"""
    app = create_app(tool_source=mcp_server, model=analysis_model())
    async with app.router.lifespan_context(app):
        names = {tool.name for tool in app.state.context.agent.tools}

    assert DELEGATE_TOOL in names
    assert "ask_missing_fields" in names  # 交互工具也在
    assert "order_create" in names  # 主 Agent 有写工具，但会被审批拦下
