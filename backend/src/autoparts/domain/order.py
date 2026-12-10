"""采购订单与明细，以及状态机。

订单是整个采购链路里唯一「写操作」的核心对象，所以规则写得比实体更硬：
- 同一单里同一零部件只能出现一行：两行价格不同时，财务和仓库看到的是两个事实；
- 金额一律由明细推导，不接受外部传入总额（传进来的总额和明细对不上是最常见的脏数据）；
- 状态只能沿 _TRANSITIONS 前进，非法流转当场拒绝并说明当前状态与目标状态。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field, fields, replace
from datetime import date, datetime
from decimal import ROUND_HALF_UP, Decimal

from .enums import OrderStatus
from .errors import DomainError
from .money import CENTS, to_money
from .validation import require_id, require_int, require_text

__all__ = ["OrderDetail", "OrderDraft", "PurchaseOrder"]

#: 订单号：PO + 至少 6 位数字（如 PO20260101001）
_ORDER_NUMBER = re.compile(r"^PO\d{6,}$")

#: 单行数量上限。超过它几乎一定是把「件」写成了「个」以外的单位。
MAX_LINE_QUANTITY = 1_000_000


@dataclass(frozen=True, slots=True)
class OrderDetail:
    """一行订单明细。金额由数量 × 单价推导，不接受外部给总额。"""

    part_id: int
    quantity: int
    unit_price: Decimal

    def __post_init__(self) -> None:
        object.__setattr__(self, "part_id", require_id("明细 part_id", self.part_id))
        object.__setattr__(
            self,
            "quantity",
            require_int("明细数量", self.quantity, minimum=1, maximum=MAX_LINE_QUANTITY),
        )
        price = to_money(self.unit_price, field="明细单价")
        if price <= 0:
            raise DomainError(f"明细单价必须 > 0，收到 {price}")
        object.__setattr__(self, "unit_price", price)

    @property
    def amount(self) -> Decimal:
        """行金额，量化到分。"""
        return (self.unit_price * self.quantity).quantize(CENTS, rounding=ROUND_HALF_UP)


def default_create_time() -> datetime:
    """下单时间默认值：本地当前时间（秒级，去掉微秒便于对账）。"""
    return datetime.now().replace(microsecond=0)


@dataclass(frozen=True, slots=True)
class OrderDraft:
    """未下单的采购订单：除 id 与状态外与 PurchaseOrder 一致。

    id 由 ERP 分配；状态由 ERP 固定为待审核（新建即提交审批）。字段规则只在这里写一次，
    PurchaseOrder 构造时借它拿归一化结果——同 PartDraft / SupplierDraft 的做法。
    """

    order_number: str
    details: tuple[OrderDetail, ...]
    create_by: str
    expected_arrival_date: date | None = None
    create_time: datetime = field(default_factory=default_create_time)

    def __post_init__(self) -> None:
        object.__setattr__(self, "order_number", self._check_number(self.order_number))
        object.__setattr__(self, "details", self._check_details(self.details))
        object.__setattr__(self, "create_by", require_text("创建人", self.create_by, max_length=50))
        object.__setattr__(self, "create_time", self._check_time(self.create_time))
        object.__setattr__(
            self,
            "expected_arrival_date",
            self._check_arrival(self.expected_arrival_date, self.create_time),
        )

    # ---------- 校验 helper ----------
    @staticmethod
    def _check_number(value: object) -> str:
        text = require_text("订单号", value, max_length=32).upper()
        if not _ORDER_NUMBER.match(text):
            raise DomainError(
                f"订单号格式应为 PO 加至少 6 位数字（如 PO20260101001），收到 {text!r}"
            )
        return text

    @staticmethod
    def _check_details(value: object) -> tuple[OrderDetail, ...]:
        if not isinstance(value, tuple | list):
            raise DomainError(f"订单明细必须是列表，收到 {type(value).__name__}")
        if not value:
            raise DomainError("订单明细不能为空，至少需要一行")
        details: list[OrderDetail] = []
        seen: dict[int, int] = {}
        for index, item in enumerate(value):
            if not isinstance(item, OrderDetail):
                raise DomainError(
                    f"订单明细[{index}] 必须是 OrderDetail，收到 {type(item).__name__}"
                )
            if item.part_id in seen:
                raise DomainError(
                    f"同一零部件在订单里出现了多次：partId={item.part_id}"
                    f"（第 {seen[item.part_id]} 行与第 {index} 行），请合并为一行"
                )
            seen[item.part_id] = index
            details.append(item)
        return tuple(details)

    @staticmethod
    def _check_time(value: object) -> datetime:
        if not isinstance(value, datetime):
            raise DomainError(f"创建时间必须是 datetime，收到 {type(value).__name__}")
        return value

    @staticmethod
    def _check_arrival(value: object, create_time: datetime) -> date | None:
        if value is None:
            return None
        if isinstance(value, datetime) or not isinstance(value, date):
            raise DomainError(f"预计到货日必须是 date（不含时间），收到 {type(value).__name__}")
        if value < create_time.date():
            raise DomainError(f"预计到货日 {value} 早于下单日期 {create_time.date()}")
        return value

#: OrderDraft 的字段名（顺序固定）。PurchaseOrder 用它把归一化结果抄回来。
_DRAFT_FIELDS: tuple[str, ...] = tuple(item.name for item in fields(OrderDraft))


@dataclass(frozen=True, slots=True)
class PurchaseOrder:
    """采购订单。状态变更返回新对象，历史状态由调用方决定要不要留痕。"""

    id: int
    order_number: str
    details: tuple[OrderDetail, ...]
    status: OrderStatus
    create_by: str
    create_time: datetime
    expected_arrival_date: date | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "id", require_id("订单 id", self.id))
        object.__setattr__(self, "status", OrderStatus.from_erp(self.status))
        draft = self.to_draft()
        for name in _DRAFT_FIELDS:
            object.__setattr__(self, name, getattr(draft, name))

    def to_draft(self) -> OrderDraft:
        return OrderDraft(**{name: getattr(self, name) for name in _DRAFT_FIELDS})

    # ---------- 派生 ----------
    @property
    def total_amount(self) -> Decimal:
        """订单总额：由明细求和，不信任任何外部传入的总额。"""
        return sum((detail.amount for detail in self.details), Decimal("0.00")).quantize(CENTS)

    @property
    def item_count(self) -> int:
        """明细行数（不是件数）。"""
        return len(self.details)

    @property
    def total_quantity(self) -> int:
        return sum(detail.quantity for detail in self.details)

    @property
    def part_ids(self) -> tuple[int, ...]:
        return tuple(detail.part_id for detail in self.details)

    # ---------- 状态机 ----------
    def can_transition_to(self, target: OrderStatus) -> bool:
        return target in self.status.allowed_next

    def with_status(self, target: OrderStatus) -> PurchaseOrder:
        """流转到目标状态，非法流转抛 DomainError 并说明原因。"""
        target = OrderStatus.from_erp(target)
        if not self.can_transition_to(target):
            allowed = "、".join(
                f"{item.value}({item.label})" for item in sorted(self.status.allowed_next)
            )
            raise DomainError(
                f"订单 {self.order_number} 不能从 {self.status.value}({self.status.label}) "
                f"流转到 {target.value}({target.label})；"
                f"允许的下一步：{allowed or '无（已是终态）'}"
            )
        return replace(self, status=target)

    def with_details(self, details: tuple[OrderDetail, ...]) -> PurchaseOrder:
        """改明细：只有待审核状态可以改。

        已审核之后改数量，等于让审批结论失效，必须重新走审批。
        """
        if self.status is not OrderStatus.PENDING:
            raise DomainError(
                f"订单 {self.order_number} 当前为 {self.status.label}，"
                f"只有待审核状态可以修改明细"
            )
        return replace(self, details=details)
