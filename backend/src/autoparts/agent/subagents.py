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
    "SUBAGENT_DENIED",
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

#: 除了写工具之外还要藏起来的工具：它们不改 ERP，但**子 Agent 不该动全局状态**。
#: - ``remember`` / ``write_todos``：子图的 state 与主图不共享，写了等于丢掉；
#: - ``ask_missing_fields``：子 Agent 的输出会被主 Agent 引用，它问不了用户；
#: - ``run_python`` / ``run_skill`` / ``run_workspace_file``：开销大且会失败，
#:   让子图去跑等于把「子任务失败」变成一个很难解释的空结论。
SUBAGENT_DENIED: frozenset[str] = frozenset(
    {
        DELEGATE_TOOL,  # 不做层级递归
        "remember",
        "write_todos",
        "ask_missing_fields",
        "run_python",
        "run_skill",
        "run_workspace_file",
        "write_workspace_file",
    }
)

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
    #: 输出必须包含的小节（来自 ``output_format.sections``）。
    #: 子 Agent 的结论会被主 Agent 直接引用，没约束时它常常只给一句结论、不给出处。
    sections: tuple[str, ...] = ()
    #: 委派时**必须**传达的上下文（来自 ``context_protocol.input_context``）。
    #: 缺了这些，子 Agent 只能猜「给谁查的」「查什么范围」。
    context_fields: tuple[str, ...] = ()

    @property
    def system_prompt(self) -> str:
        """正文 + 输出契约 + 上下文说明。拼好的提示词在装配时算一次就够。"""
        parts = [self.prompt.rstrip()]
        if self.sections:
            bullet = "\n".join(f"- {name}" for name in self.sections)
            parts.append(
                "## 输出契约（必须严格遵守）\n"
                f"回答里必须出现以下小节，缺一个都算不合格：\n{bullet}"
            )
        if self.context_fields:
            bullet = "、".join(self.context_fields)
            parts.append(
                "## 上下文\n"
                f"委派时会给你这些信息：{bullet}。已经给出的字段直接用，不要再问。"
            )
        return "\n\n".join(parts) + "\n"


def read_only_subset(tools: Sequence[BaseTool]) -> list[BaseTool]:
    """只留不写数据、也不动全局状态的工具。

    按 ``APPROVAL_TOOLS``（写操作白名单）反推，而不是手写一份：新增写工具时，
    它会自动被排除——这正是「安全边界跟着代码走，不跟着记性走」。
    ``SUBAGENT_DENIED`` 再补上那些不改 ERP 但子图用不了的工具。
    """
    return [
        tool
        for tool in tools
        if tool.name not in APPROVAL_TOOLS and tool.name not in SUBAGENT_DENIED
    ]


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
        sections=_output_sections(meta.get("output_format")),
        context_fields=_context_fields(meta.get("context_protocol")),
    )


def _output_sections(value: object) -> tuple[str, ...]:
    """``output_format.sections``。写成 mapping 时取它的 sections 键，也接受直接给列表。"""
    if isinstance(value, dict):
        value = value.get("sections")
    if not isinstance(value, list):
        return ()
    return tuple(str(item).strip() for item in value if str(item).strip())


def _context_fields(value: object) -> tuple[str, ...]:
    """``context_protocol.input_context``。每条可以写成字符串或 {field: ...}。"""
    if isinstance(value, dict):
        value = value.get("input_context")
    if not isinstance(value, list):
        return ()
    fields: list[str] = []
    for item in value:
        name = item.get("field") if isinstance(item, dict) else item
        if name is not None and str(name).strip():
            fields.append(str(name).strip())
    return tuple(fields)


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
            system_prompt=spec.system_prompt,
            name=f"autoparts-{spec.name}",
        )
    catalogue = {spec.name: spec for spec in resolved}
    menu = "、".join(f"{spec.name}（{spec.description}）" for spec in resolved)

    @tool(DELEGATE_TOOL)
    async def delegate(
        task: str,
        agent: str = resolved[0].name,
        context: dict[str, Any] | None = None,
    ) -> str:
        """把需要多步查询/统计的问题交给子 Agent，它只读、不能下单。

        适合：趋势、对比、按条件筛选后汇总（「这个月哪些件采购最多」）。
        不适合：单个字段的查询（自己查更快），以及任何写操作（它没有权限）。

        ``context`` 是子 Agent 需要的上下文（用户身份、数据范围、已查到的事实）。
        不传的话它会在一个空白背景里做分析，结论往往答非所问。
        """
        spec = catalogue.get(agent.strip())
        if spec is None:
            raise BusinessError(
                f"没有这个子 Agent：{agent}",
                hint=f"可用的有：{menu}",
            )
        result = await graphs[spec.name].ainvoke(
            {"messages": [HumanMessage(content=_compose_task(spec, task, context))]},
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


def _compose_task(
    spec: SubAgentSpec, task: str, context: dict[str, Any] | None
) -> str:
    """把任务与上下文拼成子 Agent 的第一条用户消息。

    上下文用扁平的「键：值」列，不用 JSON：子 Agent 读 JSON 时容易把嵌套层级
    当成结论结构，回答就变成一堆花括号。
    """
    lines = [task.strip()]
    if context:
        rendered = [f"- {key}: {value}" for key, value in context.items() if str(value).strip()]
        if rendered:
            lines.append("\n【上下文】\n" + "\n".join(rendered))
    missing = [name for name in spec.context_fields if not (context or {}).get(name)]
    if missing:
        # 不报错：缺上下文时子 Agent 仍可能查得出来。但必须让它知道缺了什么，
        # 否则它会自己编一个「默认用户」或「全部数据范围」。
        lines.append("\n【缺少的上下文】\n" + "、".join(missing) + "\n缺的就说缺，不要猜。")
    return "\n".join(lines)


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
