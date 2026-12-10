"""长期记忆的端到端行为：第一轮记住偏好，第二轮自动带上。"""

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


@asynccontextmanager
async def api(mcp_server: FastMCP, model: ScriptedChatModel) -> AsyncIterator[Any]:
    app = create_app(tool_source=mcp_server, model=model, store=InMemoryConversationStore())
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://api.test") as client:
            client.app = app  # type: ignore[attr-defined]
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


async def turn(client: httpx.AsyncClient, message: str, session_id: str | None = None) -> Any:
    payload: dict[str, Any] = {"message": message}
    if session_id:
        payload["session_id"] = session_id
    async with client.stream("POST", "/api/chat", json=payload) as response:
        return await read_events(response)


def remembering_model() -> ScriptedChatModel:
    return ScriptedChatModel(
        responses=[
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "name": "remember",
                        "args": {"text": "下单默认现结"},
                        "id": "c1",
                        "type": "tool_call",
                    }
                ],
            ),
            AIMessage(content="好的，以后下单默认现结。"),
            AIMessage(content="这次也按现结处理。"),
        ]
    )


async def test_remember_tool_writes_to_the_store(mcp_server: FastMCP) -> None:
    async with api(mcp_server, remembering_model()) as client:
        events = await turn(client, "以后下单都默认现结")
        store = client.app.state.context.memory  # type: ignore[attr-defined]

    assert events[-1][0] == "done"
    assert [record.text for record in store.all()] == ["下单默认现结"]


async def test_preference_is_recalled_on_the_next_turn(mcp_server: FastMCP) -> None:
    model = remembering_model()
    async with api(mcp_server, model) as client:
        first = await turn(client, "以后下单都默认现结")
        session_id = first[0][1]["sessionId"]
        await turn(client, "那这次下单怎么付", session_id)

    # 第二轮喂给模型的上下文里应该带上了「长期记忆」
    second_turn_prompt = "\n".join(str(message.content) for message in model.calls[-1])
    assert "[长期记忆]" in second_turn_prompt
    assert "现结" in second_turn_prompt


async def test_memory_is_not_injected_when_irrelevant(mcp_server: FastMCP) -> None:
    """没命中就不注入：空的「长期记忆」标题只是白占 token。"""
    model = ScriptedChatModel(
        responses=[
            AIMessage(content="当前有 3 条低库存。"),
            AIMessage(content="今天天气不错。"),
        ]
    )
    async with api(mcp_server, model) as client:
        await turn(client, "查一下低库存")
        await turn(client, "今天天气怎么样")

    assert "[长期记忆]" not in "\n".join(str(m.content) for m in model.calls[-1])
