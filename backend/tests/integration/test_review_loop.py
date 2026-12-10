"""评审回路与阶段事件的集成测试。

评审不通过会**把整个回合重跑一遍**（带评审意见），所以断言的重点是：
前端收到了 review 事件、第二次生成的答案覆盖了第一次、以及重跑不会让进度条倒退。
"""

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

VAGUE = "库存看起来比较充足，暂时不用补货。"  # 没有数字：规则档会打回
PRECISE = "当前有 3 条低于安全库存，合计缺口 12 件。"


@asynccontextmanager
async def client_for(
    mcp_server: FastMCP, model: ScriptedChatModel
) -> AsyncIterator[tuple[httpx.AsyncClient, InMemoryConversationStore]]:
    store = InMemoryConversationStore()
    app = create_app(tool_source=mcp_server, model=model, store=store)
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://api.test") as client:
            yield client, store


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


def first(events: list[tuple[str, dict[str, Any]]], name: str) -> dict[str, Any]:
    return next(data for kind, data in events if kind == name)


def all_of(events: list[tuple[str, dict[str, Any]]], name: str) -> list[dict[str, Any]]:
    return [data for kind, data in events if kind == name]


async def test_rejected_answer_is_regenerated(mcp_server: FastMCP) -> None:
    model = ScriptedChatModel(
        responses=[AIMessage(content=VAGUE), AIMessage(content=PRECISE)]
    )
    async with client_for(mcp_server, model) as (client, store), client.stream(
        "POST", "/api/chat", json={"message": "帮我分析一下低库存情况"}
    ) as response:
        events = await read_events(response)

    reviews = all_of(events, "review")
    assert [item["verdict"] for item in reviews] == ["revise", "pass"]
    assert reviews[0]["attempt"] == 1
    assert "没有任何数据" in reviews[0]["reason"]

    done = first(events, "done")
    assert done["answer"] == PRECISE  # 用户看到的是修正后的答案

    session = store.get(str(done["sessionId"]))
    assert session is not None
    # 只落库最终答案：被打回的草稿不该出现在历史里
    assert [message.content for message in session.messages][-1] == PRECISE
    assert len(session.messages) == 2


async def test_rejected_round_tells_the_model_what_to_fix(mcp_server: FastMCP) -> None:
    model = ScriptedChatModel(
        responses=[AIMessage(content=VAGUE), AIMessage(content=PRECISE)]
    )
    async with client_for(mcp_server, model) as (client, _), client.stream(
        "POST", "/api/chat", json={"message": "帮我分析一下低库存情况"}
    ) as response:
        await read_events(response)

    second_round = [str(message.content) for message in model.calls[-1]]
    assert VAGUE in second_round  # 前一次的回答留在历史里
    assert any("评审意见" in text for text in second_round)


async def test_retries_stop_at_the_configured_limit(mcp_server: FastMCP) -> None:
    """一直不合格也不能无限重跑：上限到了就带着当前答案收工。"""
    model = ScriptedChatModel(responses=[AIMessage(content=VAGUE)] * 10)
    async with client_for(mcp_server, model) as (client, _), client.stream(
        "POST", "/api/chat", json={"message": "帮我分析一下低库存情况"}
    ) as response:
        events = await read_events(response)

    # harness.yaml 里 max_iterations=3：第 4 次生成时不再评审
    assert [item["attempt"] for item in all_of(events, "review")] == [1, 2, 3]
    assert first(events, "done")["answer"] == VAGUE


async def test_single_query_is_not_reviewed(mcp_server: FastMCP) -> None:
    """单点查询不评审：省一次 grader 调用，用户也少等一轮。"""
    model = ScriptedChatModel(responses=[AIMessage(content=VAGUE)])
    async with client_for(mcp_server, model) as (client, _), client.stream(
        "POST", "/api/chat", json={"message": "泰明顿这家供应商怎么样"}
    ) as response:
        events = await read_events(response)

    assert all_of(events, "review") == []
    assert len(model.calls) == 1


async def test_phase_does_not_jump_back_on_retry(mcp_server: FastMCP) -> None:
    """重跑是新的一次图执行：阶段起点显式重置，否则进度条会退回「规划中」。"""
    model = ScriptedChatModel(
        responses=[AIMessage(content=VAGUE), AIMessage(content=PRECISE)]
    )
    async with client_for(mcp_server, model) as (client, _), client.stream(
        "POST", "/api/chat", json={"message": "帮我分析一下低库存情况"}
    ) as response:
        events = await read_events(response)

    phases = [item["phase"] for item in all_of(events, "phase")]
    assert phases[0] == "planning"
    assert phases.count("planning") == 1  # 重跑没有再发一次「规划中」
    assert phases[-1] == "result"
    assert "reviewing" in phases
