"""最小 Agent 装配：模型 + 23 个工具 + 系统提示词（prompts/main.md），没有任何中间件。

这一版故意保持最小：先确认「模型会不会真的去调工具、调用结果能不能回到它手里」，
再往上叠四阶段状态机、评审、审批。反过来做的话，出问题时你分不清是 Harness 错了
还是 Agent 根本没跑通。

用 langchain 的 ``create_agent``（底层是 langgraph）而不是自己写循环：工具调用→回填→
再调用的循环看着简单，但「模型一次要求调 3 个工具」「工具抛异常」「没有工具可用」这些
分支手写很容易漏。更重要的是它自带 ``middleware`` 位——Phase 4 的四阶段状态机、评审门、
上下文注入全都挂在那里，不用回头重构主循环。
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from langchain.agents import create_agent
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage
from langchain_core.tools import BaseTool
from langgraph.graph.state import CompiledStateGraph

from ..shared.errors import BusinessError
from .llm import get_tool_model
from .prompts import load_prompt

__all__ = ["AgentRuntime", "ask", "build_agent"]


@dataclass(frozen=True, slots=True)
class AgentRuntime:
    """一次装配的产物。工具与图都不可变，可被并发使用。"""

    graph: CompiledStateGraph[Any, Any, Any, Any]
    tools: tuple[BaseTool, ...]


def build_agent(
    tools: Sequence[BaseTool],
    *,
    model: BaseChatModel | None = None,
    prompt: str | None = None,
) -> AgentRuntime:
    """装配 Agent。模型与提示词都可注入（测试用），默认取配置与 prompts/main.md。"""
    resolved = model or get_tool_model()
    graph = create_agent(
        resolved,
        list(tools),
        system_prompt=prompt if prompt is not None else load_prompt(),
        name="autoparts-agent",
    )
    return AgentRuntime(graph=graph, tools=tuple(tools))


async def ask(
    runtime: AgentRuntime,
    question: str,
    *,
    history: Sequence[BaseMessage] = (),
) -> str:
    """跑一轮对话，返回最终回答（不含工具调用过程的中间消息）。"""
    state = await runtime.graph.ainvoke({"messages": [*history, HumanMessage(question)]})
    return _final_text(state["messages"])


def _final_text(messages: Sequence[BaseMessage]) -> str:
    for message in reversed(messages):
        if isinstance(message, AIMessage):
            text = _content_to_text(message.content)
            if text:
                return text
    raise BusinessError(
        "模型没有给出任何回答",
        hint="可能是提示词或工具返回为空导致的空回复；查看该次请求的日志",
    )


def _content_to_text(content: Any) -> str:
    """LangChain 的 content 可能是字符串，也可能是内容块列表。"""
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, list):
        parts = [
            block.get("text", "") if isinstance(block, dict) else str(block) for block in content
        ]
        return "".join(parts).strip()
    return ""
