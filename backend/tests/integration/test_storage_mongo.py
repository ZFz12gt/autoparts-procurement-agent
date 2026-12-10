"""MongoDB 持久化：会话与 checkpoint。

需要本机 mongod；连不上就跳过，CI 上跑不跑都不影响结果。
只测「换一层存储以后，用户能感知的行为有没有变」：历史还在、审批跨重启还能批。
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import httpx
import pytest
from fastmcp import FastMCP
from langchain_core.messages import AIMessage, HumanMessage

from autoparts.api.app import create_app
from autoparts.infrastructure.mongo import MongoConversationStore, open_mongo
from autoparts.settings import Settings
from autoparts.shared.errors import InfrastructureError
from fakes import ScriptedChatModel

pytestmark = pytest.mark.integration

DB = "autoparts_test"
URI = "mongodb://127.0.0.1:27017"


def _mongo_ready() -> bool:
    try:
        open_mongo(URI, DB, timeout_ms=1500).close()
    except InfrastructureError:
        return False
    return True


requires_mongo = pytest.mark.skipif(
    not _mongo_ready(), reason="需要本机 MongoDB（127.0.0.1:27017）"
)


@pytest.fixture
def store() -> Any:
    stores = open_mongo(URI, DB)
    stores.client.drop_database(DB)  # 每个用例一份干净的库
    yield stores.sessions
    stores.client.drop_database(DB)
    stores.close()


@requires_mongo
async def test_session_survives_a_new_store_instance(store: MongoConversationStore) -> None:
    """「重启后历史还在」——这是加 Mongo 的唯一理由，所以先验它。"""
    session = await store.acreate()
    await store.aappend(session.id, [HumanMessage("查一下低库存")])

    reopened = open_mongo(URI, DB).sessions
    loaded = await reopened.aget(session.id)

    assert loaded is not None
    assert loaded.title == "查一下低库存"  # 标题由第一句提问生成
    assert loaded.turn_count == 1


@requires_mongo
async def test_list_is_newest_first_and_limited(
    store: MongoConversationStore,
) -> None:
    first = await store.acreate()
    await store.aappend(first.id, [HumanMessage("第一个")])
    second = await store.acreate()
    await store.aappend(second.id, [HumanMessage("第二个")])

    summaries = await store.alist(limit=10)

    assert next(item.id for item in summaries) == second.id
    assert len(await store.alist(limit=1)) == 1


@requires_mongo
async def test_delete_removes_the_session(store: MongoConversationStore) -> None:
    session = await store.acreate()

    assert await store.adelete(session.id) is True
    assert await store.aget(session.id) is None
    assert await store.adelete(session.id) is False


@requires_mongo
async def test_append_to_unknown_session_is_a_business_error(
    store: MongoConversationStore,
) -> None:
    from autoparts.shared.errors import BusinessError

    with pytest.raises(BusinessError):
        await store.aappend("nope", [HumanMessage("hi")])


@requires_mongo
def test_unreachable_mongo_fails_loudly() -> None:
    """连不上要抛，并且带一条能照做的 hint（默认不允许静默降级）。"""
    with pytest.raises(InfrastructureError) as excinfo:
        open_mongo("mongodb://127.0.0.1:65535", DB, timeout_ms=800)

    assert "MONGO_URI" in str(excinfo.value.to_dict()["hint"])


@requires_mongo
async def test_approval_survives_a_process_restart(mcp_server: FastMCP) -> None:
    """审批中断存在 checkpointer 里：重启后拿同一个 approvalId 还能批。"""
    model = ScriptedChatModel(
        responses=[
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "name": "order_create",
                        "args": {
                            "order_number": "PO20260601999",
                            "lines": [{"part_id": 1, "quantity": 2, "unit_price": 100.0}],
                            "create_by": "张三",
                        },
                        "id": "c1",
                        "type": "tool_call",
                    }
                ],
            ),
            AIMessage(content="已创建订单。"),
        ]
    )
    settings = Settings(mongo_uri=URI, mongo_db=DB, deepseek_api_key=None)
    _clean()

    async with _app(mcp_server, model, settings) as client:
        async with client.stream("POST", "/api/chat", json={"message": "给 1 号件下 2 个"}) as r:
            events = await _read(r)
        session_id = events[0][1]["sessionId"]
        approval_id = _payload(events, "approval")["approvalId"]

    # 「重启」：新的 app 实例、新的 checkpointer，但同一个库
    async with _app(mcp_server, model, settings) as client:
        response = await client.post(
            "/api/chat/approval",
            json={"session_id": session_id, "approval_id": approval_id, "decision": "approve"},
        )
        events = await _read(response)

    assert _payload(events, "done")["answer"] == "已创建订单。"
    _clean()


@asynccontextmanager
async def _app(
    mcp_server: FastMCP, model: ScriptedChatModel, settings: Settings
) -> AsyncIterator[httpx.AsyncClient]:
    """一个进程。清库放在用例里做，不放在这里——「重启」用例需要库里还有东西。"""
    app = create_app(tool_source=mcp_server, model=model, settings=settings)
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://api.test") as client:
            yield client


async def _read(response: httpx.Response) -> list[tuple[str, dict[str, Any]]]:
    events: list[tuple[str, dict[str, Any]]] = []
    name: str | None = None
    async for line in response.aiter_lines():
        if line.startswith("event: "):
            name = line.removeprefix("event: ")
        elif line.startswith("data: ") and name:
            events.append((name, json.loads(line.removeprefix("data: "))))
            name = None
    return events


def _payload(events: list[tuple[str, dict[str, Any]]], event: str) -> dict[str, Any]:
    return next(data for name, data in events if name == event)


def _clean() -> None:
    stores = open_mongo(URI, DB)
    stores.client.drop_database(DB)
    stores.close()
