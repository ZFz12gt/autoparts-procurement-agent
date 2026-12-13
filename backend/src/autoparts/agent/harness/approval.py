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

from collections.abc import Mapping, Sequence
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
    "DEFAULT_DECISIONS",
    "ApprovalDecision",
    "ApprovalMiddleware",
    "ApprovalRequest",
    "approval_request",
    "edited_arguments",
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
    #: 改完参数再执行。现场最常见的诉求是「金额不对，改一下再下」——
    #: 只给 approve/reject 时，用户只能拒绝并重说一遍，模型往往又会编一个新的值。
    EDIT = "edit"


@dataclass(frozen=True, slots=True)
class ApprovalRequest:
    """一次待批准的操作。前端拿到的就是它，所以字段要人能直接读。"""

    tool: str
    arguments: Mapping[str, Any]
    reason: str

    def payload(self, decisions: Sequence[str] | None = None) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "kind": "approval",
            "tool": self.tool,
            "arguments": dict(self.arguments),
            "reason": self.reason,
        }
        if decisions:
            # 前端照这个渲染按钮：声明了只准 approve/reject 时就不该出现「改参数」
            payload["decisions"] = list(decisions)
        return payload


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
    if text in {"edit", "modify", "amend", "改成", "修改"}:
        return ApprovalDecision.EDIT
    return ApprovalDecision.REJECT


def edited_arguments(value: Any) -> dict[str, Any] | None:
    """取 ``edit`` 带过来的新参数。没给、不是 mapping、或空字典都返回 None——
    空字典不是「全部清空」，是「忘了传」；当成拒绝处理比执行一个空参数安全。"""
    if not isinstance(value, Mapping):
        return None
    raw = value.get("arguments", value.get("args"))
    if not isinstance(raw, Mapping) or not raw:
        return None
    return dict(raw)


#: 不声明时允许的决策。默认全给：多问一句比少问一句安全。
DEFAULT_DECISIONS: tuple[str, ...] = tuple(item.value for item in ApprovalDecision)


def _normalize_decisions(raw: Any) -> tuple[str, ...] | None:
    """把声明里的 ``allowed_decisions`` 规整成已知决策的子集。

    认不出的值直接丢掉并报 ERROR：静默保留会让「配了却没生效」藏到某次真出事。
    一个都认不出时返回 None，由调用方回落到默认全集。
    """
    if not isinstance(raw, (list, tuple)) or not raw:
        return None
    known = {item.value for item in ApprovalDecision}
    kept = tuple(str(item).strip().lower() for item in raw if str(item).strip().lower() in known)
    if len(kept) != len(raw):
        logger.error("审批声明里有不认识的决策，已忽略：%s（可用 %s）", raw, sorted(known))
    return kept or None


class ApprovalMiddleware(AgentMiddleware):
    """在工具执行前插入一次中断（interrupt），等人批准再继续。

    ``decisions`` 可以按工具收窄可选决策（来自子 Agent YAML 的 ``interrupt_on``）。
    它只影响「给人几个按钮」，不改「哪些工具必须审批」——后者是代码里的白名单。
    """

    def __init__(self, decisions: Mapping[str, Sequence[str]] | None = None) -> None:
        super().__init__()
        self._decisions: dict[str, tuple[str, ...]] = {}
        for tool, raw in (decisions or {}).items():
            allowed = _normalize_decisions(raw)
            if allowed is not None:
                self._decisions[str(tool)] = allowed

    def allowed_for(self, tool: str) -> tuple[str, ...]:
        return self._decisions.get(tool, DEFAULT_DECISIONS)

    async def awrap_tool_call(self, request: Any, handler: Any) -> Any:
        tool_call = request.tool_call
        pending = approval_request(tool_call)
        if pending is None:
            return await handler(request)

        blocked = await _precheck(request)
        if blocked is not None:
            return blocked

        allowed = self.allowed_for(pending.tool)
        raw = interrupt(pending.payload(allowed))
        decision = parse_decision(raw)
        if decision.value not in allowed:
            # fail-closed：声明了只准 approve/reject，就不该因为前端多传了 edit 就改参数执行
            logger.warning("审批决策 %s 不在允许范围内（%s）：按拒绝处理", decision.value, allowed)
            return _denied(tool_call, pending, f"该操作只接受 {'/'.join(allowed)}")
        if decision is ApprovalDecision.APPROVE:
            logger.info("审批通过：%s", pending.tool)
            return await handler(request)
        if decision is ApprovalDecision.EDIT:
            arguments = edited_arguments(raw)
            if arguments is None:
                logger.warning("审批结果是 edit 但没带新参数，按拒绝处理：%s", pending.tool)
                return _denied(tool_call, pending, "编辑时没有提供新参数")
            logger.info("审批修改后执行：%s -> %s", pending.tool, arguments)
            # override 而不是就地改：请求是不可变的，就地改会让「人批的参数」和
            # 「实际执行的参数」变成同一个对象，出事时查不出差异。
            return await handler(request.override(tool_call={**tool_call, "args": arguments}))

        logger.info("审批被拒：%s", pending.tool)
        return _denied(tool_call, pending)


async def _precheck(request: Any) -> ToolMessage | None:
    """审批之前的只读预检：能确定的拒绝就别弹给审批人。

    典型场景是「给不存在的零部件下单」和「供应商已停用」。人在审批卡上看不出这两点
    （卡上只有件号和一个数字），批准之后才被 ERP 拒，等于白点一次。预检把判断提前到
    弹卡之前，结论直接回给模型，它就能照实回答用户。

    只有工具自己挂了 ``precheck`` 才跑；抛异常一律放行到审批——预检是优化，不是安全边界，
    安全边界仍然是 ``APPROVAL_TOOLS`` 白名单。
    """
    precheck = getattr(request.tool, "precheck", None)
    if precheck is None:
        return None
    tool_call = request.tool_call
    arguments = tool_call.get("args") or {}
    try:
        text = await precheck(arguments if isinstance(arguments, Mapping) else {})
    except Exception as exc:
        logger.warning(
            "precheck for %s failed, fall through to approval: %s", tool_call.get("name"), exc
        )
        return None
    if text is None:
        return None
    logger.info("预检未通过，跳过审批：%s", tool_call.get("name"))
    return ToolMessage(
        content=text,
        tool_call_id=str(tool_call.get("id", "")),
        status="error",
    )


def _denied(tool_call: Mapping[str, Any], pending: ApprovalRequest, why: str = "") -> ToolMessage:
    """拒绝也要给模型一个结构化回复：它得能向用户解释，而不是无话可说。"""
    reason = f"用户拒绝了「{pending.reason}」" + (f"（{why}）" if why else "")
    result = ToolResult.failure(
        BusinessError(
            reason,
            hint="不要重试同一个操作；告诉用户操作已取消，并说明想继续可以怎么改。",
        )
    )
    return ToolMessage(
        content=serialize(result),
        tool_call_id=str(tool_call.get("id", "")),
        status="error",
    )
