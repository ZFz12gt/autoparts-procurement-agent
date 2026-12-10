"""最小 Agent 装配的行为测试。

用脚本化假模型，所以「模型会不会调工具」这件事被完全控制住了：可以精确断言
第几次模型调用看到了什么消息。真模型测不了这个——同一个问题两次跑法可能不同。
"""

from __future__ import annotations

from typing import Any

import pytest
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.tools import StructuredTool

from autoparts.agent.prompts import load_prompt
from autoparts.agent.runtime import ask, build_agent
from autoparts.shared.errors import BusinessError

# tests/ 不是包，pytest 会把 tests/ 目录塞进 sys.path，所以这里直接 import
from fakes import ScriptedChatModel


def make_tool() -> tuple[StructuredTool, list[dict[str, Any]]]:
    calls: list[dict[str, Any]] = []

    async def _query(keyword: str) -> str:
        calls.append({"keyword": keyword})
        return '{"ok":true,"data":{"total":3}}'

    tool = StructuredTool.from_function(
        coroutine=_query,
        name="part_search",
        description="按品名搜索零部件",
        args_schema=None,
    )
    return tool, calls


def tool_call(name: str, args: dict[str, Any], call_id: str = "call-1") -> dict[str, Any]:
    return {"name": name, "args": args, "id": call_id, "type": "tool_call"}


async def test_answers_without_using_tools() -> None:
    model = ScriptedChatModel(responses=[AIMessage(content="你好，我是采购助手。")])
    runtime = build_agent([], model=model)

    assert await ask(runtime, "你是谁") == "你好，我是采购助手。"
    assert model.calls[0][-1] == HumanMessage("你是谁")


async def test_system_prompt_is_sent_first() -> None:
    model = ScriptedChatModel(responses=[AIMessage(content="收到")])
    await ask(build_agent([], model=model), "在吗")

    first = model.calls[0][0]
    assert first.type == "system"
    assert "先查再答" in str(first.content)


async def test_custom_prompt_replaces_the_default() -> None:
    model = ScriptedChatModel(responses=[AIMessage(content="好")])
    await ask(build_agent([], model=model, prompt="只有这句话"), "在吗")

    assert model.calls[0][0].content == "只有这句话"


async def test_tool_call_is_executed_and_result_is_fed_back() -> None:
    """这是整条链路的命门：工具真的被调用，结果真的回到模型手里。"""
    tool, calls = make_tool()
    model = ScriptedChatModel(
        responses=[
            AIMessage(content="", tool_calls=[tool_call("part_search", {"keyword": "机油"})]),
            AIMessage(content="机油相关零部件共 3 条。"),
        ]
    )

    answer = await ask(build_agent([tool], model=model), "查一下机油")

    assert answer == "机油相关零部件共 3 条。"
    assert calls == [{"keyword": "机油"}]
    tool_messages = [message for message in model.calls[1] if isinstance(message, ToolMessage)]
    assert tool_messages, "模型第二次调用时必须能看见工具返回"
    assert '"total":3' in str(tool_messages[0].content)


async def test_failure_envelope_is_fed_back_verbatim() -> None:
    """业务失败不是异常，而是一封信封：模型必须原样看到 error_type 与 hint。

    MCP 工具永远不会抛异常（连传输故障都会在适配层转成 require 信封），所以这里
    模拟的是最常见的失败形态——ok=false + hint。
    """
    failed = '{"ok":false,"error_type":"business","hint":"先查真实库存再出库"}'

    async def _refuse() -> str:
        return failed

    tool = StructuredTool.from_function(
        coroutine=_refuse, name="inventory_outbound", description="出库", args_schema=None
    )
    model = ScriptedChatModel(
        responses=[
            AIMessage(content="", tool_calls=[tool_call("inventory_outbound", {})]),
            AIMessage(content="库存不够，先核实再出库。"),
        ]
    )

    answer = await ask(build_agent([tool], model=model), "出库 100 件")

    assert "先核实" in answer
    tool_messages = [m for m in model.calls[1] if isinstance(m, ToolMessage)]
    assert "business" in str(tool_messages[0].content)
    assert "先查真实库存" in str(tool_messages[0].content)


async def test_history_is_passed_through() -> None:
    """多轮对话靠 history 传进来：Agent 自己不保存状态。"""
    model = ScriptedChatModel(responses=[AIMessage(content="还是 3 条")])
    history = [HumanMessage("查机油"), AIMessage("共 3 条")]

    await ask(build_agent([], model=model), "那价格呢", history=history)

    assert [m.content for m in model.calls[0][1:]] == ["查机油", "共 3 条", "那价格呢"]


async def test_empty_answer_is_reported_as_business_error() -> None:
    model = ScriptedChatModel(responses=[AIMessage(content="   ")])

    with pytest.raises(BusinessError) as excinfo:
        await ask(build_agent([], model=model), "在吗")

    assert excinfo.value.hint


async def test_content_blocks_are_flattened() -> None:
    """Anthropic 风格的内容块列表也要能读出文本。"""
    message = AIMessage(
        content=[{"type": "text", "text": "结论："}, {"type": "text", "text": "3 条"}]
    )
    model = ScriptedChatModel(responses=[message])

    assert await ask(build_agent([], model=model), "查") == "结论：3 条"


def test_default_prompt_comes_from_the_repository_file() -> None:
    """提示词来自 prompts/main.md，且必须解释 ok/error_type/hint。

    这三个词是模型唯一能看到的失败信息；提示词里不提，它就会把 ok=false 当空结果用。
    """
    prompt = load_prompt()

    assert "hint" in prompt
    assert "error_type" in prompt
    assert "meta.truncated" in prompt
