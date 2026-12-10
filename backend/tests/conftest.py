"""跨层测试共享夹具。

链路是真实的：MCP Client → 工具函数 → 信封 → 仓储 → AST 传输 → 假 ERP。
只有两处是替身：网络（httpx ASGITransport，进程内直连）和数据库（内存 store）。

不 mock 仓储的理由：工具层最容易出的错是「字段名对不上」「分页参数传错」「错误类型
归错类」——这三类只有走完整链路才暴露。mock 掉仓储之后，测试全绿而线上全红。

放在 tests/ 根目录是因为 integration（行为）和 contract（契约）两层都要用它：
契约测试要的正是「所有工具走同一条链路、返回同一种信封」。
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest
from fastmcp import Client, FastMCP

from autoparts.infrastructure.erp import ErpClient
from autoparts.infrastructure.mock_erp.app import create_app
from autoparts.mcp.deps import build_dependencies
from autoparts.mcp.server import create_server

__all__ = ["McpSession"]


class McpSession:
    """把 MCP 的协议噪音（content 列表、字符串化 JSON）收成一次 ``call()``。"""

    def __init__(self, client: Client) -> None:
        self._client = client

    async def call(self, tool: str, **arguments: Any) -> dict[str, Any]:
        result = await self._client.call_tool(tool, arguments)
        payload: dict[str, Any] = json.loads(result.content[0].text)
        # 信封契约：每个工具都必须返回这几样
        assert payload["ok"] in (True, False)
        assert isinstance(payload["code"], int)
        return payload

    async def ok(self, tool: str, **arguments: Any) -> dict[str, Any]:
        payload = await self.call(tool, **arguments)
        assert payload["ok"] is True, payload
        return payload["data"]

    async def fail(self, tool: str, **arguments: Any) -> dict[str, Any]:
        payload = await self.call(tool, **arguments)
        assert payload["ok"] is False, payload
        assert payload["hint"], "失败信封必须带 hint，否则模型只会原样重试"
        return payload

    async def tools(self) -> list[Any]:
        """工具清单（含描述与参数 schema）。契约测试要看的就是这些。"""
        return list(await self._client.list_tools())

    async def tool_names(self) -> list[str]:
        return [tool.name for tool in await self.tools()]

    async def schema(self, tool_name: str) -> dict[str, Any]:
        tool = next(item for item in await self.tools() if item.name == tool_name)
        return getattr(tool, "input_schema", None) or tool.inputSchema

    async def raw(self, tool: str, **arguments: Any) -> Any:
        """不解析信封的裸调用，用于验证协议层行为（如缺参数被框架拒绝）。"""
        return await self._client.call_tool(tool, arguments, raise_on_error=False)


@pytest.fixture
async def erp_http() -> AsyncIterator[httpx.AsyncClient]:
    """进程内的假 ERP。每个用例一份新的 store，用例之间不互相污染。"""
    transport = httpx.ASGITransport(app=create_app())
    async with httpx.AsyncClient(transport=transport, base_url="http://mock.erp") as client:
        yield client


@pytest.fixture
async def mcp_server(erp_http: httpx.AsyncClient) -> FastMCP:
    """配好仓储的 MCP Server 实例（还没连）。agent 侧要自己 open_tools。"""
    deps = build_dependencies(ErpClient("http://mock.erp", client=erp_http))
    return create_server(deps)


@pytest.fixture
async def mcp(mcp_server: FastMCP) -> AsyncIterator[McpSession]:
    async with Client(mcp_server) as client:
        yield McpSession(client)
