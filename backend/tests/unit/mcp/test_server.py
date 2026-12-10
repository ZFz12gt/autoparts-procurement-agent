"""MCP Server 骨架测试。

用 fastmcp 的内存 Client 直接连服务器对象：不起端口、不走网络，但走的是真实的
MCP 协议层——工具描述、参数 schema、返回值编码都会被真的序列化一遍。
"""

from __future__ import annotations

import importlib
import json
from typing import Any

import pytest
from fastmcp import Client, FastMCP

from autoparts import __version__
from autoparts.infrastructure.erp import ErpClient
from autoparts.mcp import server as server_module
from autoparts.mcp.deps import build_dependencies
from autoparts.mcp.server import SERVER_NAME, create_server


def make_server() -> FastMCP:
    return create_server(build_dependencies(ErpClient("http://erp.test")))


async def payload_of(result: Any) -> dict[str, Any]:
    return json.loads(result.content[0].text)


async def test_server_exposes_tools_with_descriptions() -> None:
    async with Client(make_server()) as client:
        tools = await client.list_tools()

    names = [tool.name for tool in tools]
    assert "server_info" in names
    # 描述是模型决定「要不要调这个工具」的唯一依据，空描述等于没这个工具
    assert all(tool.description for tool in tools)


async def test_server_instructions_explain_the_envelope() -> None:
    """信封、hint、分页这些约定写在 instructions 里，模型才知道怎么读返回值。"""
    instructions = make_server().instructions or ""

    assert "hint" in instructions
    assert "error_type" in instructions
    assert "meta.total" in instructions


async def test_server_info_tool_returns_envelope() -> None:
    async with Client(make_server()) as client:
        body = await payload_of(await client.call_tool("server_info", {}))

    assert body["ok"] is True
    assert body["data"]["name"] == SERVER_NAME
    assert body["data"]["version"] == __version__
    assert body["data"]["erpBaseUrl"] == "http://erp.test"


async def test_tool_result_is_a_json_string_not_a_dict() -> None:
    """返回体必须是紧凑 JSON 字符串：MCP 的 content 是文本，dict 会被二次编码。"""
    async with Client(make_server()) as client:
        result = await client.call_tool("server_info", {})

    text = result.content[0].text
    assert text.startswith("{")
    assert "\n" not in text


async def test_unknown_tool_is_reported(monkeypatch: pytest.MonkeyPatch) -> None:
    async with Client(make_server()) as client:
        result = await client.call_tool("no_such_tool", {}, raise_on_error=False)

    assert result.is_error is True


def test_main_wires_settings_into_transport(monkeypatch: pytest.MonkeyPatch) -> None:
    """启动参数（host/port/transport）必须来自配置，不能写死。"""

    class FakeSettings:
        mcp_host = "0.0.0.0"
        mcp_port = 9123

    captured: dict[str, Any] = {}
    monkeypatch.setattr(server_module, "get_settings", lambda: FakeSettings())
    monkeypatch.setattr(FastMCP, "run", lambda self, **kwargs: captured.update(kwargs))

    server_module.main()

    assert captured == {"transport": "sse", "host": "0.0.0.0", "port": 9123}


def test_module_entrypoint_is_importable() -> None:
    """`python -m autoparts.mcp` 的入口模块必须能被导入（不能只在 __main__ 里才成立）。"""
    module = importlib.import_module("autoparts.mcp.__main__")
    assert module.main is server_module.main
