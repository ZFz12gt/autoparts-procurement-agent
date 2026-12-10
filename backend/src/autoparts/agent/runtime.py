"""最小 Agent 装配：模型 + 23 个工具 + 系统提示词，没有任何中间件。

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

__all__ = ["SYSTEM_PROMPT", "AgentRuntime", "ask", "build_agent"]

SYSTEM_PROMPT = """\
你是汽车零部件采购助手。你能查询零部件、供应商、库存和采购订单，并在需要时创建或
修改它们（写操作需要人工审批）。

工作方式：
1. 先查再答。数字必须来自工具返回，不要凭经验估算库存、价格、交期。
2. 工具返回 {"ok": false} 时先读 hint：hint 是给你的下一步提示，按它换参数或换工具。
   error_type 为 param 表示参数你写错了，business 表示业务拒绝（先查真实数据），
   system 表示依赖故障（最多重试一次）。
3. 列表结果被截断（meta.truncated 为 true）时继续翻页，不要假设已经拿到全部数据。
4. 涉及金额时保留两位小数，并说明它来自哪张单/哪个件。
5. 信息不足就问，不要编造零部件 ID、订单号或供应商。

回答用中文，先给结论，再给依据（数字 + 来源）。"""


@dataclass(frozen=True, slots=True)
class AgentRuntime:
    """一次装配的产物。工具与图都不可变，可被并发使用。"""

    graph: CompiledStateGraph[Any, Any, Any, Any]
    tools: tuple[BaseTool, ...]


def build_agent(
    tools: Sequence[BaseTool],
    *,
    model: BaseChatModel | None = None,
    prompt: str = SYSTEM_PROMPT,
) -> AgentRuntime:
    """装配 Agent。模型可注入（测试用假模型，生产用 get_tool_model）。"""
    resolved = model or get_tool_model()
    graph = create_agent(
        resolved,
        list(tools),
        system_prompt=prompt,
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
