"""订单字段补全：缺字段时停下来问用户，而不是让模型编。

模型最容易犯的错不是答错，而是**猜**。用户说「给刹车片下单」，模型就开始编数量、
编供应商、编单价——一路编到写操作，最后审批人看到一张全是错的单子。

``ask_missing_fields`` 只解决「描述要问什么」，收集还得靠前端表单。而订单有个更硬的
需求：**校验**。订单号格式、数量必须 >= 1、单价必须 > 0、同一零件不能出现两行——
这些规则已经在 ``OrderDraft`` 里写好了，本模块不重复实现，只负责把它接成
「校验 → 中断问用户 → 解析补充 → 再校验」的回路。

和 ``ask_missing_fields`` 的分工：
- ``ask_missing_fields``：通用表单，只描述字段，不阻塞、不校验；
- ``request_order_info``：订单专用，**会中断**，最多 5 轮，直到凑出一张合法订单。

为什么这里可以中断而审批也在同一张图上：两者都是 ``interrupt()``，都靠 checkpointer
持久化。区别只在 ``kind``：``approval`` 是「要不要做」，``order_info`` 是「做的数据不全」。
"""

from __future__ import annotations

import json
import re
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Literal

from langchain_core.tools import BaseTool, tool
from langgraph.types import interrupt
from pydantic import BaseModel, ConfigDict, Field

from ...domain.errors import DomainError
from ...domain.money import to_money
from ...domain.order import OrderDetail, OrderDraft
from ...shared.envelope import ToolResult, serialize
from ...shared.errors import ParamError
from ..request_scope import current_user

__all__ = ["MAX_ROUNDS", "OrderInfoInput", "OrderLineInput", "interrupt_allowed", "order_info_tool"]

#: 最多问几轮。超过就放弃——一直追问的体验比让用户重说一遍更差。
MAX_ROUNDS = 5

#: 中断类型。前端据此决定渲染「审批卡」还是「补字段卡」。
KIND = "order_info"

#: 没有创建人时的兜底。真实姓名由上层通过 user context 传，拿不到就不编一个假名字。
DEFAULT_CREATE_BY = "采购员"

_PART_ID = re.compile(r"(?:partId|part_id|零件ID|零件 ID)\s*[=:：]?\s*(\d+)")
_QUANTITY = re.compile(r"(?:quantity|数量)\s*[=:：]?\s*(\d+)")
_PRICE = re.compile(r"(?:unitPrice|unit_price|单价)\s*[=:：]?\s*([\d.]+)")
_ORDER_NO = re.compile(r"\bPO\d{6,}\b", re.IGNORECASE)


class OrderLineInput(BaseModel):
    """一行采购明细。金额由数量 × 单价推导，不接受外部总价。"""

    model_config = ConfigDict(extra="forbid")

    part_id: int = Field(description="零部件 ID")
    quantity: int = Field(description="采购数量（件），必须 >= 1")
    unit_price: float = Field(description="采购单价（元），必须 > 0")


class OrderInfoInput(BaseModel):
    """补全工具的入参。全部可选：给多少校验多少，缺的才去问。"""

    model_config = ConfigDict(extra="forbid")

    intent: Literal["create", "update"] = Field(
        default="create", description="create 建单 / update 改单；查询类不要调用本工具"
    )
    user_request: str | None = Field(
        default=None,
        description="用户这次的原话或意图（照抄，不要改写）：用来确认真的是建单/改单。"
        "只说「查一下/算一下/看看」这类只读请求会被拒绝，不会弹补字段卡",
    )
    order_number: str | None = Field(default=None, description="订单号，如 PO20260101001")
    create_by: str | None = Field(default=None, description="创建人姓名")
    expected_arrival_date: str | None = Field(
        default=None, description="预计到货日 YYYY-MM-DD，可空"
    )
    lines: list[OrderLineInput] | None = Field(
        default=None, description="采购明细，至少一行：part_id / quantity / unit_price"
    )


#: 只读语义。模型经常把「查库存 / 算合计 / 查零件存不存在」包装成「订单缺字段」，
#: 一旦中断，一个只读任务就把会话挂在补单卡上，用户只能取消。命中这些就当只读。
_READ_ONLY_HINTS: tuple[str, ...] = (
    "不下单",
    "不用下单",
    "不创建订单",
    "无需下单",
    "不需要下单",
    "不生成订单",
    "不建单",
    "不要下单",
    "不修改订单",
    "仅查询",
    "只查询",
    "仅计算",
    "只计算",
    "仅看看",
    "只看看",
)


def interrupt_allowed(user_request: object) -> tuple[bool, str]:
    """这次调用该不该真的中断去问订单字段。返回 ``(是否允许, 拒绝原因)``。

    只用确定性规则，不做意图分类：中断的代价是会话被挂住，宁可拒绝一次让模型改用
    查询工具，也不要为一个只读问题弹一张补单卡。
    没给 ``user_request`` 时放行（不能凭「没传」就断定它是只读）。
    """
    text = str(user_request or "").strip()
    if not text:
        return True, ""
    for hint in _READ_ONLY_HINTS:
        if hint in text:
            return False, f"调用方声明了只读语义（{hint}）"
    return True, ""


def order_info_tool() -> BaseTool:
    """造一个 ``request_order_info`` 工具。每次调用新建，避免跨进程共享可变状态。"""

    @tool("request_order_info", args_schema=OrderInfoInput)
    async def request_order_info(
        intent: Literal["create", "update"] = "create",
        user_request: str | None = None,
        order_number: str | None = None,
        create_by: str | None = None,
        expected_arrival_date: str | None = None,
        lines: list[OrderLineInput] | None = None,
    ) -> str:
        """校验订单字段，缺什么就**中断**去问用户，补齐后返回一张可提交的订单。

        只在**关键字段确实缺失**（数量、件号）时用。用户把件和数量说清了就直接
        ``order_create``：它会自己校验件与供应商、单价留空就用档案价，
        先调本工具只是多花一轮。

        只用于建单/改单。``user_request`` 请照抄用户这次的原话或意图：里面说了「只查询/
        只计算/不下单」时本工具直接拒绝，不会弹补字段卡。
        它会自动补默认值（订单号、创建人），所以只有真正需要人回答的字段才会问。
        用户回答后会重新校验，最多 5 轮；补不齐就返回失败，并说明还缺什么。
        """
        if intent not in ("create", "update"):
            raise ParamError(
                f"intent 只能是 create 或 update，收到 {intent!r}",
                hint="查询/分析订单不要调用本工具，直接用 order_page / order_get",
            )

        allowed, why = interrupt_allowed(user_request)
        if not allowed:
            return serialize(
                ToolResult.failure(
                    ParamError(
                        f"{why}，这不像是建单/改单请求",
                        hint="不要重试本工具，也不要猜字段：查询用 order_page / order_get，"
                        "分析用对应查询工具；确实要下单时再按用户确认后的字段调用",
                    )
                )
            )

        draft: dict[str, Any] = {
            "order_number": (order_number or "").strip(),
            "create_by": (create_by or "").strip() or current_user() or DEFAULT_CREATE_BY,
            "expected_arrival_date": (expected_arrival_date or "").strip(),
            "lines": [_line_payload(line) for line in (lines or [])],
        }
        generated: list[str] = []

        # 单价不是「只有用户知道」的字段：它躺在零部件档案里。缺了就去问用户等于
        # 把一次中断浪费在一条查得到的数上（真事：模型同时调 part_query 和本工具，
        # 单价还没取到就中断，整个回合挂在一张补字段卡上，单子也没建）。
        if any(_price_unknown(line) for line in draft["lines"]):
            return serialize(
                ToolResult.failure(
                    ParamError(
                        "缺采购单价",
                        hint="单价从零部件档案取（part_query 返回的 purchasePrice），不要问用户；"
                        "拿到价再带上 unit_price 调用本工具",
                    )
                )
            )

        for _ in range(MAX_ROUNDS):
            draft, auto = _fill_defaults(draft, intent)
            generated.extend(auto)
            problems = _problems_of(draft)
            if not problems:
                # 必须说清「齐备 ≠ 已建单」：这个工具的返回值长得就像一张订单，
                # 模型很容易当成已经提交，然后回一句「订单已就绪，等审批」就收尾，
                # 而审批压根没发起（真事：一条下单案例就这么停在嘴上）。
                return serialize(
                    ToolResult.success(
                        _result(draft, generated),
                        meta={
                            "next": "order_create",
                            "note": "字段已齐备，但订单还没建：下一步必须调用 order_create 提交，"
                            "它会中断进入人工审批",
                        },
                    )
                )

            answer = interrupt(
                {
                    "kind": KIND,
                    "intent": intent,
                    "message": _ask_text(problems),
                    "problems": problems,
                    "missingFields": [item["field"] for item in problems],
                    "draft": draft,
                }
            )
            patch = _parse_supplement(answer)
            if patch is None:
                return serialize(
                    ToolResult.failure(
                        ParamError(
                            "用户没有提供可用的订单字段",
                            hint="不要重试本工具；告诉用户还缺哪些字段，等他补齐再下",
                        )
                    )
                )
            draft = _merge(draft, patch)

        return serialize(
            ToolResult.failure(
                ParamError(
                    f"补了 {MAX_ROUNDS} 轮订单字段仍不完整",
                    hint="把还缺的字段一次性列给用户，不要再来一轮",
                )
            )
        )

    return request_order_info


# ---------------------------------------------------------------- 内部


def _price_unknown(line: dict[str, Any]) -> bool:
    """单价没给或填了 0/负数：都算「还不知道价」，不是「用户说不要钱」。"""
    value = line.get("unit_price")
    if value is None:
        return True
    try:
        return to_money(value, field="明细单价") <= 0
    except DomainError:
        return True


def _line_payload(line: OrderLineInput) -> dict[str, Any]:
    return {
        "part_id": line.part_id,
        "quantity": line.quantity,
        "unit_price": line.unit_price,
    }


def _fill_defaults(draft: dict[str, Any], intent: str) -> tuple[dict[str, Any], list[str]]:
    """能推导的字段直接补，少问一轮。返回新草稿与被自动填上的字段名。"""
    filled: list[str] = []
    result = dict(draft)
    if intent == "create" and not result.get("order_number"):
        # PO + 年月日 + 时分秒：6 位以上数字，符合订单号规则，且同一秒内不会撞车。
        result["order_number"] = f"PO{datetime.now().strftime('%Y%m%d%H%M%S')}"
        filled.append("order_number")
    return result, filled


def _problems_of(draft: dict[str, Any]) -> list[dict[str, str]]:
    """按 ``OrderDraft`` 的规则校验。一条一问题，一次全报——让用户一次补齐。"""
    problems: list[dict[str, str]] = []
    if not draft.get("lines"):
        problems.append({"field": "lines", "message": "还没有任何采购明细（至少一行）"})
        return problems

    details: list[OrderDetail] = []
    for index, line in enumerate(draft["lines"]):
        where = f"lines[{index}]"
        try:
            details.append(
                OrderDetail(
                    part_id=line.get("part_id"),
                    quantity=line.get("quantity"),
                    unit_price=to_money(line.get("unit_price"), field=f"{where}.unit_price"),
                )
            )
        except DomainError as exc:
            problems.append({"field": where, "message": str(exc)})

    if problems:
        return problems

    try:
        OrderDraft(
            order_number=str(draft.get("order_number") or ""),
            details=tuple(details),
            create_by=str(draft.get("create_by") or ""),
            expected_arrival_date=_to_date(draft.get("expected_arrival_date")),
        )
    except DomainError as exc:
        problems.append({"field": _guess_field(str(exc)), "message": str(exc)})
    return problems


def _guess_field(message: str) -> str:
    for key in ("订单号", "订单明细", "创建人", "预计到货日"):
        if key in message:
            return {
                "订单号": "order_number",
                "订单明细": "lines",
                "创建人": "create_by",
                "预计到货日": "expected_arrival_date",
            }[key]
    return "order"


def _to_date(value: Any) -> date | None:
    text = str(value or "").strip()
    if not text:
        return None
    try:
        return date.fromisoformat(text)
    except ValueError:
        raise DomainError(f"预计到货日必须是 YYYY-MM-DD，收到 {text!r}") from None


def _ask_text(problems: list[dict[str, str]]) -> str:
    lines = [f"- {item['field']}：{item['message']}" for item in problems]
    return "这张订单还差这些信息，请补齐：\n" + "\n".join(lines)


def _result(draft: dict[str, Any], generated: list[str]) -> dict[str, Any]:
    """给模型的可提交订单。字段名与 ``order_create`` 的入参对齐，减少一次翻译。

    行金额与总额都从 ``OrderDetail.amount`` 取：那里是 Decimal + 四舍五入，和真正
    建单的金额是同一份计算。在这里另算一遍 float 会与订单差一分钱，
    模型据此告诉用户的总额就是错的。
    """
    details = [
        OrderDetail(
            part_id=line["part_id"],
            quantity=line["quantity"],
            unit_price=to_money(line["unit_price"], field="明细单价"),
        )
        for line in draft["lines"]
    ]
    payload: dict[str, Any] = {
        "orderNumber": draft["order_number"],
        "createBy": draft["create_by"],
        "lines": [
            {
                "part_id": detail.part_id,
                "quantity": detail.quantity,
                "unit_price": float(detail.unit_price),
            }
            for detail in details
        ],
        "totalAmount": float(sum((detail.amount for detail in details), Decimal("0"))),
    }
    if draft.get("expected_arrival_date"):
        payload["expectedArrivalDate"] = draft["expected_arrival_date"]
    if generated:
        # 明确告诉模型哪些值是系统补的：它要在回答里说明，不能当成用户说的
        payload["autoFilled"] = sorted(set(generated))
    return payload


def _parse_supplement(answer: Any) -> dict[str, Any] | None:
    """把用户的补充解析成字段补丁。解析不出来返回 None（= 放弃这一轮）。"""
    if isinstance(answer, dict):
        patch = answer.get("data", answer.get("values", answer))
        return patch if isinstance(patch, dict) and patch else None
    text = str(answer or "").strip()
    if not text:
        return None

    candidate = text.removeprefix("```json").removeprefix("```").removesuffix("```").strip()
    if candidate.startswith("{"):
        try:
            parsed = json.loads(candidate)
        except ValueError:
            parsed = None
        if isinstance(parsed, dict):
            return parsed

    return _parse_free_text(text) or None


def _parse_free_text(text: str) -> dict[str, Any]:
    """自由文本：「零件ID=5 数量100 单价25.5」这类说法直接抠出来。

    只认带标签的数字。裸数字（「买 100 个」）不知道属于哪个字段，猜错比问一句更贵。
    """
    patch: dict[str, Any] = {}
    order_no = _ORDER_NO.search(text)
    if order_no:
        patch["order_number"] = order_no.group(0).upper()

    part_id = _PART_ID.search(text)
    quantity = _QUANTITY.search(text)
    price = _PRICE.search(text)
    if part_id and quantity and price:
        patch["lines"] = [
            {
                "part_id": int(part_id.group(1)),
                "quantity": int(quantity.group(1)),
                "unit_price": float(price.group(1)),
            }
        ]
    arrival = re.search(r"\d{4}-\d{2}-\d{2}", text)
    if arrival and "到货" in text:
        patch["expected_arrival_date"] = arrival.group(0)
    return patch


def _merge(draft: dict[str, Any], patch: dict[str, Any]) -> dict[str, Any]:
    """合并补丁。``lines`` 整份替换而不是追加：用户补的是「这张单的明细」，
    追加会让他改一次就多出一行重复零件（然后被「同件不可重复」挡住，白跑一轮）。"""
    merged = dict(draft)
    if "order_number" in patch:
        merged["order_number"] = str(patch["order_number"]).strip()
    if "create_by" in patch:
        merged["create_by"] = str(patch["create_by"]).strip()
    if "expected_arrival_date" in patch:
        merged["expected_arrival_date"] = str(patch["expected_arrival_date"]).strip()
    lines = patch.get("lines", patch.get("orderDetail"))
    if isinstance(lines, list) and lines:
        merged["lines"] = [_normalize_line(item) for item in lines]
    return merged


def _normalize_line(item: Any) -> dict[str, Any]:
    """兼容两种字段命名：ERP 的驼峰（partId）与工具层的蛇形（part_id）。"""
    if not isinstance(item, dict):
        return {"part_id": item, "quantity": None, "unit_price": None}
    return {
        "part_id": item.get("part_id", item.get("partId")),
        "quantity": item.get("quantity"),
        "unit_price": item.get("unit_price", item.get("unitPrice")),
    }
