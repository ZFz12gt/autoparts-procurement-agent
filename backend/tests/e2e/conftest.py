"""端到端场景的公共夹具。

和 integration 层的区别：这里每个用例都是一条**完整的用户旅程**（多个回合、多个工具、
中途可能停下来等人），断言的是「用户最后看到的和 ERP 里真实的」是否一致，
而不是某个模块的行为。
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import httpx
from fastmcp import Client, FastMCP

from autoparts.api.app import create_app
from autoparts.api.session import InMemoryConversationStore
from fakes import ScriptedChatModel

__all__ = ["ChatClient", "chat_client", "read_events"]

SseEvent = tuple[str, dict[str, Any]]


class ChatClient:
    """把 SSE + 会话 API 包成「像用户一样用」的几个动作。"""

    def __init__(self, http: httpx.AsyncClient, mcp: FastMCP) -> None:
        self.http = http
        self.mcp = mcp

    async def say(self, message: str, session_id: str | None = None) -> list[SseEvent]:
        payload: dict[str, Any] = {"message": message}
        if session_id:
            payload["session_id"] = session_id
        async with self.http.stream("POST", "/api/chat", json=payload) as response:
            assert response.status_code == 200, response.status_code
            return await read_events(response)

    async def decide(
        self, session_id: str, approval_id: str, decision: str
    ) -> list[SseEvent]:
        async with self.http.stream(
            "POST",
            "/api/chat/approval",
            json={"session_id": session_id, "approval_id": approval_id, "decision": decision},
        ) as response:
            assert response.status_code == 200, response.status_code
            return await read_events(response)

    async def session(self, session_id: str) -> dict[str, Any]:
        response = await self.http.get(f"/api/sessions/{session_id}")
        assert response.status_code == 200
        return dict(response.json())

    async def order_count(self, order_number: str) -> int:
        """直接问 ERP：用户看到「已下单」不等于库里真有单。"""
        async with Client(self.mcp) as mcp:
            result = await mcp.call_tool("order_page", {"size": 50})
        payload = json.loads(result.content[0].text)
        return sum(
            1
            for row in payload["data"]["records"]
            if row["orderNumber"] == order_number
        )


async def read_events(response: httpx.Response) -> list[SseEvent]:
    events: list[SseEvent] = []
    name: str | None = None
    async for line in response.aiter_lines():
        if line.startswith("event: "):
            name = line.removeprefix("event: ")
        elif line.startswith("data: ") and name:
            events.append((name, json.loads(line.removeprefix("data: "))))
            name = None
    return events


@asynccontextmanager
async def chat_client(
    mcp_server: FastMCP, model: ScriptedChatModel
) -> AsyncIterator[ChatClient]:
    app = create_app(tool_source=mcp_server, model=model, store=InMemoryConversationStore())
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://api.test") as http:
            yield ChatClient(http, mcp_server)


def names(events: list[SseEvent]) -> list[str]:
    return [name for name, _ in events]


def payload_of(events: list[SseEvent], event: str) -> dict[str, Any]:
    return next(data for name, data in events if name == event)


def all_of(events: list[SseEvent], event: str) -> list[dict[str, Any]]:
    return [data for name, data in events if name == event]
