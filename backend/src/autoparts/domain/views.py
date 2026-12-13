"""读模型：跨实体聚合后的视图。

和实体分开的理由：实体守的是「一条数据是否合法」，读模型守的是「一份统计是否自洽」。
把它们塞进同一个类，最终会得到一个既不能校验、也没人敢改的上帝对象。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal

from .enums import OrderStatus
from .errors import DomainError
from .money import CENTS, to_money
from .validation import require_id, require_int, require_text

__all__ = ["OrderLineView", "OrderStatistics"]


@dataclass(frozen=True, slots=True)
class OrderLineView:
    """订单明细行的宽视图：把订单头 + 明细 + 零部件名拼成一行，供分析与报表用。"""

    order_id: int
    order_number: str
    part_id: int
    part_name: str
    quantity: int
    unit_price: Decimal
    status: OrderStatus
    create_time: datetime

    def __post_init__(self) -> None:
        object.__setattr__(self, "order_id", require_id("订单 id", self.order_id))
        object.__setattr__(
            self, "order_number", require_text("订单号", self.order_number, max_length=32)
        )
        object.__setattr__(self, "part_id", require_id("part_id", self.part_id))
        object.__setattr__(
            self, "part_name", require_text("零部件名称", self.part_name, max_length=64)
        )
        object.__setattr__(
            self, "quantity", require_int("数量", self.quantity, minimum=1, maximum=1_000_000)
        )
        price = to_money(self.unit_price, field="单价")
        if price <= 0:
            raise DomainError(f"单价必须 > 0，收到 {price}")
        object.__setattr__(self, "unit_price", price)
        object.__setattr__(self, "status", OrderStatus.from_erp(self.status))
        if not isinstance(self.create_time, datetime):
            raise DomainError(f"下单时间必须是 datetime，收到 {type(self.create_time).__name__}")

    @property
    def amount(self) -> Decimal:
        return (self.unit_price * self.quantity).quantize(CENTS, rounding=ROUND_HALF_UP)


@dataclass(frozen=True, slots=True)
class OrderStatistics:
    """订单统计。``by_status`` 为空表示上游没给分组——此时不做一致性校验。"""

    total_orders: int
    total_amount: Decimal
    #: (状态, 数量, 金额)。金额为 None 表示上游只给了数量——此时不猜，透传给模型。
    #: 为什么金额要跟着状态一起给：不给的话，「各状态花了多少钱」只能靠翻页自己加，
    #: 实测模型会连拉五页订单去凑这个数（一次简单统计变成 6 次工具调用）。
    by_status: tuple[tuple[OrderStatus, int, Decimal | None], ...] = ()

    def __post_init__(self) -> None:
        object.__setattr__(
            self, "total_orders", require_int("订单总数", self.total_orders, minimum=0)
        )
        amount = to_money(self.total_amount, field="订单总额")
        if amount < 0:
            raise DomainError(f"订单总额不能为负，收到 {amount}")
        object.__setattr__(self, "total_amount", amount)
        object.__setattr__(self, "by_status", self._normalize(self.by_status, self.total_orders))

    @staticmethod
    def _normalize(
        value: tuple[tuple[OrderStatus, int, Decimal | None], ...], total_orders: int
    ) -> tuple[tuple[OrderStatus, int, Decimal | None], ...]:
        if not isinstance(value, tuple | list):
            raise DomainError(f"按状态分组必须是列表，收到 {type(value).__name__}")

        normalized: list[tuple[OrderStatus, int, Decimal | None]] = []
        seen: set[OrderStatus] = set()
        for index, item in enumerate(value):
            if not isinstance(item, tuple | list) or len(item) != 3:
                raise DomainError(f"按状态分组[{index}] 必须是 (状态, 数量, 金额) 三元组")
            status = OrderStatus.from_erp(item[0])
            count = require_int(f"按状态分组[{index}] 数量", item[1], minimum=0)
            amount = (
                None if item[2] is None else to_money(item[2], field=f"按状态分组[{index}] 金额")
            )
            if status in seen:
                raise DomainError(f"状态 {status.value}({status.label}) 在分组里重复出现")
            seen.add(status)
            normalized.append((status, count, amount))

        # 分组之和必须等于总数：对不上说明上游统计口径不一致，宁可不给结论。
        if normalized:
            counted = sum(count for _, count, _ in normalized)
            if counted != total_orders:
                raise DomainError(
                    f"按状态分组之和 {counted} 与订单总数 {total_orders} 不一致，统计口径有问题"
                )
        return tuple(normalized)

    def count_of(self, status: OrderStatus) -> int:
        return next((count for item, count, _ in self.by_status if item is status), 0)
