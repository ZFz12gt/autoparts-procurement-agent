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
from pathlib import Path
from typing import Any

import yaml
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
    "SubAgentSpec",
    "build_delegate_tool",
    "default_subagents",
    "load_subagents",
    "read_only_subset",
    "subagent_tools",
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
class SubAgentSpec:
    """一个子 Agent 的声明。用 YAML 写而不是写死代码：

    提示词与「能用哪些工具」都是会变的东西，改它们不该要求人先读懂 Python。
    但**白名单仍然由代码强制**——YAML 只能在这个上限里挑，不能扩大权限。
    """

    name: str
    description: str
    prompt: str
    #: 允许使用的工具名前缀（例如 "part_"）；空表示「所有只读工具」
    allow: tuple[str, ...] = ()
    max_turns: int = 6


def read_only_subset(tools: Sequence[BaseTool]) -> list[BaseTool]:
    """只留不写数据的工具。

    按 ``APPROVAL_TOOLS``（写操作白名单）反推，而不是手写一份：新增写工具时，
    它会自动被排除——这正是「安全边界跟着代码走，不跟着记性走」。
    """
    return [tool for tool in tools if tool.name not in APPROVAL_TOOLS]


def default_subagents() -> tuple[SubAgentSpec, ...]:
    """没有 YAML 时的内置声明：一个分析助手，和以前一样。"""
    return (
        SubAgentSpec(
            name="procurement-analyst",
            description="多步统计与趋势分析（只读）",
            prompt=ANALYST_PROMPT,
            allow=(),
        ),
    )


def load_subagents(directory: Path) -> tuple[SubAgentSpec, ...]:
    """读目录下的 YAML 声明。读坏了只跳过那一份，并用内置声明兜底。

    只跳过不报错：子 Agent 是增强，不该让进程起不来。
    """
    if not directory.is_dir():
        logger.info("subagents 目录不存在，使用内置声明：%s", directory)
        return default_subagents()

    specs: list[SubAgentSpec] = []
    for path in sorted(directory.glob("*.yaml")):
        try:
            meta = yaml.safe_load(path.read_text(encoding="utf-8"))
        except (OSError, yaml.YAMLError) as exc:
            logger.error("子 Agent 声明读取失败，跳过：%s（%s）", path.name, exc)
            continue
        spec = _to_spec(meta, path.stem)
        if spec is None:
            logger.error("子 Agent 声明格式不对，跳过：%s", path.name)
            continue
        specs.append(spec)
    return tuple(specs) or default_subagents()


def _to_spec(meta: object, stem: str) -> SubAgentSpec | None:
    if not isinstance(meta, dict):
        return None
    name = str(meta.get("name") or stem).strip()
    prompt = str(meta.get("prompt") or "").strip()
    if not name or not prompt:
        return None
    allow = meta.get("allow") or []
    if not isinstance(allow, list):
        return None
    turns = meta.get("max_turns", 6)
    return SubAgentSpec(
        name=name,
        description=str(meta.get("description") or "").strip() or name,
        prompt=prompt,
        allow=tuple(str(item) for item in allow),
        max_turns=int(turns) if isinstance(turns, int) and turns > 0 else 6,
    )


def subagent_tools(tools: Sequence[BaseTool], spec: SubAgentSpec) -> list[BaseTool]:
    """只读工具 + 该子 Agent 声明的范围。两层都过才给它——
    第一层是安全边界（写工具永远不给），第二层是职责边界（分析助手不需要供应商工具）。"""
    read_only = read_only_subset(tools)
    if not spec.allow:
        return read_only
    return [
        tool
        for tool in read_only
        if any(tool.name == prefix or tool.name.startswith(prefix) for prefix in spec.allow)
    ]


def build_delegate_tool(
    tools: Sequence[BaseTool],
    *,
    model: BaseChatModel,
    specs: Sequence[SubAgentSpec] | None = None,
) -> BaseTool:
    """造一个委派工具。图在装配时按子 Agent 各建一张（图不可变，建一次就复用）。"""
    resolved = tuple(specs) if specs else default_subagents()
    graphs: dict[str, Any] = {}
    for spec in resolved:
        graphs[spec.name] = create_agent(
            model,
            subagent_tools(tools, spec),
            system_prompt=spec.prompt,
            name=f"autoparts-{spec.name}",
        )
    catalogue = {spec.name: spec for spec in resolved}
    menu = "、".join(f"{spec.name}（{spec.description}）" for spec in resolved)

    @tool(DELEGATE_TOOL)
    async def delegate(task: str, agent: str = resolved[0].name) -> str:
        """把需要多步查询/统计的问题交给子 Agent，它只读、不能下单。

        适合：趋势、对比、按条件筛选后汇总（「这个月哪些件采购最多」）。
        不适合：单个字段的查询（自己查更快），以及任何写操作（它没有权限）。
        """
        spec = catalogue.get(agent.strip())
        if spec is None:
            raise BusinessError(
                f"没有这个子 Agent：{agent}",
                hint=f"可用的有：{menu}",
            )
        result = await graphs[spec.name].ainvoke(
            {"messages": [HumanMessage(content=task)]},
            # 递归上限兜底：子 Agent 内部工具调用失控时，宁可报错也不要烧钱
            config={"recursion_limit": spec.max_turns * 2},
        )
        text = _final_text(result.get("messages", []))
        if not text:
            raise BusinessError(
                "子 Agent 没有给出结论",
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
