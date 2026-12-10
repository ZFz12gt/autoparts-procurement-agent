"""诊断类工具：确认这个 MCP Server 到底连的是哪个 ERP。

为什么值得一个工具：部署时最常见的故障是「MCP 起来了，但连的是本机假 ERP 而不是
生产 ERP」。让模型（或人）能一句话问出来，比翻日志快得多。
"""

from __future__ import annotations

from typing import Any

from fastmcp import FastMCP

from .. import __version__
from ..shared.envelope import ToolResult, envelope
from .deps import Dependencies

__all__ = ["register_diagnostics"]


def register_diagnostics(server: FastMCP, deps: Dependencies) -> None:
    @server.tool()
    @envelope
    async def server_info() -> ToolResult:
        """查询 MCP Server 自身的版本与所连接的 ERP 地址（排障用）。"""
        info: dict[str, Any] = {
            "name": "autoparts-mcp",
            "version": __version__,
            "erpBaseUrl": str(deps.client.base_url),
        }
        return ToolResult.success(info)
