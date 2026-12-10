"""子 Agent 委派：把「需要多步统计」的问题交给一个专门的分析助手。

为什么要分子 Agent，而不是让主 Agent 一路做下去：
1. **上下文**。分析一个月的采购明细要拉几百行，塞进主对话会一直占用预算，
   之后每一轮都在为这几百行付钱。子 Agent 消化完只回一段结论。
2. **权限**。子 Agent 只给只读工具**这是安全边界**，不是优化。审批中间件挂在主图的
   工具调用上，子图没有——如果子 Agent 能拿到写工具，就等于绕过了人工审批。
   所以 ``read_only_subset`` 是按审批白名单反推的，不是手写的清单。

不做的：不做层级递归（子 Agent 不能再委派）。递归的深度限制、超时、成本上限都会
变成新的坑，而这里的收益只是「更花哨」。
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from langchain.agents import create_agent
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, HumanMessage
from langchain_core.tools import BaseTool, tool

from ..shared.errors import BusinessError
from ..shared.log import get_logger
from .harness.approval import APPROVAL_TOOLS

__all__ = [
    "ANALYST_PROMPT",
    "DELEGATE_TOOL",
    "SubAgent",
    "build_delegate_tool",
    "read_only_subset",
]

logger = get_logger(__name__)

#: 主 Agent 看到的工具名。子 Agent 内部不许再委派，所以这个名字不会出现在它的工具表里。
DELEGATE_TOOL = "analyze_with_subagent"

ANALYST_PROMPT = """你是采购数据分析助手。你只做分析和查证，不下单、不改数据。

规则：
- 任何数字都必须来自工具返回，不能凭印象给；
- 结论先给一句，再给依据；依据里写清用了哪个工具、查到什么；
- 数据不足就直说缺什么，不要用「大约」「可能」把空缺糊过去；
- 回答控制在 300 字以内，你的输出会被主助手引用。
"""


@dataclass(frozen=True, slots=True)
class SubAgent:
    """一个子 Agent 的定义。工具按名字白名单收紧，不按黑名单放行。"""

    name: str
    description: str
    prompt: str
    tool_names: frozenset[str]


def read_only_subset(tools: Sequence[BaseTool]) -> list[BaseTool]:
    """只留不写数据的工具。

    按 ``APPROVAL_TOOLS``（写操作白名单）反推，而不是手写一份：新增写工具时，
    它会自动被排除——这正是「安全边界跟着代码走，不跟着记性走」。
    """
    return [tool for tool in tools if tool.name not in APPROVAL_TOOLS]


def build_delegate_tool(
    tools: Sequence[BaseTool],
    *,
    model: BaseChatModel,
    max_turns: int = 6,
) -> BaseTool:
    """造一个「交给分析助手」的工具。每次调用新建一个子图（图是不可变对象，建一次就够）。"""
    allowed = read_only_subset(tools)
    graph = create_agent(
        model,
        allowed,
        system_prompt=ANALYST_PROMPT,
        name="autoparts-analyst",
    )

    @tool(DELEGATE_TOOL)
    async def delegate(task: str) -> str:
        """把需要多次查询/统计的问题交给分析助手，它只读、不能下单。

        适合：趋势、对比、按条件筛选后汇总（「这个月哪些件采购最多」）。
        不适合：单个字段的查询（自己查更快），以及任何写操作（它没有权限）。
        """
        result = await graph.ainvoke(
            {"messages": [HumanMessage(content=task)]},
            # 递归上限兜底：子 Agent 内部工具调用次数失控时，宁可报错也不要烧钱
            config={"recursion_limit": max_turns * 2},
        )
        text = _final_text(result.get("messages", []))
        if not text:
            raise BusinessError(
                "分析助手没有给出结论",
                hint="把问题拆小一点再问，或者直接查需要的工具",
            )
        return text

    return delegate


def _final_text(messages: Sequence[Any]) -> str:
    for message in reversed(messages):
        if isinstance(message, AIMessage):
            content = message.content
            if isinstance(content, str) and content.strip():
                return content.strip()
            if isinstance(content, list):
                joined = "".join(
                    str(block.get("text", "")) if isinstance(block, dict) else str(block)
                    for block in content
                ).strip()
                if joined:
                    return joined
    return ""
