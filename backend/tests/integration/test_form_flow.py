"""补全表单在真实回合里的表现：模型缺字段 → 调工具 → 前端能从流里拿到表单。"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import httpx
from fastmcp import FastMCP
from langchain_core.messages import AIMessage

from autoparts.api.app import create_app
from autoparts.api.session import InMemoryConversationStore
from fakes import ScriptedChatModel

FORM_ARGS: dict[str, Any] = {
    "reason": "下单还缺数量和供应商",
    "fields": [
        {"name": "quantity", "label": "数量", "kind": "number", "hint": "采购多少件"},
        {"name": "supplier_id", "label": "供应商", "kind": "number"},
    ],
}


@asynccontextmanager
async def api(mcp_server: FastMCP, model: ScriptedChatModel) -> AsyncIterator[httpx.AsyncClient]:
    app = create_app(
        tool_source=mcp_server, model=model, store=InMemoryConversationStore()
    )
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


def asking_model(answer: str = "请先补一下数量和供应商。") -> ScriptedChatModel:
    return ScriptedChatModel(
        responses=[
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "name": "ask_missing_fields",
                        "args": FORM_ARGS,
                        "id": "c1",
                        "type": "tool_call",
                    }
                ],
            ),
            AIMessage(content=answer),
        ]
    )


async def test_form_request_is_streamed_as_a_tool_result(mcp_server: FastMCP) -> None:
    async with api(mcp_server, asking_model()) as client, client.stream(
        "POST", "/api/chat", json={"message": "给刹车片下单"}
    ) as response:
        events = await read_events(response)

    tool_start = next(data for name, data in events if name == "tool_start")
    assert tool_start["name"] == "ask_missing_fields"

    tool_end = next(data for name, data in events if name == "tool_end")
    assert tool_end["ok"] is True
    preview = str(tool_end["preview"])
    assert '"kind":"form"' in preview
    assert "quantity" in preview
    assert events[-1][0] == "done"


async def test_form_request_does_not_need_approval(mcp_server: FastMCP) -> None:
    """问字段没有副作用：不该弹审批卡，否则用户要连点两次才能填表。"""
    async with api(mcp_server, asking_model()) as client, client.stream(
        "POST", "/api/chat", json={"message": "给刹车片下单"}
    ) as response:
        events = await read_events(response)

    assert "approval" not in [name for name, _ in events]


async def test_form_tool_is_available_even_without_mcp() -> None:
    """MCP 挂了也要能问用户要字段：这个工具不依赖 ERP。"""
    model = asking_model()
    app = create_app(tool_source="http://127.0.0.1:1/sse", model=model)

    async with app.router.lifespan_context(app):
        context = app.state.context
        names = [tool.name for tool in context.agent.tools]

    assert "ask_missing_fields" in names
    # 只有本进程自带的工具（问字段、图表、文档、记偏好、读技能），没有任何 MCP 工具，
    # 也没有分析子 Agent——没有数据源时开委派只会让它编数字
    assert set(names) == {
        "ask_missing_fields",
        "render_chart",
        "generate_document",
        "generate_table_report",
        "write_todos",
        "remember",
        "load_skill",
    }
