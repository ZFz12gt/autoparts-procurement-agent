"""子 Agent 委派：工具权限、结果回传、失败路径。

最重要的断言是「子 Agent 拿不到写工具」——那是安全边界，不是优化。
审批中间件挂在主图的工具调用上，子图没有；能写就绕过审批。
"""

from __future__ import annotations

from typing import Any

import pytest
from langchain_core.messages import AIMessage, HumanMessage
from langchain_core.tools import BaseTool, tool

from autoparts.agent.harness.approval import APPROVAL_TOOLS
from autoparts.agent.subagents import (
    ANALYST_PROMPT,
    DELEGATE_TOOL,
    build_delegate_tool,
    read_only_subset,
)
from autoparts.shared.errors import BusinessError
from fakes import ScriptedChatModel


def make_tool(name: str) -> BaseTool:
    @tool(name)
    def _tool(**kwargs: Any) -> str:
        """假工具。"""
        return "ok"

    return _tool


@pytest.fixture
def tools() -> list[BaseTool]:
    return [
        make_tool("part_query"),
        make_tool("inventory_warning"),
        make_tool("order_create"),
        make_tool("order_set_status"),
        make_tool("ask_missing_fields"),
    ]


def test_write_tools_are_filtered_out(tools: list[BaseTool]) -> None:
    names = {item.name for item in read_only_subset(tools)}

    assert names == {"part_query", "inventory_warning", "ask_missing_fields"}
    assert names & APPROVAL_TOOLS == set()


def test_filter_is_derived_not_handwritten() -> None:
    """新增写工具时应该自动被排除——所以过滤结果必须等于「全部 - 审批白名单」。"""
    tools = [make_tool(name) for name in sorted(APPROVAL_TOOLS)]

    assert read_only_subset(tools) == []


def test_delegate_tool_is_registered_under_its_public_name(tools: list[BaseTool]) -> None:
    delegate = build_delegate_tool(tools, model=ScriptedChatModel(responses=[]))

    assert delegate.name == DELEGATE_TOOL


def test_delegate_description_says_it_cannot_write(tools: list[BaseTool]) -> None:
    """模型看的是描述：得让它知道「写操作交给我是没用的」。"""
    delegate = build_delegate_tool(tools, model=ScriptedChatModel(responses=[]))

    assert "不能下单" in (delegate.description or "")


async def test_delegate_returns_the_subagent_answer(tools: list[BaseTool]) -> None:
    model = ScriptedChatModel(responses=[AIMessage(content="本月采购总额 2119 元，共 3 单。")])
    delegate = build_delegate_tool(tools, model=model)

    result = await delegate.ainvoke({"task": "统计本月采购总额"})

    assert "2119" in str(result)


async def test_subagent_only_sees_read_tools(tools: list[BaseTool]) -> None:
    """子图绑定的工具表里不能有写工具——这是「绕过审批」的唯一入口。"""
    model = ScriptedChatModel(responses=[AIMessage(content="结论")])
    delegate = build_delegate_tool(tools, model=model)

    await delegate.ainvoke({"task": "看看库存"})

    bound = {item.name for item in model.bound_tools}
    assert bound & APPROVAL_TOOLS == set()
    assert "part_query" in bound


async def test_subagent_does_not_get_the_delegate_tool(tools: list[BaseTool]) -> None:
    """不许递归：子 Agent 手里没有委派工具。"""
    model = ScriptedChatModel(responses=[AIMessage(content="结论")])
    delegate = build_delegate_tool(tools, model=model)

    await delegate.ainvoke({"task": "看看库存"})

    assert DELEGATE_TOOL not in {item.name for item in model.bound_tools}


async def test_subagent_with_no_answer_raises_with_hint(tools: list[BaseTool]) -> None:
    model = ScriptedChatModel(responses=[AIMessage(content="   ")])
    delegate = build_delegate_tool(tools, model=model)

    with pytest.raises(BusinessError) as excinfo:
        await delegate.ainvoke({"task": "统计一下"})

    assert excinfo.value.to_dict()["hint"]


async def test_subagent_prompt_carries_the_number_rule(tools: list[BaseTool]) -> None:
    """子 Agent 的提示词必须重申「数字只能来自工具」，否则它会开始估算。"""
    model = ScriptedChatModel(responses=[AIMessage(content="结论")])
    delegate = build_delegate_tool(tools, model=model)

    await delegate.ainvoke({"task": "看看库存"})

    system = str(model.calls[0][0].content)
    assert "必须来自工具" in system
    assert system.startswith(ANALYST_PROMPT[:12])


async def test_subagent_answer_in_content_blocks_is_joined(tools: list[BaseTool]) -> None:
    """有的模型回的是内容块列表：拼成文本再返回，不能变成 "[object Object]"。"""
    blocks = [{"type": "text", "text": "共 3 单"}, {"type": "text", "text": "，2119 元"}]
    model = ScriptedChatModel(responses=[AIMessage(content=blocks)])
    delegate = build_delegate_tool(tools, model=model)

    assert await delegate.ainvoke({"task": "统计"}) == "共 3 单，2119 元"


def test_final_text_skips_empty_and_takes_the_last_answer() -> None:
    """中间可能有空消息（只有 tool_calls）：要取最后一条有文字的，而不是第一条。"""
    from autoparts.agent.subagents import _final_text

    messages = [
        HumanMessage(content="统计一下"),
        AIMessage(content="草稿结论"),
        AIMessage(content=""),
        AIMessage(content="最终结论：3 单"),
    ]

    assert _final_text(messages) == "最终结论：3 单"


def test_final_text_is_empty_when_no_answer_exists() -> None:
    from autoparts.agent.subagents import _final_text

    assert _final_text([AIMessage(content="   ")]) == ""


def test_final_text_ignores_blank_content_blocks() -> None:
    """内容块里只有空白：不算答案，继续往前找。"""
    from autoparts.agent.subagents import _final_text

    messages = [
        AIMessage(content="真正结论"),
        AIMessage(content=[{"type": "text", "text": "  "}]),
    ]

    assert _final_text(messages) == "真正结论"
