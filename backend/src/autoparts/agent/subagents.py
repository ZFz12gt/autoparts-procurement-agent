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

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml
from langchain.agents import create_agent
from langchain.agents.middleware import AgentMiddleware
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, HumanMessage
from langchain_core.tools import BaseTool, tool

from ..shared.errors import BusinessError
from ..shared.log import get_logger
from .harness.approval import APPROVAL_TOOLS, ApprovalMiddleware, _normalize_decisions
from .skills import FETCH_TOOL, LIST_TOOL, READ_TOOL, SKILLS_SLOT, Skill, SkillCatalogMiddleware

__all__ = [
    "ANALYST_PROMPT",
    "DELEGATE_TOOL",
    "SUBAGENT_DENIED",
    "SubAgentSpec",
    "approval_coverage_gaps",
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
    #: 允许使用的工具名模式；空表示「所有只读工具」。
    #: 匹配优先级与参考实现一致：精确 → ``前缀_`` → 子串（``part`` 命中 ``part_query``）。
    allow: tuple[str, ...] = ()
    #: 是否允许写操作。默认 false——写工具的审批挂在主图上，子图没有，不声明就拿不到。
    #: 声明为 true 时会在子图里装 ``ApprovalMiddleware``，写操作照旧停下来等人批。
    writable: bool = False
    #: 按工具收窄审批决策（来自 ``interrupt_on``）：``{工具名: (approve, reject)}``。
    #: 只影响「给人几个按钮」，不改「哪些工具必须审批」。
    interrupt_on: Mapping[str, tuple[str, ...]] = field(default_factory=dict)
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
                f"## 输出契约（必须严格遵守）\n回答里必须出现以下小节，缺一个都算不合格：\n{bullet}"
            )
        if self.context_fields:
            bullet = "、".join(self.context_fields)
            parts.append(
                f"## 上下文\n委派时会给你这些信息：{bullet}。已经给出的字段直接用，不要再问。"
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


def approval_coverage_gaps(tools: Sequence[BaseTool]) -> list[str]:
    """列出落在审批白名单上的工具名。空列表 = 这批工具不需要审批。

    子图没有 ``ApprovalMiddleware``：它一旦拿到写工具，就是绕过人工审批。
    所以这个函数是两道检查共用的：

    - 只读子 Agent：结果必须为空，非空就报 ERROR 并从工具表移除；
    - 可写子 Agent：结果里的每一个工具都必须被 ``ApprovalMiddleware`` 接住，
      否则装配时就该失败（见 ``build_delegate_tool``）。
    """
    return sorted(tool.name for tool in tools if tool.name in APPROVAL_TOOLS)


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
    """把一份 YAML 转成 ``SubAgentSpec``。

    两套键名都认，因为它们表达的是同一件事：
    - 提示词：``prompt``（本项目）或 ``system_prompt``（参考实现）；
    - 工具边界：``allow``（本项目）或 ``tools``（参考实现）；
    - 写权限：``writable: true``（本项目）或写了 ``interrupt_on``（参考实现，
      意思是「这些工具要审批」——审批在子图里统一由中间件加，所以等价于声明可写）。
    """
    if not isinstance(meta, dict):
        return None
    name = str(meta.get("name") or stem).strip()
    prompt = str(meta.get("prompt") or meta.get("system_prompt") or "").strip()
    if not name or not prompt:
        return None
    allow = meta.get("allow") if "allow" in meta else meta.get("tools")
    allow = allow or []
    if not isinstance(allow, list):
        return None
    interrupt_on = _parse_interrupt_on(meta.get("interrupt_on"))
    writable = meta.get("writable") is True or bool(interrupt_on)
    turns = meta.get("max_turns", 6)
    return SubAgentSpec(
        name=name,
        description=str(meta.get("description") or "").strip() or name,
        prompt=prompt,
        allow=tuple(str(item) for item in allow),
        writable=writable,
        interrupt_on=interrupt_on,
        max_turns=int(turns) if isinstance(turns, int) and turns > 0 else 6,
        sections=_output_sections(meta.get("output_format")),
        context_fields=_context_fields(meta.get("context_protocol")),
    )


def _parse_interrupt_on(value: object) -> dict[str, tuple[str, ...]]:
    """解析 ``interrupt_on``：``{工具: {allowed_decisions: [...]}}``。

    也接受简写 ``{工具: true}`` 与 ``{工具: [approve, reject]}``——写 YAML 的人不该
    为了「只给两个按钮」记三种缩进。认不出的一律忽略并打 ERROR（含工具名），
    因为「配了却没生效」比「明确不支持」更难查。
    """
    if not isinstance(value, dict):
        return {}
    parsed: dict[str, tuple[str, ...]] = {}
    for raw_name, spec in value.items():
        name = str(raw_name).strip()
        if not name:
            continue
        if spec is True or (isinstance(spec, dict) and "allowed_decisions" not in spec):
            # 只写了 interrupt_on 没写决策：按参考实现的默认值给 approve/reject，
            # 不默认放开 edit——「改参数再执行」是更强的权力，要显式要。
            parsed[name] = ("approve", "reject")
            continue
        raw = spec.get("allowed_decisions") if isinstance(spec, dict) else spec
        allowed = _normalize_decisions(raw)
        if allowed is None:
            logger.error(
                "子 Agent 的 interrupt_on.%s 没有可用的 allowed_decisions，按默认处理", name
            )
            continue
        parsed[name] = allowed
    return parsed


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
    """子 Agent 能用的工具。先过安全边界，再过职责边界。

    第一层是安全边界：不声明的子 Agent 永远只拿只读工具（``read_only_subset``）。
    声明了 ``writable: true`` 才把写工具释放出来，而写工具在子图里仍然由
    ``ApprovalMiddleware`` 拦住——安全靠中间件，不靠白名单。
    第二层是职责边界：分析助手不需要供应商工具，就通过 ``allow`` 前缀收窄。

    写权限的声明不完整时**宁可变回只读**：``writable`` 却没有 ``allow``，等于让模型
    自己决定能改什么，这不是声明式配置应该给的自由度。
    """
    if spec.writable and spec.allow:
        permitted = [tool for tool in tools if tool.name not in SUBAGENT_DENIED]
    else:
        if spec.writable:
            logger.error("子 Agent %s 声明了 writable 却没有任何 allow：按只读处理", spec.name)
        permitted = read_only_subset(tools)
    if not spec.allow:
        return permitted

    matched: list[BaseTool] = []
    for pattern in spec.allow:
        hits = _match(permitted, pattern)
        if not hits:
            # 写错一个模式就等于悄悄少给一组工具，必须说出来
            logger.warning("子 Agent %s 的工具模式 %r 没有匹配到任何工具", spec.name, pattern)
        for hit in hits:
            if hit not in matched:
                matched.append(hit)
    return matched


def _with_skill_readers(
    granted: Sequence[BaseTool], tools: Sequence[BaseTool]
) -> list[BaseTool]:
    """把技能读取工具补进子 Agent 的工具表。

    子 Agent 的 ``allow`` 是按业务职责写的（``order_``、``supplier_``），不会提到
    ``read_skill``；但技能目录已经写进它的提示词了。两者同时对不上，模型只会去调一个
    不存在的工具——一次白跑，还可能把「查不到」当成结论。这三个工具只读，
    补进来不改变任何权限边界。
    """
    have = {tool.name for tool in granted}
    extra = [
        tool
        for tool in tools
        if tool.name in (LIST_TOOL, READ_TOOL, FETCH_TOOL) and tool.name not in have
    ]
    return [*granted, *extra]


def _match(tools: Sequence[BaseTool], pattern: str) -> list[BaseTool]:
    """按「精确 → 前缀_ → 子串」匹配工具名。

    顺序是有讲究的：纯子串匹配会让 ``order`` 命中 ``reorder_item``，把不该给的工具
    给出去；先试精确、再试 ``order_`` 前缀，最后才退回子串。
    """
    cleaned = pattern.strip()
    if not cleaned:
        return []
    for probe in (
        lambda name: name == cleaned,
        lambda name: name.startswith(cleaned + "_"),
        lambda name: cleaned in name,
    ):
        hits = [item for item in tools if probe(item.name)]
        if hits:
            return hits
    return []


def build_delegate_tool(
    tools: Sequence[BaseTool],
    *,
    model: BaseChatModel,
    specs: Sequence[SubAgentSpec] | None = None,
    skills: Callable[[], tuple[Skill, ...]] | None = None,
) -> BaseTool:
    """造一个委派工具。图在装配时按子 Agent 各建一张（图不可变，建一次就复用）。

    ``skills`` 给了就给每个子 Agent 的提示词留一个技能目录槽位，并挂上刷新中间件：
    子 Agent 手里虽然有 ``read_skill``，看不到目录就不知道读哪一份（盲取）。
    ``run_skill`` 仍然在 ``SUBAGENT_DENIED`` 里：子图里跑脚本只会把「子任务失败」
    变成一个很难解释的空结论。

    可写子 Agent 的子图里装 ``ApprovalMiddleware``：写操作在子图里同样会 interrupt，
    一路穿回主图的 checkpointer（已用 spike 验证：每笔写只执行一次，恢复时已完成的
    工具调用由 LangGraph 按 tool_call_id 重放，不会重写）。
    """
    resolved = tuple(specs) if specs else default_subagents()
    graphs: dict[str, Any] = {}
    for spec in resolved:
        granted = subagent_tools(tools, spec)
        gaps = approval_coverage_gaps(granted)
        if gaps and not spec.writable:
            # 只读子 Agent 拿到写工具 = 绕审。去掉它而不是带着炸弹走——
            # 但必须留一条 ERROR，否则这个安全网会变成一个静默的能力降级。
            logger.error(
                "子 Agent %s 拿到了需要审批的工具 %s：子图没有审批中间件，已从工具表移除",
                spec.name,
                gaps,
            )
            granted = [tool for tool in granted if tool.name not in gaps]
        if gaps and spec.writable:
            logger.info("可写子 Agent %s 的写工具（均需审批）：%s", spec.name, gaps)
        # 技能目录：子 Agent 也要看得见，否则它手里的 read_skill 等于盲取
        prompt = spec.system_prompt
        stack: list[AgentMiddleware] = (
            [ApprovalMiddleware(spec.interrupt_on)] if spec.writable else []
        )
        if skills is not None:
            # 目录写进提示词了，读取工具就必须真的到手：否则「用 read_skill 取正文」
            # 只是一张画给模型看、它却走不了的地图。这三个工具只读，不给它们额外的权力。
            granted = _with_skill_readers(granted, tools)
            prompt = f"{prompt}\n{SKILLS_SLOT}\n"
            stack.append(SkillCatalogMiddleware(skills))
        graphs[spec.name] = create_agent(
            model,
            granted,
            system_prompt=prompt,
            middleware=stack,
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
        """把需要多步查询/统计，或需要走完一套事务流程的问题交给子 Agent。

        适合：趋势与对比（「这个月哪些件采购最多」）、按条件筛选后汇总、
        以及录入类流程（如「把这两件下成一单」）。
        不适合：单个字段的查询（自己查更快）。

        子 Agent 的工具范围由声明决定：分析类只读；事务类（如 procurement-order）
        可写，但写操作同样会停下来**等你审批**，子 Agent 绕不过去。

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


def _compose_task(spec: SubAgentSpec, task: str, context: dict[str, Any] | None) -> str:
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
