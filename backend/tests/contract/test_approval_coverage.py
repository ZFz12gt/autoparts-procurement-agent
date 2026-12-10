"""审批覆盖度审计。

这道测试守的是一条安全边界：**凡是写了 ERP 的工具，都必须在审批白名单里**。

写它的原因很具体：HITL 上线后新增一个写工具，只要忘了往 APPROVAL_TOOLS 里加一行，
审批就静默失效——功能照常工作，日志一片正常，只有审单的人偶尔发现「怎么直接建单了」。
这种漏不会有任何报错，只能靠「工具描述 vs 白名单」的对照把它逼出来。

约定的双向性：
- 描述里说自己是写操作的工具 → 必须在白名单；
- 白名单里的每个工具 → 必须真实存在，且描述里提到审批（模型据此预期会被中断）。
"""

from __future__ import annotations

from fastmcp import Client, FastMCP

from autoparts.agent.harness.approval import APPROVAL_TOOLS
from autoparts.agent.harness.forms import interaction_tools

WRITE_MARKER = "写操作"
APPROVAL_MARKER = "审批"


async def tool_docs(mcp_server: FastMCP) -> dict[str, str]:
    async with Client(mcp_server) as client:
        tools = await client.list_tools()
    return {tool.name: tool.description or "" for tool in tools}


async def test_every_write_tool_is_behind_approval(mcp_server: FastMCP) -> None:
    """漏掉一个写工具的审批 = 一次无人确认的改库。"""
    docs = await tool_docs(mcp_server)

    declared = {name for name, text in docs.items() if WRITE_MARKER in text}
    unguarded = declared - APPROVAL_TOOLS

    assert not unguarded, f"这些工具自称写操作却没有审批：{sorted(unguarded)}"


async def test_every_approved_tool_says_so(mcp_server: FastMCP) -> None:
    """白名单里的工具必须在描述里提到审批：模型要知道这一步会停下来等人。"""
    docs = await tool_docs(mcp_server)

    missing = {
        name
        for name in APPROVAL_TOOLS
        if name in docs and APPROVAL_MARKER not in docs[name]
    }

    assert not missing, f"这些工具会弹审批，但描述里没说：{sorted(missing)}"


async def test_whitelist_has_no_ghost_entries(mcp_server: FastMCP) -> None:
    """白名单里写错名字不会报错，只会让真正的写工具裸奔。"""
    docs = await tool_docs(mcp_server)

    ghosts = APPROVAL_TOOLS - set(docs)

    assert not ghosts, f"白名单里有不存在的工具：{sorted(ghosts)}"


async def test_read_tools_are_not_blocked(mcp_server: FastMCP) -> None:
    """反方向也要守：只读工具被误加进白名单，等于每次查询都弹一张卡。"""
    docs = await tool_docs(mcp_server)

    read_tools = {name for name, text in docs.items() if WRITE_MARKER not in text}
    wrongly_blocked = read_tools & APPROVAL_TOOLS

    assert not wrongly_blocked, f"这些只读工具被要求审批：{sorted(wrongly_blocked)}"


async def test_audit_covers_the_whole_surface(mcp_server: FastMCP) -> None:
    """数字对齐：23 个业务工具里 8 个写、15 个读。变了就该有人看一眼。"""
    docs = await tool_docs(mcp_server)
    business = {name for name in docs if name != "server_info"}

    assert len(business) == 23
    assert len(business & APPROVAL_TOOLS) == 8
    assert len(business - APPROVAL_TOOLS) == 15


def test_interaction_tools_never_need_approval() -> None:
    """交互工具（补全表单）不改数据，一次都不该拦。"""
    assert {tool.name for tool in interaction_tools()} & APPROVAL_TOOLS == set()
