"""评审升级与调用上限。

两件事都是「规则看得见的风险」：

**评审升级**：路由在对话开始前就判定了要不要评审，但它不知道执行过程会发生什么。
一次本该简单的查询，模型可能连调 5 个工具、跨了三个数据源、还失败了两次——这种回合
必须回头看一遍。所以执行结束后按**工具记录**再判一次：写操作、工具失败、多来源、
子任务委派，任一条都升级为评审。

**调用上限**：模型陷进工具循环时，它会一直调下去（每次看起来都「有进展」）。
上限不是性能优化，是止损：50 次模型调用、30 次工具调用，到了就明确失败，
让日志里留下一条「这一轮超限」而不是悄悄烧掉一小时 token。
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from typing import Any

from langchain.agents.middleware import AgentMiddleware
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langgraph.prebuilt.tool_node import ToolCallRequest

from ...shared.envelope import ToolResult, serialize
from ...shared.errors import BusinessError
from ...shared.log import get_logger

__all__ = ["CallLimitMiddleware", "CallLimits", "EscalationPolicy", "escalate"]

logger = get_logger(__name__)

#: 触发评审升级的写工具（与审批白名单同一批；这里不 import 是为了避免循环依赖）。
_WRITE_HINTS = frozenset(
    {
        "part_create",
        "supplier_create",
        "supplier_update_status",
        "inventory_inbound",
        "inventory_outbound",
        "order_create",
        "order_update",
        "order_update_status",
    }
)


@dataclass(frozen=True, slots=True)
class EscalationPolicy:
    """哪些执行记录会把「免审」升级成「必须评审」。"""

    on_write: bool = True
    on_tool_error: bool = True
    on_multi_source: bool = True
    multi_source_threshold: int = 3
    on_delegation: bool = True
    delegation_tools: tuple[str, ...] = ("analyze_with_subagent",)


@dataclass(frozen=True, slots=True)
class Escalation:
    needed: bool
    reason: str = ""


def escalate(
    tool_names: Sequence[str],
    *,
    errors: int = 0,
    policy: EscalationPolicy = EscalationPolicy(),
) -> Escalation:
    """执行结束后判一次。返回 ``needed=False`` 时才真的跳过评审。"""
    if policy.on_write and any(name in _WRITE_HINTS for name in tool_names):
        return Escalation(True, "本轮执行了写操作")
    if policy.on_tool_error and errors:
        return Escalation(True, f"本轮有 {errors} 次工具失败")
    if policy.on_delegation and any(name in policy.delegation_tools for name in tool_names):
        return Escalation(True, "本轮委派了子 Agent")
    sources = {name.split("_", 1)[0] for name in tool_names}
    if policy.on_multi_source and len(sources) >= policy.multi_source_threshold:
        return Escalation(True, f"本轮跨了 {len(sources)} 个数据源（{'、'.join(sorted(sources))}）")
    return Escalation(False)


@dataclass(frozen=True, slots=True)
class CallLimits:
    model_calls: int = 50
    tool_calls: int = 30


class CallLimitMiddleware(AgentMiddleware):
    """数调用次数，超了就停。

    计数挂在**请求级**的实例上是有风险的（中间件实例跨请求共享），所以这里不用实例字段，
    而是把计数写进消息条数：模型调用次数 ≈ 本轮新增的 AI 消息数，工具调用次数 ≈
    tool_call 条数。慢一点，但没有并发 bug。

    只数**最后一条 HumanMessage 之后**的消息：state 跨轮持久化，数全部消息等于把
    整个会话的累计当成单轮预算，聊到 10 轮左右就会永久报「超限」，刷新也回不来。

    两道上限管的是不同的事：工具上限防「同一个工具反复调」，模型上限防「想不清楚
    但一直想」——后者在推理模型上尤其常见，一次回合烧掉几十万 token 也只有它拦得住。
    """

    def __init__(self, limits: CallLimits = CallLimits()) -> None:
        super().__init__()
        self._limits = limits

    def before_model(self, state: Any, runtime: Any) -> None:
        self._check_model_calls(state)

    async def abefore_model(self, state: Any, runtime: Any) -> None:
        self._check_model_calls(state)

    def _check_model_calls(self, state: Any) -> None:
        limit = self._limits.model_calls
        used = _model_calls_so_far(state)
        if used >= limit:
            logger.warning("模型调用次数超限（%s），本轮回停", used)
            raise BusinessError(
                f"模型调用次数超过上限（{limit} 次）",
                hint="把问题拆小再问一次；反复思考说明这个问题需要更明确的输入",
            )

    async def awrap_tool_call(
        self,
        request: ToolCallRequest,
        handler: Callable[[ToolCallRequest], Awaitable[Any]],
    ) -> Any:
        limit = self._limits.tool_calls
        used = _tool_calls_so_far(request.state)
        if used >= limit:
            logger.warning("工具调用次数超限（%s），本轮回停", used)
            return _limit_message(
                request.tool_call, f"工具调用次数超过上限（{limit} 次）"
            )
        return await handler(request)

    def wrap_tool_call(
        self, request: ToolCallRequest, handler: Callable[[ToolCallRequest], Any]
    ) -> Any:
        limit = self._limits.tool_calls
        if _tool_calls_so_far(request.state) >= limit:
            return _limit_message(
                request.tool_call, f"工具调用次数超过上限（{limit} 次）"
            )
        return handler(request)


def _turn_messages(state: Any) -> Sequence[Any]:
    """只取最后一条 HumanMessage 之后的消息，即本轮已经发生的模型/工具动作。"""
    messages = list((state or {}).get("messages") or [])
    for index in range(len(messages) - 1, -1, -1):
        if isinstance(messages[index], HumanMessage):
            return messages[index + 1 :]
    return messages


def _model_calls_so_far(state: Any) -> int:
    return sum(1 for message in _turn_messages(state) if isinstance(message, AIMessage))


def _tool_calls_so_far(state: Any) -> int:
    return sum(len(getattr(message, "tool_calls", []) or []) for message in _turn_messages(state))


def _limit_message(tool_call: Any, reason: str) -> ToolMessage:
    error = BusinessError(
        reason,
        hint="把问题拆小再问一次；反复调同一个工具说明参数或用例本身有问题",
    )
    return ToolMessage(
        content=serialize(ToolResult.failure(error)),
        tool_call_id=str(tool_call.get("id", "")),
        status="error",
    )
