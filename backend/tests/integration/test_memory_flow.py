"""记忆接入整张图的端到端行为。

单元测试能证明 keeper 会合并、中间件会注入，但证明不了**装配**没错：顺序、用户身份、
写入时机都只在真跑一轮对话时才暴露。这里跑真图（脚本化模型），断言记忆真的写进去了。
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import httpx
from fastmcp import FastMCP
from langchain_core.messages import AIMessage

from autoparts.agent.memory import MemoryKeeper
from autoparts.api.app import create_app
from autoparts.api.context import AppContext
from autoparts.api.session import InMemoryConversationStore
from fakes import ScriptedChatModel


@asynccontextmanager
async def chat_app(
    mcp_server: FastMCP, model: Any
) -> AsyncIterator[tuple[httpx.AsyncClient, AppContext]]:
    app = create_app(tool_source=mcp_server, model=model, store=InMemoryConversationStore())
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://api.test") as client:
            yield client, app.state.context


async def say(client: httpx.AsyncClient, message: str, *, user_id: str = "u1") -> None:
    async with client.stream(
        "POST", "/api/chat", json={"message": message, "user_id": user_id}
    ) as response:
        async for _ in response.aiter_lines():
            pass


def plain_model(answer: str = "好的，记下了。") -> ScriptedChatModel:
    return ScriptedChatModel(responses=[AIMessage(content=answer)])


async def test_a_turn_writes_the_users_preference(mcp_server: FastMCP) -> None:
    async with chat_app(mcp_server, plain_model()) as (client, context):
        await say(client, "以后图表都用柱状图")
        prefs = MemoryKeeper(context.memory, "u1").load_preferences()

    assert prefs["preferred_chart_type"] == "bar"


async def test_memory_is_written_under_the_requesting_user_only(mcp_server: FastMCP) -> None:
    """身份来自请求，不来自模型：换个 user_id 就看不到别人的记忆。"""
    async with chat_app(mcp_server, plain_model()) as (client, context):
        await say(client, "以后图表都用柱状图", user_id="alice")
        await say(client, "查一下库存", user_id="bob")

        alice = MemoryKeeper(context.memory, "alice").load_preferences()
        bob = MemoryKeeper(context.memory, "bob").load_preferences()

    assert alice["preferred_chart_type"] == "bar"
    assert "preferred_chart_type" not in bob


async def test_a_turn_is_archived_as_an_episode(mcp_server: FastMCP) -> None:
    """情节摘要按 thread 归档：下次用户说「上次那个」时，模型手里才有东西。"""
    async with chat_app(mcp_server, plain_model("华东仓刹车片还够 20 天。")) as (client, context):
        await say(client, "华东仓的刹车片还够不够")
        episodes = MemoryKeeper(context.memory, "u1").all_episodes()

    assert len(episodes) == 1
    assert "刹车片" in episodes[0]["goal"]
    assert "20 天" in episodes[0]["summary"]


async def test_disabling_memory_tools_turns_memory_off(mcp_server: FastMCP) -> None:
    """关掉记忆工具时，注入与写入也要一起停：否则模型看到的内容和能做的事对不上。"""
    from autoparts.settings import Settings

    disabled = Settings().model_copy(update={"memory_tools_enabled": False})
    app = create_app(
        tool_source=mcp_server,
        model=plain_model(),
        store=InMemoryConversationStore(),
        settings=disabled,
    )
    async with app.router.lifespan_context(app):
        context = app.state.context
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://api.test") as client:
            await say(client, "以后图表都用柱状图")
        names = {tool.name for tool in context.tools}
        prefs = MemoryKeeper(context.memory, "u1").load_preferences()

    assert "remember" not in names
    assert "read_memory" not in names
    assert "read_memory" not in context.prompt
    assert prefs == {}
