"""Skills 在真实回合里的表现：系统提示里有索引、正文按需加载。"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import httpx
from fastmcp import FastMCP
from langchain_core.messages import AIMessage

from autoparts.api.app import create_app
from autoparts.api.session import InMemoryConversationStore
from autoparts.settings import Settings
from fakes import ScriptedChatModel


@asynccontextmanager
async def api(
    mcp_server: FastMCP, model: ScriptedChatModel
) -> AsyncIterator[tuple[httpx.AsyncClient, Any]]:
    app = create_app(tool_source=mcp_server, model=model, store=InMemoryConversationStore())
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://api.test") as client:
            yield client, app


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


def loading_model() -> ScriptedChatModel:
    return ScriptedChatModel(
        responses=[
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "name": "load_skill",
                        "args": {"name": "inventory-replenish"},
                        "id": "c1",
                        "type": "tool_call",
                    }
                ],
            ),
            AIMessage(content="按补货流程：先看缺口，再按整箱取整。"),
        ]
    )


async def test_system_prompt_carries_the_index_only(mcp_server: FastMCP) -> None:
    """索引进系统提示，正文不进——正文由工具按需取。"""
    model = loading_model()
    async with api(mcp_server, model) as (client, _), client.stream(
        "POST", "/api/chat", json={"message": "要补哪些货？"}
    ) as response:
        await read_events(response)

    system = str(model.calls[0][0].content)
    assert "可用技能" in system
    assert "inventory-replenish" in system
    assert "缺口 = 安全库存 − 当前库存" not in system


async def test_skill_body_arrives_through_the_tool(mcp_server: FastMCP) -> None:
    async with api(mcp_server, loading_model()) as (client, _), client.stream(
        "POST", "/api/chat", json={"message": "要补哪些货？"}
    ) as response:
        events = await read_events(response)

    tool_end = next(data for name, data in events if name == "tool_end")
    assert tool_end["ok"] is True
    assert "缺口" in str(tool_end["preview"])


async def test_loaded_skill_is_part_of_the_next_model_call(mcp_server: FastMCP) -> None:
    """正文进了上下文，模型这才能按手册回答。"""
    model = loading_model()
    async with api(mcp_server, model) as (client, _), client.stream(
        "POST", "/api/chat", json={"message": "要补哪些货？"}
    ) as response:
        await read_events(response)

    later = "\n".join(str(message.content) for message in model.calls[-1])
    assert "库存补货流程" in later


async def test_no_skills_directory_means_no_index_and_no_tool(
    mcp_server: FastMCP, tmp_path: Path
) -> None:
    """没有技能目录时不追加索引、不挂工具：技能是增强，不该留下空壳。"""
    model = ScriptedChatModel(responses=[AIMessage(content="好的")])
    settings = Settings(skills_dir=tmp_path / "empty")
    app = create_app(
        tool_source=mcp_server,
        model=model,
        store=InMemoryConversationStore(),
        settings=settings,
    )
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with (
            httpx.AsyncClient(transport=transport, base_url="http://api.test") as client,
            client.stream("POST", "/api/chat", json={"message": "你好"}) as response,
        ):
            await read_events(response)

        names = {tool.name for tool in app.state.context.agent.tools}

    assert "load_skill" not in names
    assert "可用技能" not in str(model.calls[0][0].content)


async def test_schema_lists_the_skill_tool(mcp_server: FastMCP) -> None:
    model = loading_model()
    async with api(mcp_server, model) as (client, app), client.stream(
        "POST", "/api/chat", json={"message": "要补哪些货？"}
    ) as response:
        await read_events(response)

    assert [skill.name for skill in app.state.context.skills]
