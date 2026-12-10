"""待办在真回合里的表现：模型写计划 → 流里出现 todo_update → 前端能画出进度。"""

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

TODO_ARGS: dict[str, Any] = {
    "todos": [
        {"content": "查低库存件", "status": "completed"},
        {"content": "按供应商比价", "status": "in_progress"},
        {"content": "生成补货建议", "status": "pending"},
    ]
}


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


def planning_model(answer: str = "先查了低库存，正在比价。") -> ScriptedChatModel:
    return ScriptedChatModel(
        responses=[
            AIMessage(
                content="",
                tool_calls=[
                    {"name": "write_todos", "args": TODO_ARGS, "id": "c1", "type": "tool_call"}
                ],
            ),
            AIMessage(content=answer),
        ]
    )


async def test_todo_update_is_streamed(mcp_server: FastMCP) -> None:
    async with (
        api(mcp_server, planning_model()) as client,
        client.stream("POST", "/api/chat", json={"message": "分析下低库存"}) as r,
    ):
        events = await read_events(r)

    updates = [data for name, data in events if name == "todo_update"]
    assert len(updates) == 1
    todos = updates[0]["todos"]
    assert [item["status"] for item in todos] == ["completed", "in_progress", "pending"]
    assert todos[0]["content"] == "查低库存件"


async def test_todo_update_comes_before_the_answer(mcp_server: FastMCP) -> None:
    """计划要先于答案出现：用户应该在等待时就看到「在做第几步」。"""
    async with (
        api(mcp_server, planning_model()) as client,
        client.stream("POST", "/api/chat", json={"message": "分析下低库存"}) as r,
    ):
        events = await read_events(r)

    names = [name for name, _ in events]
    assert names.index("todo_update") < names.index("done")


async def test_tool_card_shows_the_todos_tool(mcp_server: FastMCP) -> None:
    async with (
        api(mcp_server, planning_model()) as client,
        client.stream("POST", "/api/chat", json={"message": "分析下低库存"}) as r,
    ):
        events = await read_events(r)

    started = [data["name"] for name, data in events if name == "tool_start"]
    assert started == ["write_todos"]


async def test_a_turn_without_todos_emits_no_update(mcp_server: FastMCP) -> None:
    """简单问答不该弹待办面板：没有计划就是没有计划。"""
    model = ScriptedChatModel(responses=[AIMessage(content="库存充足。")])
    async with (
        api(mcp_server, model) as client,
        client.stream("POST", "/api/chat", json={"message": "库存够吗"}) as r,
    ):
        events = await read_events(r)

    assert not [data for name, data in events if name == "todo_update"]
