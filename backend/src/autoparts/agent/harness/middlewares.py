"""Harness 中间件：把阶段、上下文、记忆预热挂到 Agent 的各个钩子上。

三个中间件，各管一件事：

- ``HarnessPhaseMiddleware``：把阶段写进 state（planning/executing/reviewing/result），
  并顺手把待办投影成结构化 ``plan``。
  阶段是**结构化状态**，不是模型嘴里的一句「我正在规划」——前端进度条、评审门的触发都
  读它。每次钩子都从 state 重建状态机，不在中间件实例上存字段：实例是跨请求共享的，
  存字段就是并发 bug。
- ``ContextInjectionMiddleware``：注入运行期事实（今天是几号、当前任务类型）。
  「上个月采购了多少」这类问题，模型不知道今天日期就只能瞎猜。
- ``WarmMemoryMiddleware``：回合开始前预取一次「低库存摘要」这类常用事实，
  省掉模型的第一轮工具调用。预取失败一律跳过——预热是优化，不是前置条件。

顺序是有讲究的：上下文在最前（模型第一眼就该看到日期），预热其次（事实在上下文之后），
阶段最后（它要观察到最终状态）。顺序有单测守着，见 ``build_middlewares``。
"""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable, Mapping, Sequence
from datetime import date
from typing import Any

from langchain.agents.middleware import AgentMiddleware, SummarizationMiddleware
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage
from langchain_core.tools import BaseTool

from ...shared.errors import AppError, BusinessError
from ...shared.log import get_logger
from ..memory import MemoryBackend, MemoryConfig, MemoryInjectionMiddleware, MemoryUpdateMiddleware
from ..skills import Skill, SkillCatalogMiddleware
from ..state import HarnessState
from .approval import ApprovalMiddleware
from .circuit_breaker import CircuitBreakerMiddleware
from .config import HarnessConfig, TaskType
from .limits import CallLimitMiddleware, CallLimits
from .phases import PHASE_LABELS, Phase, PhaseMachine
from .router import RouteDecision, route
from .sandbox_health import HealthProbe, SandboxHealthMiddleware
from .todos import build_plan
from .tool_errors import ToolErrorMiddleware
from .tool_patch import PatchToolCallsMiddleware

__all__ = [
    "ContextInjectionMiddleware",
    "HarnessPhaseMiddleware",
    "HarnessState",
    "MemoryProvider",
    "WarmMemoryMiddleware",
    "build_middlewares",
    "warm_memory_from_tool",
]

logger = get_logger(__name__)

#: 记忆预热的数据源：返回一段可直接塞进上下文的摘要，失败则跳过。
MemoryProvider = Callable[[], Awaitable[str]]


class HarnessPhaseMiddleware(AgentMiddleware):
    """维护阶段状态。所有迁移都是 best-effort：阶段错了不该打断用户的问题。"""

    state_schema = HarnessState

    def __init__(self, config: HarnessConfig, *, today: Callable[[], date] = date.today) -> None:
        super().__init__()
        self._config = config
        self._today = today

    # ---------- 钩子 ----------
    def before_agent(self, state: Any, runtime: Any) -> dict[str, Any] | None:
        return self._advance(state, Phase.PLANNING)

    def before_model(self, state: Any, runtime: Any) -> dict[str, Any] | None:
        return self._advance(state, Phase.EXECUTING)

    def after_model(self, state: Any, runtime: Any) -> dict[str, Any] | None:
        updates: dict[str, Any] = {}
        if not _has_pending_tool_calls(state):
            target = Phase.REVIEWING if _needs_review(state, self._config) else Phase.RESULT
            updates.update(self._advance(state, target) or {})
        updates.update(self._sync_plan(state) or {})
        return updates or None

    def after_agent(self, state: Any, runtime: Any) -> dict[str, Any] | None:
        updates = dict(self._advance(state, Phase.RESULT) or {})
        updates.update(self._sync_plan(state) or {})
        return updates or None

    # ---------- 内部 ----------
    def _sync_plan(self, state: Any) -> dict[str, Any] | None:
        """把 todos 投影成 plan。内容没变就不写（否则每个钩子都抬高一次 checkpoint）。"""
        plan = build_plan(state.get("todos") if isinstance(state, dict) else None)
        if plan is None or plan == state.get("plan"):
            return None
        return {"plan": plan}

    def _advance(self, state: Any, target: Phase) -> dict[str, Any] | None:
        machine = _machine_of(state)
        try:
            phase = machine.advance(target)
        except AppError as exc:
            # 阶段只是可观测性：一次非法迁移不该让用户的提问失败
            logger.warning("跳过阶段迁移：%s", exc.message)
            return None
        if state.get("phase") == phase.value:
            return None  # 阶段没变：不必重复发事件
        return {
            "phase": phase.value,
            "phase_label": self._config.labels.get(phase, PHASE_LABELS[phase]),
        }


class ContextInjectionMiddleware(AgentMiddleware):
    """注入运行期事实。只在回合开始时注入一次，避免每轮都往历史里塞重复内容。"""

    def __init__(self, config: HarnessConfig, *, today: Callable[[], date] = date.today) -> None:
        super().__init__()
        self._config = config
        self._today = today

    def before_agent(self, state: Any, runtime: Any) -> dict[str, Any] | None:
        if _already_injected(state, tag="[运行上下文]"):
            return None
        return {"messages": [SystemMessage(content=self.note(state))]}

    def note(self, state: Any) -> str:
        decision = _decision_of(state, self._config)
        lines = [
            "[运行上下文]",
            f"今天是 {self._today().isoformat()}（涉及「本月/上个月/最近」时以它为准）。",
            f"本轮任务类型：{decision.task_type.value}（{decision.reason}）。",
            "数字必须来自工具返回；工具失败时读 hint 再决定下一步。",
        ]
        return "\n".join(lines)


class WarmMemoryMiddleware(AgentMiddleware):
    """回合开始前预取一次常用事实（如低库存摘要），失败就跳过。"""

    def __init__(self, provider: MemoryProvider, *, tag: str = "[预热事实]") -> None:
        super().__init__()
        self._provider = provider
        self._tag = tag

    async def abefore_agent(self, state: Any, runtime: Any) -> dict[str, Any] | None:
        if _already_injected(state, tag=self._tag):
            return None
        try:
            summary = await self._provider()
        except AppError as exc:
            logger.warning("记忆预热失败，跳过：%s", exc.message)
            return None
        except Exception as exc:
            logger.warning("记忆预热异常，跳过：%s", exc)
            return None

        text = summary.strip()
        if not text:
            return None
        return {"messages": [SystemMessage(content=f"{self._tag}\n{text}")]}


def build_middlewares(
    config: HarnessConfig,
    *,
    summarize_model: BaseChatModel | None = None,
    summary_trigger_tokens: int = 48_000,
    summary_keep_messages: int = 20,
    warm_memory: MemoryProvider | None = None,
    memory: MemoryBackend | None = None,
    memory_config: MemoryConfig | None = None,
    task_types: Mapping[str, Sequence[str]] | None = None,
    today: Callable[[], date] = date.today,
    approval: bool = True,
    limits: CallLimits | None = None,
    breaker: bool = True,
    sandbox: HealthProbe | None = None,
    skills: Callable[[], tuple[Skill, ...]] | None = None,
) -> list[AgentMiddleware]:
    """装配中间件。**顺序即执行顺序**：

    工具调用补洞 → 上下文 → 长期记忆 → 技能目录 → 预热 → 阶段 → 沙箱熔断 → 审批
    → 调用上限 → 异常兜底 → 记忆更新。

    两条位置上的讲究：
    - ``ToolErrorMiddleware`` 放最后（工具阶段最内层）：它兜住前面所有中间件在工具阶段
      抛出的错，所以必须贴着工具执行；
    - ``MemoryUpdateMiddleware`` 在 after_agent 阶段收尾：那时回合已经成功，才值得记。
      它注册在最后，``after_agent`` 逆序执行反而先跑——先存记忆，再做别的事。
    """
    # 补洞放最前：后面所有中间件与模型（包括压缩用的摘要调用）看到的都应该是
    # 「每条 tool_call 都有结果」的历史
    middlewares: list[AgentMiddleware] = [PatchToolCallsMiddleware()]
    if summarize_model is not None:
        # 放最前：后面的钩子都应该看到压缩后的历史，否则它们读到的还是那条越来越长的列表
        middlewares.append(
            SummarizationMiddleware(
                model=summarize_model,
                trigger=("tokens", summary_trigger_tokens),
                keep=("messages", summary_keep_messages),
            )
        )
    middlewares.append(ContextInjectionMiddleware(config, today=today))
    if sandbox is not None:
        # 探活放最前：后面的钩子都假设「沙箱能用」，先确认这句话还成立
        middlewares.append(SandboxHealthMiddleware(sandbox))
    if memory is not None:
        # 记忆段落在上下文之后：模型先看日期和任务类型，再看「用户以前说过什么」
        middlewares.append(MemoryInjectionMiddleware(memory, memory_config))
    if skills is not None:
        # 技能目录紧跟上下文：它也是「这一轮能用什么」的事实，而不是对话历史
        middlewares.append(SkillCatalogMiddleware(skills))
    if warm_memory is not None:
        middlewares.append(WarmMemoryMiddleware(warm_memory))
    middlewares.append(HarnessPhaseMiddleware(config, today=today))
    if breaker:
        # 熔断在审批之前：被熔断的工具不该先弹一张审批卡再告诉用户「执行不了」
        middlewares.append(CircuitBreakerMiddleware())
    if approval:
        middlewares.append(ApprovalMiddleware())
    middlewares.append(CallLimitMiddleware(limits or CallLimits()))
    middlewares.append(ToolErrorMiddleware())
    if memory is not None:
        middlewares.append(MemoryUpdateMiddleware(memory, memory_config, task_types=task_types))
    return middlewares


class MemoryRecallMiddleware(AgentMiddleware):
    """（已移除）按提问召回记忆。

    记忆注入统一由 ``memory.MemoryInjectionMiddleware`` 负责（稳定偏好 + 近期任务，
    每轮刷新）。保留这个名字只为让旧引用立刻报错，而不是静默失效。
    """

    def __init__(self, *_args: Any, **_kwargs: Any) -> None:
        raise NotImplementedError(
            "MemoryRecallMiddleware 已移除：改用 memory.MemoryInjectionMiddleware"
        )


def warm_memory_from_tool(tool: BaseTool | None) -> MemoryProvider | None:
    """把「低库存」工具变成预热数据源。没有这个工具（降级模式）就不预热。"""
    if tool is None:
        return None

    async def _provide() -> str:
        # callbacks=[]：预热是我们自己发起的，不该冒充成「模型调用的工具」——
        # 否则前端会多出一张工具卡片、toolCalls 也会多算一次。
        raw = await tool.ainvoke({}, config={"callbacks": []})
        payload = json.loads(raw) if isinstance(raw, str) else raw
        if not isinstance(payload, dict) or payload.get("ok") is False:
            raise BusinessError("预热工具返回失败")
        data = payload.get("data") or {}
        return (
            f"当前低于安全库存的批次 {data.get('total', 0)} 条，"
            f"合计缺口 {data.get('totalShortage', 0)} 件。"
            "用户问「有哪些缺货 / 要补什么」时可直接引用，但具体数量请再核实。"
        )

    return _provide


# ---------------------------------------------------------------- 工具函数


def _machine_of(state: Any) -> PhaseMachine:
    raw = state.get("phase") if isinstance(state, dict) else None
    try:
        phase = Phase(raw) if raw else None
    except ValueError:  # pragma: no cover - 只可能是脏 state
        phase = None
    return PhaseMachine(phase=phase, history=[])


def _messages_of(state: Any) -> Sequence[BaseMessage]:
    return state.get("messages", ()) if isinstance(state, dict) else ()


def _last_user_text(state: Any) -> str:
    """取最后一条用户消息：记忆召回要看「这次问的是什么」，不是第一条。"""
    for message in reversed(_messages_of(state)):
        if isinstance(message, HumanMessage) and isinstance(message.content, str):
            return message.content
    return ""


def _decision_of(state: Any, config: HarnessConfig) -> RouteDecision:
    """本轮的任务类型。

    优先读 ``route_decision``：它是流开始前那次路由（可含模型分类器、带上文）的结论。
    中间件再拿单句重判一遍，注入给模型的「本轮任务类型」就会和真实决策分叉。
    没这个字段时（CLI 直接调图、单测）才回退到本地规则。
    """
    planned = state.get("route_decision") if isinstance(state, dict) else None
    if isinstance(planned, Mapping):
        try:
            task_type = TaskType(str(planned.get("task_type", "")))
        except ValueError:  # 脏 state：回退到本地规则，不编一个类型出来
            task_type = None
        if task_type is not None:
            return RouteDecision(
                task_type=task_type,
                should_review=bool(planned.get("review")),
                reason=str(planned.get("reason") or ""),
                source=str(planned.get("source") or "rule"),
            )
    text = _last_user_text(state)
    return route(text, config) if text else route("", config)


def _needs_review(state: Any, config: HarnessConfig) -> bool:
    """本轮要不要评审。

    优先读 ``will_review``：它是流开始前路由（可含模型分类器）的结论。中间件自己再按
    同步规则判一遍的话，两套规则一不一致，阶段就会走到 ``result`` 而评审照旧发生
    ——进度条显示「已完成」的同时还在等评审。
    没这个字段时（CLI 直接调图、单测）才回退到本地规则。
    """
    planned = state.get("will_review") if isinstance(state, dict) else None
    if isinstance(planned, bool):
        return planned
    return _decision_of(state, config).should_review


def _has_pending_tool_calls(state: Any) -> bool:
    for message in reversed(_messages_of(state)):
        if isinstance(message, AIMessage):
            return bool(message.tool_calls)
    return False


def _already_injected(state: Any, *, tag: str) -> bool:
    """本轮是否已经注入过这种事实。

    只看**最后一条 HumanMessage 之后**的消息：state 跨轮保留，扫全部历史会让会话
    首轮注入的日期和库存预热一直生效——0:10 继续问「本月采购了多少」，模型仍被
    告知今天是昨天；三天后的回答还在用首轮抓到的低库存数字。
    """
    for message in reversed(_messages_of(state)):
        if isinstance(message, HumanMessage):
            return False
        if (
            isinstance(message, SystemMessage)
            and isinstance(message.content, str)
            and message.content.startswith(tag)
        ):
            return True
    return False
