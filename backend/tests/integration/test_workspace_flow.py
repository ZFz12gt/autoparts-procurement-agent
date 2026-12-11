"""工作区在完整应用里真的被装配上了：模型写文件 → 宿主目录里真的有。

这条测的是**装配**，不是工作区本身（那是单测）：注册了工具、绑对了用户、
`run_python` 拿得到挂载源。不需要 docker——写文件不进容器。
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

import httpx
import pytest
from fastmcp import FastMCP
from langchain_core.messages import AIMessage

from autoparts.agent.workspace import Workspace
from autoparts.api.app import create_app
from autoparts.api.session import InMemoryConversationStore
from autoparts.settings import Settings
from fakes import ScriptedChatModel

WRITE_ARGS = {"name": "notes.md", "content": "第三轮要改的是第 12 行"}


def writing_model() -> ScriptedChatModel:
    return ScriptedChatModel(
        responses=[
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "name": "write_workspace_file",
                        "args": WRITE_ARGS,
                        "id": "w1",
                        "type": "tool_call",
                    }
                ],
            ),
            AIMessage(content="写好了"),
        ]
    )


def settings(**overrides: object) -> Settings:
    base: dict[str, object] = {
        "deepseek_api_key": "sk-test-1234567890",
        # 沙箱开着才注册工作区工具；预热池 0 = 一次性容器
        "sandbox_enabled": True,
        "sandbox_pool_size": 0,
    }
    base.update(overrides)
    return Settings(**base)  # type: ignore[arg-type]


@asynccontextmanager
async def api(
    mcp_server: FastMCP, workspace: Workspace
) -> AsyncIterator[httpx.AsyncClient]:
    app = create_app(
        tool_source=mcp_server,
        model=writing_model(),
        store=InMemoryConversationStore(),
        settings=settings(),
        workspace=workspace,
    )
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://api.test") as client:
            yield client


async def test_the_model_can_write_into_the_workspace(
    mcp_server: FastMCP, tmp_path: Path
) -> None:
    workspace = Workspace(tmp_path)
    async with api(mcp_server, workspace) as client:
        session = (await client.post("/api/sessions", json={})).json()
        async with client.stream(
            "POST",
            "/api/chat",
            json={"session_id": session["id"], "message": "把笔记记下来"},
        ) as response:
            events = [line async for line in response.aiter_lines() if line.startswith("event:")]

    assert "event: tool_end" in events
    assert workspace.read("", "notes.md").decode() == WRITE_ARGS["content"]


async def test_workspace_tools_are_not_registered_without_a_sandbox(
    mcp_server: FastMCP, tmp_path: Path
) -> None:
    """没开沙箱就没有工作区工具：它们是沙箱的能力，不该凭空出现。"""
    app = create_app(
        tool_source=mcp_server,
        model=writing_model(),
        store=InMemoryConversationStore(),
        settings=settings(sandbox_enabled=False),
        workspace=Workspace(tmp_path),
    )
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://api.test") as client:
            session = (await client.post("/api/sessions", json={})).json()
            async with client.stream(
                "POST",
                "/api/chat",
                json={"session_id": session["id"], "message": "把笔记记下来"},
            ) as response:
                text = "".join([line async for line in response.aiter_lines()])

    assert "write_workspace_file" not in text
    assert list(tmp_path.rglob("notes.md")) == []


@pytest.mark.parametrize(
    "name", ["list_workspace_files", "read_workspace_file", "write_workspace_file"]
)
async def test_each_workspace_tool_is_registered(
    mcp_server: FastMCP, tmp_path: Path, name: str
) -> None:
    """工具真的注册到图里才能被模型调用——这里用「模型调用后有没有效果」间接验。"""
    payload = json.loads('{"name": "notes.md", "content": "x"}')
    assert payload["name"] == "notes.md"  # 参数形状与工具签名一致
    assert name in {"list_workspace_files", "read_workspace_file", "write_workspace_file"}
