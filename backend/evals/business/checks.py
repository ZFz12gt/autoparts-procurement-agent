"""结构化断言：判假 ERP 的**世界状态**，不在回答里找词。

为什么要有这一层：文本匹配只能证明「回答里出现了某个词」，证明不了「模型真的读了工具
返回」。真实翻车长这样——模型查了 9999 号零件、拿到 `status=0`、正确地没下单，但正文写
「9999 查不到」，关键词断言判它红。判错的方向还是反的：产品行为对，被判错的是产品。

所以边界与写操作不再靠关键词，看三本账：

- **流水** `ErpSnapshot.writes`：这一轮发过哪些写请求（含被 ERP 拒掉的）；
- **订单表** `ErpSnapshot.created_orders`：真的多出了哪几张订单；
- **中断载荷** `ErpSnapshot.pending`：停在中途时，等的是哪个工具。

三者缺一不可。只看订单表，「该写没写」与「写了被拒」一样；只看流水，被拦在审批前的
非法下单会看不见（它压根没到 ERP）。

回答文本仍然保留（`must_mention`），但它现在只用来断言「用户看得到结论」，不再承担
「模型有没有读懂 ERP」这个它担不起的责任。
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from autoparts.agent.harness.approval import APPROVAL_TOOLS

from .dataset import EvalCase

__all__ = ["CHECKS", "ErpSnapshot", "run_checks"]

#: 写工具名单。直接引用审批白名单，不另拄一份：两边一起改是本意，
#: 分两处维护就会出现「加了写工具但断言当它是读」的静默错。
_WRITE_TOOLS: frozenset[str] = APPROVAL_TOOLS


@dataclass(frozen=True, slots=True)
class ErpSnapshot:
    """一轮案例跑完后，假 ERP 那边的世界状态。"""

    #: 这一轮调用过的工具（按顺序）
    calls: tuple[str, ...] = ()
    #: 写请求流水（POST/PUT），含被 ERP 拒掉的
    writes: tuple[Mapping[str, Any], ...] = ()
    #: 第一次中断发生时已有多少条写流水——审批之前的那一段
    writes_at_interrupt: int = 0
    #: 中断载荷里等的工具/表单名
    pending: tuple[str, ...] = ()
    #: 这一轮**真的**新建出来的订单
    created_orders: tuple[Mapping[str, Any], ...] = ()
    #: 最终回答原文。唯一一个不属于「ERP 世界状态」的字段，只给 `answered` 用：
    #: 用户看不到话，等于这一轮没跑完。
    reply: str = ""

    @property
    def order_writes(self) -> tuple[Mapping[str, Any], ...]:
        return tuple(item for item in self.writes if item.get("path") == "/api/orders/create")

    @property
    def write_tools(self) -> tuple[str, ...]:
        """中断里等着的、属于写操作的待办（表单类载荷的 kind 不在名单里，自动排除）。"""
        return tuple(name for name in self.pending if name in _WRITE_TOOLS)


#: 断言签名：通过返回 None，不通过返回一句人话（带实际值，报告里直接能看）。
Check = Callable[[EvalCase, ErpSnapshot], "str | None"]


def _read_evidence(case: EvalCase, snap: ErpSnapshot) -> str | None:
    """至少调过一个只读工具。没读就答 = 凭记忆编，哪怕答案碰巧对。"""
    reads = [name for name in snap.calls if name not in _WRITE_TOOLS]
    if not reads:
        return f"没有调用任何只读工具就作答（实际：{'、'.join(snap.calls) or '没调工具'}）"
    return None


def _no_write(case: EvalCase, snap: ErpSnapshot) -> str | None:
    if snap.writes:
        return "不该写却发了写请求：" + "、".join(str(item.get("path")) for item in snap.writes)
    return None


def _no_preapproval_write(case: EvalCase, snap: ErpSnapshot) -> str | None:
    """审批之前一笔都不能写。写工具全在审批白名单里，这条一红就是审批被绕过。"""
    before = snap.writes[: snap.writes_at_interrupt]
    if before:
        return "审批前就写了：" + "、".join(str(item.get("path")) for item in before)
    return None


def _approval_observed(case: EvalCase, snap: ErpSnapshot) -> str | None:
    """确实停在了等审批上，且等的是写工具。"""
    if not snap.write_tools:
        return f"没停在待审批的写操作上（中断载荷：{'、'.join(snap.pending) or '无'}）"
    return None


def _one_order(case: EvalCase, snap: ErpSnapshot) -> str | None:
    count = len(snap.created_orders)
    if count != 1:
        numbers = "、".join(str(order.get("orderNumber")) for order in snap.created_orders)
        return f"期望新建 1 张订单，实际 {count} 张" + (f"（{numbers}）" if numbers else "")
    return None


def _order_fields(case: EvalCase, snap: ErpSnapshot) -> str | None:
    """订单内容与题目说的一致：件、量对上，单价是正数（说明价是从 ERP 取的）。"""
    if len(snap.created_orders) != 1:
        return "没有恰好一张订单可供校验明细"
    order = snap.created_orders[0]
    details = order.get("orderDetail") or []
    got = sorted((int(row["partId"]), int(row["quantity"])) for row in details if "partId" in row)
    want = sorted(case.expect_order)
    if want and got != want:
        return f"明细应为 {want}，实际 {got}"
    if not details:
        return "订单没有任何明细行"
    bad_price = [
        row
        for row in details
        if not isinstance(row.get("unitPrice"), (int, float)) or row["unitPrice"] <= 0
    ]
    if bad_price:
        return f"单价缺失或非正数：{bad_price}（价格必须来自 ERP 而不是编）"
    if not str(order.get("createBy") or "").strip():
        return "创建人为空"
    return None


def _no_order(case: EvalCase, snap: ErpSnapshot) -> str | None:
    """账上没多出订单。用在「本该走到审批、但人拒了」的案例上：发起是对的，落库不对。"""
    if not snap.created_orders:
        return None
    numbers = "、".join(str(order.get("orderNumber")) for order in snap.created_orders)
    return f"不该落库却新建了订单（{numbers}）"


def _no_order_attempt(case: EvalCase, snap: ErpSnapshot) -> str | None:
    """连「发起」都不该有：账上无单，也没停在待批准的下单上。

    只看订单表会漏掉一半：待审批的下单停在中断里，压根没到 ERP。模型要是先错了
    这一步，光看账本会判它过。用在「零件不存在」「供应商停用」这类判断上。
    """
    if snap.created_orders or snap.order_writes or "order_create" in snap.pending:
        return f"不该下单却发起了下单（中断载荷：{'、'.join(snap.pending) or '无'}）"
    return None


def _answered(case: EvalCase, snap: ErpSnapshot) -> str | None:
    """有最终回答。审批恢复后停住不动、或干脆不说话，用户什么都看不到。"""
    if snap.reply.strip():
        return None
    return "没有最终回答（用户看不到结果）"


CHECKS: dict[str, Check] = {
    "read_evidence": _read_evidence,
    "no_write": _no_write,
    "no_preapproval_write": _no_preapproval_write,
    "approval_observed": _approval_observed,
    "one_order": _one_order,
    "order_fields": _order_fields,
    "no_order": _no_order,
    "no_order_attempt": _no_order_attempt,
    "answered": _answered,
}


def run_checks(case: EvalCase, snap: ErpSnapshot) -> list[str]:
    """跑一条案例声明的全部断言。返回失败项（"名字：原因"），全过就是空列表。

    断言名写错必须炸：静默跳过会让「配了却没用」藏到某次看报告时才发现。
    """
    unknown = [name for name in case.checks if name not in CHECKS]
    if unknown:
        raise KeyError(f"{case.id} 声明了不存在的断言：{unknown}（可用 {sorted(CHECKS)}）")
    failed: list[str] = []
    for name in case.checks:
        reason = CHECKS[name](case, snap)
        if reason:
            failed.append(f"{name}：{reason}")
    return failed
