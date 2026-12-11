"""人工审批：哪些工具必须过人的手，以及怎么拦。

为什么按**工具名白名单**而不是按参数风险评分：审批的失效方式是「该拦的没拦」。
风险评分能拦下「金额超过 5 万的下单」，但改一个字的金额它就会放行；白名单挡不住
「小额垃圾订单」，可它一次都不会漏。在采购场景里，漏拦一张订单的代价远大于多问一句，
所以默认从严——所有写操作一律审批，只读工具一律不拦。

写操作清单在这里硬编码，不做成配置：这是一条安全边界，安全边界不该跟着 yaml 变。
「配置写错」与「代码写错」的爆炸半径不一样，前者能在生产上悄悄关掉审批。

审批通过后才执行；拒绝不抛异常，而是返回一个 ok=false 的信封——模型读到它就知道
「用户不批」，还能照着 hint 给用户一个交代。抛异常会让整轮对话断掉，用户点一下「拒绝」
却看到一个报错，是最差的交互。
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

from langchain.agents.middleware import AgentMiddleware
from langchain_core.messages import ToolMessage
from langgraph.types import interrupt

from ...shared.envelope import ToolResult, serialize
from ...shared.errors import BusinessError
from ...shared.log import get_logger

__all__ = [
    "APPROVAL_TOOLS",
    "ApprovalDecision",
    "ApprovalMiddleware",
    "ApprovalRequest",
    "approval_request",
    "is_write_tool",
    "parse_decision",
]

logger = get_logger(__name__)

#: 必须审批的工具：全部是「改了 ERP 数据」的操作。
APPROVAL_TOOLS: frozenset[str] = frozenset(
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

#: 每个写工具给人的一句话说明。审批人看的是这句话，不是字段名。
_REASONS: dict[str, str] = {
    "part_create": "新建零部件档案",
    "supplier_create": "新建供应商档案",
    "supplier_update_status": "变更供应商状态（会直接影响能否下单）",
    "inventory_inbound": "入库（会调增库存数量）",
    "inventory_outbound": "出库（会扣减库存数量）",
    "order_create": "创建采购订单（会产生应付金额）",
    "order_update": "修改采购订单（会改变应付金额）",
    "order_update_status": "变更订单状态（提交/取消不可撤销）",
}


class ApprovalDecision(StrEnum):
    APPROVE = "approve"
    REJECT = "reject"


@dataclass(frozen=True, slots=True)
class ApprovalRequest:
    """一次待批准的操作。前端拿到的就是它，所以字段要人能直接读。"""

    tool: str
    arguments: Mapping[str, Any]
    reason: str

    def payload(self) -> dict[str, Any]:
        return {
            "kind": "approval",
            "tool": self.tool,
            "arguments": dict(self.arguments),
            "reason": self.reason,
        }


def is_write_tool(name: str) -> bool:
    return name in APPROVAL_TOOLS


def approval_request(tool_call: Mapping[str, Any]) -> ApprovalRequest | None:
    """写工具返回待审批请求，只读工具返回 None。"""
    name = str(tool_call.get("name", ""))
    if not is_write_tool(name):
        return None
    arguments = tool_call.get("args") or {}
    return ApprovalRequest(
        tool=name,
        arguments=arguments if isinstance(arguments, Mapping) else {"value": arguments},
        reason=_REASONS.get(name, f"调用 {name}"),
    )


def parse_decision(value: Any) -> ApprovalDecision:
    """把恢复值翻译成决定。认不出的一律当拒绝。

    这里必须 fail-closed：如果前端传了个拼错的值，我们不该「猜它想同意」。
    """
    if isinstance(value, Mapping):
        value = value.get("decision", value.get("approved"))
    if value is True:
        return ApprovalDecision.APPROVE
    if value is False or value is None:
        return ApprovalDecision.REJECT
    text = str(value).strip().lower()
    if text in {"approve", "approved", "yes", "ok", "同意", "批准", "确认"}:
        return ApprovalDecision.APPROVE
    return ApprovalDecision.REJECT


class ApprovalMiddleware(AgentMiddleware):
    """在工具执行前插入一次中断（interrupt），等人批准再继续。"""

    async def awrap_tool_call(self, request: Any, handler: Any) -> Any:
        tool_call = request.tool_call
        pending = approval_request(tool_call)
        if pending is None:
            return await handler(request)

        decision = parse_decision(interrupt(pending.payload()))
        if decision is ApprovalDecision.APPROVE:
            logger.info("审批通过：%s", pending.tool)
            return await handler(request)

        logger.info("审批被拒：%s", pending.tool)
        return _denied(tool_call, pending)


def _denied(tool_call: Mapping[str, Any], pending: ApprovalRequest) -> ToolMessage:
    """拒绝也要给模型一个结构化回复：它得能向用户解释，而不是无话可说。"""
    result = ToolResult.failure(
        BusinessError(
            f"用户拒绝了「{pending.reason}」",
            hint="不要重试同一个操作；告诉用户操作已取消，并说明想继续可以怎么改。",
        )
    )
    return ToolMessage(
        content=serialize(result),
        tool_call_id=str(tool_call.get("id", "")),
        status="error",
    )
