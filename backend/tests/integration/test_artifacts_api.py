"""产物下载路由的集成测试。

重点不是「文件能不能下来」，而是**按用户隔离之后链接还自洽**：
``downloadUrl`` 由后端拼好给前端，前端原样用，所以归属用户必须长在链接里，
否则隔离一上线，所有人手里的下载链接全打不开。
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from urllib.parse import quote

import httpx
import pytest
from fastmcp import FastMCP
from langchain_core.messages import AIMessage

from autoparts.agent.artifacts import InMemoryArtifactStore
from autoparts.agent.request_scope import use_user
from autoparts.api.app import create_app
from autoparts.api.session import InMemoryConversationStore
from fakes import ScriptedChatModel


@asynccontextmanager
async def api(store: InMemoryArtifactStore) -> AsyncIterator[httpx.AsyncClient]:
    app = create_app(
        tool_source=FastMCP("empty"),
        store=InMemoryConversationStore(),
        model=ScriptedChatModel(responses=[AIMessage(content="ok")]),
        artifacts=store,
    )
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://api.test") as client:
            yield client


def seed(store: InMemoryArtifactStore) -> tuple[str, str]:
    """按用户放两份产物，返回 (alice 的 id, bob 的 id)。"""
    with use_user("alice"):
        alice = store.put("alice.md", "text/markdown", b"alice-data")
    with use_user("bob"):
        bob = store.put("bob.md", "text/markdown", b"bob-data")
    return alice.id, bob.id


async def test_list_only_shows_your_own_artifacts() -> None:
    store = InMemoryArtifactStore()
    seed(store)

    async with api(store) as client:
        alice = (await client.get("/api/artifacts", params={"user_id": "alice"})).json()
        bob = (await client.get("/api/artifacts", params={"user_id": "bob"})).json()
        nobody = (await client.get("/api/artifacts")).json()

    assert [item["filename"] for item in alice["records"]] == ["alice.md"]
    assert [item["filename"] for item in bob["records"]] == ["bob.md"]
    assert nobody["records"] == []  # 不带 user_id 就是匿名，不是「看全部」


async def test_download_url_is_self_contained() -> None:
    """链接里必须带着归属用户：前端只拿 downloadUrl，不会自己去拼参数。"""
    store = InMemoryArtifactStore()
    seed(store)

    async with api(store) as client:
        listed = (await client.get("/api/artifacts", params={"user_id": "alice"})).json()
        url = listed["records"][0]["downloadUrl"]
        downloaded = await client.get(url)

    assert url == f"/api/artifacts/{listed['records'][0]['id']}?user_id=alice"
    assert downloaded.status_code == 200
    assert downloaded.content == b"alice-data"


async def test_another_users_link_does_not_work() -> None:
    """拿到别人的 id 也没用：查的时候带上的是请求方自己的身份。"""
    store = InMemoryArtifactStore()
    alice_id, _ = seed(store)

    async with api(store) as client:
        stolen = await client.get(f"/api/artifacts/{alice_id}", params={"user_id": "bob"})

    assert stolen.status_code != 200


async def test_chinese_filename_is_rfc5987_encoded() -> None:
    """中文名直接写进 header 会被按 latin-1 解读，浏览器存成「6___.md」。"""
    store = InMemoryArtifactStore()
    with use_user("alice"):
        artifact = store.put("六月采购报告.md", "text/markdown", b"x")

    async with api(store) as client:
        response = await client.get(
            f"/api/artifacts/{artifact.id}", params={"user_id": "alice"}
        )

    disposition = response.headers["content-disposition"]
    assert "filename*=UTF-8''" in disposition
    assert quote("六月采购报告.md", safe="") in disposition


@pytest.mark.parametrize("user_id", ["", "alice"])
async def test_empty_store_lists_nothing(user_id: str) -> None:
    async with api(InMemoryArtifactStore()) as client:
        response = await client.get("/api/artifacts", params={"user_id": user_id})

    assert response.json() == {"records": [], "total": 0}
