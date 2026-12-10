"""MCP 工具接入的集成测试。

用进程内的 MCP Server（不监听端口），但走的是真实客户端链路：list_tools → JSON Schema
→ LangChain 工具 → call_tool → 信封字符串。真正被替换掉的只有网络。
"""

from __future__ import annotations

import json
from contextlib import AsyncExitStack
from typing import Any

import httpx
import pytest
from langchain_core.tools import BaseTool
from pydantic import ValidationError

from autoparts.agent.mcp_tools import open_tools, open_tools_or_empty
from autoparts.infrastructure.erp import ErpClient
from autoparts.infrastructure.mock_erp.app import create_app
from autoparts.mcp.deps import build_dependencies
from autoparts.mcp.server import create_server
from autoparts.shared.errors import InfrastructureError

UNREACHABLE = "http://127.0.0.1:1/sse"


async def make_server() -> Any:
    transport = httpx.ASGITransport(app=create_app())
    client = await httpx.AsyncClient(transport=transport, base_url="http://mock.erp").__aenter__()
    deps = build_dependencies(ErpClient("http://mock.erp", client=client))
    return create_server(deps)


@pytest.fixture
async def tools() -> Any:
    server = await make_server()
    async with open_tools(server) as loaded:
        yield loaded


async def test_loads_every_registered_tool(tools: list[BaseTool]) -> None:
    names = {tool.name for tool in tools}

    assert len(tools) == 24
    assert {"part_query", "order_create", "inventory_warning"} <= names
    assert all(tool.description for tool in tools)


async def test_tool_schema_keeps_nested_descriptions(tools: list[BaseTool]) -> None:
    """order_create 的明细必须是带字段说明的嵌套模型，不能退化成裸 object。"""
    tool = next(item for item in tools if item.name == "order_create")
    schema = tool.args_schema.model_json_schema()

    lines = schema["properties"]["lines"]
    assert lines["type"] == "array"
    item_def = schema["$defs"][lines["items"]["$ref"].split("/")[-1]]
    assert item_def["properties"]["part_id"]["description"] == "零部件 ID"
    assert item_def["additionalProperties"] is False


async def test_call_returns_the_envelope_as_text(tools: list[BaseTool]) -> None:
    """工具返回值就是信封 JSON 原文：模型读到的东西和契约测试断言的是同一个。"""
    part_query = next(item for item in tools if item.name == "part_query")

    payload = json.loads(await part_query.ainvoke({"id": 1}))

    assert payload["ok"] is True
    assert payload["data"]["partCode"] == "AP-1001"


async def test_failure_envelope_survives_the_adapter(tools: list[BaseTool]) -> None:
    """业务失败不走异常，而是 ok=false 的信封——适配层不能把它变成抛错。"""
    part_query = next(item for item in tools if item.name == "part_query")

    payload = json.loads(await part_query.ainvoke({"id": 9999}))

    assert payload["ok"] is False
    assert payload["error_type"] == "param"
    assert payload["hint"]


async def test_bad_argument_types_are_rejected_before_the_call(tools: list[BaseTool]) -> None:
    """参数校验前移到 LangChain 层：模型传错类型时不必等一次网络往返。"""
    part_query = next(item for item in tools if item.name == "part_query")

    with pytest.raises(ValidationError, match="valid integer"):
        await part_query.ainvoke({"id": "不是数字"})


async def test_closed_session_becomes_a_failure_envelope() -> None:
    """工具绑在会话上：``async with`` 退出后再调就是传输故障。

    这种故障也不能抛穿——适配层把它转成 system 信封，模型看到「可重试一次」而不是
    一个崩掉的回合。顺便钉住「不要做全局工具缓存」这个决定：缓存下来的工具会一直
    处于这个状态，而且静默。
    """
    server = await make_server()
    async with open_tools(server) as loaded:
        part_query = next(item for item in loaded if item.name == "part_query")

    payload = json.loads(await part_query.ainvoke({"id": 1}))

    assert payload["ok"] is False
    assert payload["error_type"] == "system"
    assert "可重试一次" in payload["hint"]


async def test_connect_failure_raises_infrastructure_error() -> None:
    with pytest.raises(InfrastructureError) as excinfo:
        async with open_tools(UNREACHABLE, retries=1, backoff=0):
            pass

    assert excinfo.value.hint  # 告诉人去看 MCP_SSE_URL / 服务是否起来


async def test_degraded_mode_returns_no_tools() -> None:
    """MCP 挂了也要能对话：降级成空工具列表，而不是把异常抛给用户。"""
    async with AsyncExitStack() as stack:
        loaded = await open_tools_or_empty(stack, UNREACHABLE, retries=1, backoff=0)

    assert loaded == []


async def test_connect_retries_before_giving_up() -> None:
    """一次失败不足以判定「ERP 挂了」：先退避重试，再把重试次数写进错误里。"""
    with pytest.raises(InfrastructureError, match="重试 2 次"):
        async with open_tools(UNREACHABLE, retries=2, backoff=0):
            pass
