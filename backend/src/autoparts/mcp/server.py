"""MCP Server 入口：创建实例、注册工具、启动。

注册顺序即 C15-C18 的接入顺序。每个工具模块只做一件事：把仓储能力翻译成
「模型能用的工具」——参数校验、信封、预算都不在它们里面。
"""

from __future__ import annotations

from fastmcp import FastMCP

from ..settings import get_settings
from ..shared.envelope import configure_budget, configure_dump_dir
from .deps import Dependencies, get_dependencies
from .diagnostics import register_diagnostics
from .tools.inventory_tools import register_inventory_tools
from .tools.order_tools import register_order_tools
from .tools.part_tools import register_part_tools
from .tools.supplier_tools import register_supplier_tools

__all__ = ["SERVER_NAME", "create_server", "main"]

SERVER_NAME = "autoparts-mcp"

INSTRUCTIONS = """\
汽车零部件采购系统的数据访问层，23 个工具覆盖零部件、供应商、库存、采购订单。

使用约定：
1. 所有工具返回统一信封 {ok, code, error_type, message, hint, data, meta, artifacts}。
   ``ok=false`` 时先读 ``hint``，它写着下一步该做什么；
   ``error_type`` 为 param / business / system，分别对应「改参数」「先查真实数据」
   「可重试一次，否则告知用户」。
2. 列表类工具一律分页，``meta.total`` 是筛选后的总数。结果被截断时 ``meta.truncated``
   为 true 且 ``hint`` 会提示翻页——不要假设已经看到全部数据。
   截断时 ``artifacts`` 里有全量结果的落盘路径（没这个字段就说明 data 就是全量）。
3. 写操作（订单创建 / 修改 / 状态变更）需要人工审批，工具本身不做审批；
   调用方会在执行前被中断。
"""


def create_server(dependencies: Dependencies | None = None) -> FastMCP:
    """创建 MCP Server。传 dependencies 可以接管数据源（测试、演示）。"""
    deps = dependencies or get_dependencies()
    server = FastMCP(name=SERVER_NAME, instructions=INSTRUCTIONS)

    register_diagnostics(server, deps)
    register_part_tools(server, deps)
    register_supplier_tools(server, deps)
    register_inventory_tools(server, deps)
    register_order_tools(server, deps)

    return server


def main() -> None:
    settings = get_settings()
    # 超预算结果的落盘目录必须在产出信封的进程里配：MCP Server 单独跑时由这里设，
    # 进程内直连时由 API 的 lifespan 设（``api/app.py``）。
    configure_dump_dir(settings.tool_result_dump_dir)
    # 输出预算同理：MCP Server 与 API 两个进程各自要配，默认值在 envelope.Budget
    configure_budget(settings.tool_result_max_tokens, settings.tool_result_max_chars)
    server = create_server()
    server.run(transport="sse", host=settings.mcp_host, port=settings.mcp_port)
