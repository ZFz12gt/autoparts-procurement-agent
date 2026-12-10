"""图表在真实回合里：模型调 render_chart，前端能拿到 kind: "chart"。"""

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

CHART_ARGS: dict[str, Any] = {
    "chart_type": "bar",
    "title": "按状态统计的采购金额",
    "unit": "元",
    "points": [
        {"label": "已审核", "value": 1200},
        {"label": "已完成", "value": 919},
    ],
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


def charting_model() -> ScriptedChatModel:
    return ScriptedChatModel(
        responses=[
            AIMessage(
                content="",
                tool_calls=[
                    {"name": "render_chart", "args": CHART_ARGS, "id": "c1", "type": "tool_call"}
                ],
            ),
            AIMessage(content="按状态拆开的金额如上图。"),
        ]
    )


async def test_chart_payload_reaches_the_client(mcp_server: FastMCP) -> None:
    async with api(mcp_server, charting_model()) as client, client.stream(
        "POST", "/api/chat", json={"message": "把金额按状态画个图"}
    ) as response:
        events = await read_events(response)

    tool_end = next(data for name, data in events if name == "tool_end")
    assert tool_end["ok"] is True
    payload = json.loads(str(tool_end["preview"]))
    assert payload["data"]["kind"] == "chart"
    assert payload["data"]["chartType"] == "bar"
    assert len(payload["data"]["points"]) == 2
    assert events[-1][0] == "done"


async def test_chart_does_not_need_approval(mcp_server: FastMCP) -> None:
    """画图不改数据：不该弹审批。"""
    async with api(mcp_server, charting_model()) as client, client.stream(
        "POST", "/api/chat", json={"message": "把金额按状态画个图"}
    ) as response:
        events = await read_events(response)

    assert "approval" not in [name for name, _ in events]
