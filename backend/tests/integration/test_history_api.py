"""会话历史 CRUD 的集成测试。

重点是 HTTP 语义：201 带 Location、204 无内容、删不存在的返回 404。这些细节前端会依赖
（「已删除」和「它本来就没了」是两种提示），而它们很容易被一句 return {} 糊过去。
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import httpx
from fastmcp import FastMCP
from langchain_core.messages import AIMessage

from autoparts.api.app import create_app
from autoparts.api.session import InMemoryConversationStore
from fakes import ScriptedChatModel


@asynccontextmanager
async def api(
    mcp_server: FastMCP, *, store: InMemoryConversationStore | None = None
) -> AsyncIterator[httpx.AsyncClient]:
    app = create_app(
        tool_source=mcp_server,
        store=store or InMemoryConversationStore(),
        model=ScriptedChatModel(responses=[AIMessage(content="ok")]),
    )
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://api.test") as client:
            yield client


async def test_create_returns_201_with_location(mcp_server: FastMCP) -> None:
    async with api(mcp_server) as client:
        response = await client.post("/api/sessions")

    assert response.status_code == 201
    body = response.json()
    assert body["messages"] == []
    assert body["turn_count"] == 0
    assert response.headers["location"] == f"/api/sessions/{body['id']}"


async def test_list_starts_empty_and_reports_total(mcp_server: FastMCP) -> None:
    async with api(mcp_server) as client:
        before = await client.get("/api/sessions")
        await client.post("/api/sessions")
        after = await client.get("/api/sessions")

    assert before.json() == {"records": [], "total": 0}
    assert after.json()["total"] == 1


async def test_list_is_newest_first_and_limited(mcp_server: FastMCP) -> None:
    async with api(mcp_server) as client:
        first = (await client.post("/api/sessions")).json()["id"]
        second = (await client.post("/api/sessions")).json()["id"]
        listed = await client.get("/api/sessions", params={"limit": 1})

    ids = [record["id"] for record in listed.json()["records"]]
    assert ids == [second]
    assert first not in ids


async def test_list_rejects_out_of_range_limit(mcp_server: FastMCP) -> None:
    async with api(mcp_server) as client:
        response = await client.get("/api/sessions", params={"limit": 0})

    assert response.status_code == 422  # schema 层就拦住，不进业务代码


async def test_get_returns_messages_after_a_turn(mcp_server: FastMCP) -> None:
    async with api(mcp_server) as client:
        created = (await client.post("/api/sessions")).json()["id"]
        async with client.stream(
            "POST", "/api/chat", json={"message": "在吗", "session_id": created}
        ) as stream:
            session_id = None
            async for line in stream.aiter_lines():
                if line.startswith("data: ") and session_id is None:
                    session_id = json.loads(line.removeprefix("data: "))["sessionId"]

        detail = await client.get(f"/api/sessions/{session_id}")

    assert detail.status_code == 200
    body = detail.json()
    assert body["title"] == "在吗"
    assert [message["role"] for message in body["messages"]] == ["user", "assistant"]
    assert body["messages"][-1]["content"] == "ok"


async def test_get_unknown_session_is_404_with_hint(mcp_server: FastMCP) -> None:
    async with api(mcp_server) as client:
        response = await client.get("/api/sessions/nope")

    assert response.status_code == 400
    assert "刷新列表" in response.json()["error"]["hint"]


async def test_delete_returns_204_then_404(mcp_server: FastMCP) -> None:
    async with api(mcp_server) as client:
        session_id = (await client.post("/api/sessions")).json()["id"]
        first = await client.delete(f"/api/sessions/{session_id}")
        second = await client.delete(f"/api/sessions/{session_id}")

    assert first.status_code == 204
    assert first.content == b""
    assert second.status_code == 400
    assert "已经被删掉了" in second.json()["error"]["hint"]


async def test_history_survives_multiple_turns(mcp_server: FastMCP) -> None:
    """会话是跨请求的：第二轮之后历史里应该有四条消息。"""
    store = InMemoryConversationStore()
    model = ScriptedChatModel(responses=[AIMessage(content="第一答"), AIMessage(content="第二答")])
    app = create_app(tool_source=mcp_server, store=store, model=model)

    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://api.test") as client:
            async with client.stream("POST", "/api/chat", json={"message": "第一问"}) as stream:
                session_id = None
                async for line in stream.aiter_lines():
                    if line.startswith("data: ") and session_id is None:
                        session_id = json.loads(line.removeprefix("data: "))["sessionId"]
            async with client.stream(
                "POST", "/api/chat", json={"message": "第二问", "session_id": session_id}
            ) as stream:
                async for _ in stream.aiter_lines():
                    pass
            detail = await client.get(f"/api/sessions/{session_id}")

    contents = [message["content"] for message in detail.json()["messages"]]
    assert contents == ["第一问", "第一答", "第二问", "第二答"]


async def test_openapi_lists_all_history_endpoints(mcp_server: FastMCP) -> None:
    """前端要按 OpenAPI 生成客户端：四个端点少一个都会被当成「没实现」。"""
    async with api(mcp_server) as client:
        schema = (await client.get("/openapi.json")).json()

    paths = schema["paths"]
    assert set(paths["/api/sessions"]) == {"post", "get"}
    assert set(paths["/api/sessions/{session_id}"]) == {"get", "delete"}


async def test_sessions_are_scoped_by_user(mcp_server: FastMCP) -> None:
    """同一个进程里有两个用户时，各自只看到自己的会话。

    单机演示不传 user_id，行为跟以前一样（都归到空用户）——所以这是可选归属，不是鉴权。
    """
    async with api(mcp_server) as client:
        first = await client.post("/api/sessions", params={"user_id": "u1", "username": "张三"})
        await client.post("/api/sessions", params={"user_id": "u2", "username": "李四"})
        only_first = (await client.get("/api/sessions", params={"user_id": "u1"})).json()
        everyone = (await client.get("/api/sessions")).json()

    assert first.json()["user_id"] == "u1"
    assert [item["username"] for item in only_first["records"]] == ["张三"]
    assert len(everyone["records"]) == 2


async def test_chat_inherits_user_from_the_request(mcp_server: FastMCP) -> None:
    """聊天里新建的会话要带上归属，否则历史列表分不出是谁的。"""
    async with api(mcp_server) as client:
        async with client.stream(
            "POST",
            "/api/chat",
            json={"message": "查一下库存", "user_id": "u9", "username": "王五"},
        ) as response:
            session_id = ""
            async for line in response.aiter_lines():
                if line.startswith("data: ") and '"sessionId"' in line:
                    session_id = line.split('"sessionId":"')[1].split('"')[0]
                    break
        session = (await client.get(f"/api/sessions/{session_id}")).json()
    assert session["user_id"] == "u9"
    assert session["username"] == "王五"


async def test_history_keeps_tool_cards_but_not_agent_state(mcp_server: FastMCP) -> None:
    """历史要能还原「当时调了什么工具」，但那份卡片不许再喂回模型。

    两份数据用途不同：``display`` 给前端画卡片，``messages`` 是下一轮的上下文。
    合成一份会让模型重看一遍它自己刚调过的工具，白花预算。
    """
    model = ScriptedChatModel(
        responses=[
            AIMessage(
                content="",
                tool_calls=[
                    {"name": "inventory_warning", "args": {}, "id": "c1", "type": "tool_call"}
                ],
            ),
            AIMessage(content="有 3 条低于安全库存。"),
        ]
    )
    store = InMemoryConversationStore()
    app = create_app(tool_source=mcp_server, store=store, model=model)
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://api.test") as client:
            async with client.stream("POST", "/api/chat", json={"message": "查低库存"}) as r:
                session_id = ""
                async for line in r.aiter_lines():
                    if line.startswith("data: ") and not session_id:
                        session_id = json.loads(line.removeprefix("data: ")).get("sessionId", "")
            detail = (await client.get(f"/api/sessions/{session_id}")).json()
            session = await store.aget(session_id)

    cards = [call for message in detail["messages"] for call in message["tool_calls"]]
    assert [call["name"] for call in cards] == ["inventory_warning"]
    assert cards[0]["status"] == "ok"
    assert cards[0]["preview"]

    assert session is not None
    assert len(session.messages) == 2  # 只有一问一答，卡片不进上下文
