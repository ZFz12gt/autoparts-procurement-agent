"""MCP 工具接入：把 23 个工具变成 LangChain 能调的 ``BaseTool``。

一个关键事实：**工具绑在会话上**。MCP 的调用必须走一条活着的连接，所以这里用
``asynccontextmanager`` 而不是普通函数——返回的 ``BaseTool`` 只在 ``async with``
块内可用。把它写成「加载一次、全局缓存」的函数（很多项目这么干），第一个后果是
连接断了以后工具全部静默失败，第二个后果是测试之间互相污染。

连接失败分两种处理，不要混：
- ``open_tools``：抛 ``InfrastructureError``。用在启动期该失败就失败的地方。
- ``open_tools_or_empty``：降级成空列表 + 一条 warning，Agent 还能对话（无工具）。
  ERP 挂了不该让整个对话 502，模型可以说「现在查不了库存」。
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager
from typing import Any

from fastmcp import Client, FastMCP
from langchain_core.tools import BaseTool, StructuredTool

from ..shared.envelope import ToolResult, serialize
from ..shared.errors import AppError, InfrastructureError
from ..shared.log import get_logger
from .mcp_schema import args_model_from_schema

__all__ = ["MCPSource", "open_tools", "open_tools_or_empty"]

logger = get_logger(__name__)

#: 工具来源：进程内的 FastMCP 实例，或 ``http://host:port/sse`` 这样的远程地址。
MCPSource = FastMCP | str


@asynccontextmanager
async def open_tools(
    source: MCPSource,
    *,
    retries: int = 3,
    backoff: float = 0.2,
) -> AsyncIterator[list[BaseTool]]:
    """连接 MCP Server 并交出工具列表；退出时关闭连接。"""
    async with AsyncExitStack() as stack:
        yield await _load_into(stack, source, retries=retries, backoff=backoff)


async def open_tools_or_empty(
    stack: AsyncExitStack,
    source: MCPSource,
    *,
    retries: int = 3,
    backoff: float = 0.2,
) -> list[BaseTool]:
    """降级版：MCP 不可用时返回空列表，让调用方继续以「无工具模式」对话。

    ``stack`` 由调用方提供（通常是 FastAPI lifespan），连接的生命周期跟着应用走。
    """
    try:
        return await _load_into(stack, source, retries=retries, backoff=backoff)
    except AppError as exc:
        logger.warning("mcp unavailable, degraded to tool-less mode: %s", exc)
        return []


# ---------------------------------------------------------------- 内部实现


async def _load_into(
    stack: AsyncExitStack,
    source: MCPSource,
    *,
    retries: int,
    backoff: float,
) -> list[BaseTool]:
    client = await _connect(stack, source, retries=retries, backoff=backoff)
    specs = await client.list_tools()
    tools = [_wrap_tool(client, spec) for spec in specs]
    logger.info("mcp tools loaded: count=%s source=%s", len(tools), type(source).__name__)
    return tools


async def _connect(
    stack: AsyncExitStack,
    source: MCPSource,
    *,
    retries: int,
    backoff: float,
) -> Client[Any]:
    """带退避重试的连接。进程内来源不需要重试，但重试也不会伤害它。"""
    attempts = max(1, retries)
    last: Exception | None = None
    for attempt in range(attempts):
        try:
            return await stack.enter_async_context(Client(source))
        except Exception as exc:
            last = exc
            if attempt + 1 < attempts:
                logger.warning(
                    "mcp connect failed (attempt %s/%s): %s", attempt + 1, attempts, exc
                )
                await asyncio.sleep(backoff * 2**attempt)
    raise InfrastructureError(
        f"连接 MCP Server 失败（重试 {attempts} 次）：{last}",
        hint="确认 MCP Server 已启动（python -m autoparts.mcp）或检查 MCP_SSE_URL 配置",
    ) from last


def _wrap_tool(client: Client[Any], spec: Any) -> BaseTool:
    """把单个 MCP 工具包装成 LangChain 工具。返回值保持信封原文（JSON 字符串）。"""

    async def _call(**arguments: Any) -> str:
        try:
            result = await client.call_tool(spec.name, arguments)
        except Exception as exc:
            # 传输断了也要给模型一个它能读懂的回答：同一个信封、同一个 error_type 体系。
            # 否则 ToolNode 会把异常直接抛穿整个回合，用户看到的是红色报错。
            logger.warning("mcp tool %s failed: %s", spec.name, exc)
            return serialize(
                ToolResult.failure(
                    InfrastructureError(
                        f"工具 {spec.name} 调用失败：{exc}",
                        hint="多半是 MCP Server 或 ERP 不可用：可重试一次，仍失败请告知用户",
                    )
                )
            )
        return _text_of(result)

    return StructuredTool.from_function(
        coroutine=_call,
        name=spec.name,
        description=spec.description or spec.name,
        args_schema=args_model_from_schema(spec.name, _input_schema(spec)),
    )


def _input_schema(spec: Any) -> dict[str, Any]:
    # fastmcp 4 用 input_schema，旧版 MCP SDK 用 inputSchema；两个都认，避免升级即崩
    schema = getattr(spec, "input_schema", None) or spec.inputSchema
    return dict(schema or {})


def _text_of(result: Any) -> str:
    """MCP 返回的是 content 块列表；信封是纯文本，拼起来即可。"""
    blocks = getattr(result, "content", None) or ()
    texts = [block.text for block in blocks if getattr(block, "text", None)]
    return "\n".join(texts)
