"""采购订单不变量与状态机测试。

订单是采购链路里唯一的写操作核心，所以测三件事最重要：
金额必须由明细推导、重复零部件必须拦住、状态只能前进不能跳跃或回退。
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import FrozenInstanceError
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

import pytest

from autoparts.domain.enums import OrderStatus
from autoparts.domain.errors import DomainError
from autoparts.domain.order import OrderDetail, PurchaseOrder

MakeDetail = Callable[..., OrderDetail]
MakeOrder = Callable[..., PurchaseOrder]

# ---------------------------------------------------------------- 明细


def test_detail_amount_is_quantity_times_price(make_detail: MakeDetail) -> None:
    assert make_detail(quantity=10, unit_price="25.50").amount == Decimal("255.00")


def test_detail_price_is_normalized_to_cents(make_detail: MakeDetail) -> None:
    """单价 25.555 量化成 25.56 后再乘数量，避免总额出现三位小数。"""
    detail = make_detail(quantity=3, unit_price="25.555")
    assert detail.unit_price == Decimal("25.56")
    assert detail.amount == Decimal("76.68")


INVALID_DETAILS: list[tuple[str, dict[str, Any], str]] = [
    ("part_id 为 0", {"part_id": 0}, "明细 part_id"),
    ("数量为 0", {"quantity": 0}, "明细数量"),
    ("数量为负数", {"quantity": -5}, "明细数量"),
    ("单价为 0", {"unit_price": 0}, "明细单价"),
    ("单价为负", {"unit_price": "-1"}, "明细单价"),
    ("单价是文本", {"unit_price": "二十五"}, "明细单价"),
]


@pytest.mark.parametrize(
    ("case", "overrides", "fragment"),
    INVALID_DETAILS,
    ids=[case for case, _, _ in INVALID_DETAILS],
)
def test_invalid_detail(
    make_detail: MakeDetail, case: str, overrides: dict[str, Any], fragment: str
) -> None:
    with pytest.raises(DomainError) as excinfo:
        make_detail(**overrides)
    assert fragment in excinfo.value.message


# ---------------------------------------------------------------- 订单构造


def test_valid_order(make_order: MakeOrder) -> None:
    order = make_order(order_number=" po20260101001 ", create_by=" 张伟 ")
    assert order.order_number == "PO20260101001"
    assert order.create_by == "张伟"
    assert order.status is OrderStatus.PENDING


def test_arrival_date_is_optional(make_order: MakeOrder) -> None:
    assert make_order(expected_arrival_date=None).expected_arrival_date is None


INVALID_ORDERS: list[tuple[str, dict[str, Any], str]] = [
    ("id 为 0", {"id": 0}, "订单 id"),
    ("订单号为空", {"order_number": ""}, "订单号"),
    ("订单号缺前缀", {"order_number": "20260101001"}, "订单号"),
    ("订单号数字不足", {"order_number": "PO12345"}, "订单号"),
    ("订单号带后缀", {"order_number": "PO20260101001A"}, "订单号"),
    ("明细为空", {"details": ()}, "订单明细"),
    ("明细不是列表", {"details": "PO"}, "订单明细"),
    ("明细元素类型错", {"details": ({"partId": 1},)}, "订单明细[0]"),
    ("状态非法", {"status": 9}, "订单状态"),
    ("创建人为空", {"create_by": " "}, "创建人"),
    ("创建时间给了 date", {"create_time": date(2026, 1, 1)}, "创建时间"),
    ("预计到货日给了 datetime", {"expected_arrival_date": datetime(2026, 1, 10)}, "预计到货日"),
    ("预计到货日早于下单日", {"expected_arrival_date": date(2025, 12, 31)}, "早于下单日期"),
]


@pytest.mark.parametrize(
    ("case", "overrides", "fragment"),
    INVALID_ORDERS,
    ids=[case for case, _, _ in INVALID_ORDERS],
)
def test_invalid_order(
    make_order: MakeOrder, case: str, overrides: dict[str, Any], fragment: str
) -> None:
    with pytest.raises(DomainError) as excinfo:
        make_order(**overrides)
    assert fragment in excinfo.value.message


def test_duplicate_part_ids_are_rejected(make_detail: MakeDetail, make_order: MakeOrder) -> None:
    """同一零部件出现两行且价格不同时，财务和仓库看到的是两个事实。"""
    with pytest.raises(DomainError) as excinfo:
        make_order(
            details=(
                make_detail(part_id=7, quantity=1),
                make_detail(part_id=7, quantity=2),
            )
        )
    message = excinfo.value.message
    assert "partId=7" in message
    assert "合并" in message


# ---------------------------------------------------------------- 派生金额


def test_total_amount_sums_all_details(make_detail: MakeDetail, make_order: MakeOrder) -> None:
    order = make_order(
        details=(
            make_detail(part_id=1, quantity=10, unit_price="25.50"),
            make_detail(part_id=2, quantity=4, unit_price="68.00"),
        )
    )
    assert order.total_amount == Decimal("527.00")
    assert order.item_count == 2
    assert order.total_quantity == 14
    assert order.part_ids == (1, 2)


def test_total_amount_has_no_float_drift(make_detail: MakeDetail, make_order: MakeOrder) -> None:
    order = make_order(
        details=(
            make_detail(part_id=1, quantity=1, unit_price=0.1),
            make_detail(part_id=2, quantity=1, unit_price=0.2),
        )
    )
    assert order.total_amount == Decimal("0.30")


# ---------------------------------------------------------------- 状态机

HAPPY_PATH = [
    OrderStatus.PENDING,
    OrderStatus.APPROVED,
    OrderStatus.SHIPPED,
    OrderStatus.RECEIVED,
    OrderStatus.COMPLETED,
]


def test_happy_path_walks_through_all_states(make_order: MakeOrder) -> None:
    order = make_order()
    visited = [order.status]
    while (next_status := order.status.next_status) is not None:
        order = order.with_status(next_status)
        visited.append(order.status)
    assert visited == HAPPY_PATH


def test_status_change_returns_a_new_object(make_order: MakeOrder) -> None:
    order = make_order()
    approved = order.with_status(OrderStatus.APPROVED)

    assert approved is not order
    assert approved.status is OrderStatus.APPROVED
    assert order.status is OrderStatus.PENDING


@pytest.mark.parametrize(
    ("current", "target"),
    [
        (OrderStatus.PENDING, OrderStatus.SHIPPED),  # 跳步
        (OrderStatus.PENDING, OrderStatus.COMPLETED),  # 跳到终态
        (OrderStatus.APPROVED, OrderStatus.PENDING),  # 回退
        (OrderStatus.SHIPPED, OrderStatus.APPROVED),  # 回退
        (OrderStatus.COMPLETED, OrderStatus.COMPLETED),  # 原地
        (OrderStatus.COMPLETED, OrderStatus.PENDING),  # 从终态往回走
    ],
)
def test_illegal_transitions_are_rejected(
    make_order: MakeOrder, current: OrderStatus, target: OrderStatus
) -> None:
    with pytest.raises(DomainError) as excinfo:
        make_order(status=current).with_status(target)

    message = excinfo.value.message
    assert "不能从" in message
    assert "允许的下一步" in message


def test_illegal_transition_message_names_current_state(make_order: MakeOrder) -> None:
    with pytest.raises(DomainError) as excinfo:
        make_order(status=OrderStatus.PENDING).with_status(OrderStatus.SHIPPED)

    assert "待审核" in excinfo.value.message
    assert "1(已审核)" in excinfo.value.message


@pytest.mark.parametrize(
    ("current", "allowed"),
    [
        (OrderStatus.PENDING, {OrderStatus.APPROVED}),
        (OrderStatus.APPROVED, {OrderStatus.SHIPPED}),
        (OrderStatus.SHIPPED, {OrderStatus.RECEIVED}),
        (OrderStatus.RECEIVED, {OrderStatus.COMPLETED}),
        (OrderStatus.COMPLETED, set()),
    ],
)
def test_can_transition_to(
    make_order: MakeOrder, current: OrderStatus, allowed: set[OrderStatus]
) -> None:
    order = make_order(status=current)
    for target in OrderStatus:
        assert order.can_transition_to(target) is (target in allowed)


def test_terminal_state_cannot_move_anywhere(make_order: MakeOrder) -> None:
    order = make_order(status=OrderStatus.COMPLETED)
    assert order.status.is_terminal is True
    assert order.status.next_status is None


# ---------------------------------------------------------------- 改明细


def test_details_can_only_change_before_approval(
    make_detail: MakeDetail, make_order: MakeOrder
) -> None:
    approved = make_order(status=OrderStatus.APPROVED)
    with pytest.raises(DomainError, match="只有待审核状态可以修改明细"):
        approved.with_details((make_detail(part_id=2),))


def test_details_update_returns_a_new_object(
    make_detail: MakeDetail, make_order: MakeOrder
) -> None:
    order = make_order()
    updated = order.with_details((make_detail(part_id=2, quantity=1, unit_price="10.00"),))

    assert updated.total_amount == Decimal("10.00")
    assert order.total_amount == Decimal("255.00")


def test_order_create_time_must_be_aware_but_we_do_not_guess_timezone(
    make_order: MakeOrder,
) -> None:
    """naive datetime 允许通过——但那必须由调用方显式决定，域层不做隐式补时区。"""
    naive = datetime(2026, 1, 1, 9, 0)
    assert make_order(create_time=naive).create_time == naive


def test_order_is_immutable(make_order: MakeOrder) -> None:
    order = make_order()
    with pytest.raises(FrozenInstanceError):
        order.status = OrderStatus.COMPLETED  # type: ignore[misc]


def test_order_default_status_is_pending(make_order: MakeOrder) -> None:
    assert isinstance(make_order(), PurchaseOrder)
    assert isinstance(make_order().details[0], OrderDetail)
    assert make_order(create_time=datetime(2026, 1, 1, tzinfo=UTC)).status is OrderStatus.PENDING


# ---------------------------------------------------------------- 草稿（未下单）


def test_draft_has_no_id_and_defaults_create_time(make_order_draft: Any) -> None:
    """下单时间默认取当前时间：新建订单时让调用方填时间只会填错。"""
    draft = make_order_draft()

    assert not hasattr(draft, "id")
    assert draft.create_time.tzinfo is None
    assert abs((datetime.now() - draft.create_time).total_seconds()) < 60


def test_draft_rejects_arrival_before_its_own_create_time(make_order_draft: Any) -> None:
    with pytest.raises(DomainError, match="早于下单日期"):
        make_order_draft(
            create_time=datetime(2026, 3, 1, 9, 0),
            expected_arrival_date=date(2026, 2, 1),
        )


def test_order_to_draft_roundtrip(make_order: Any) -> None:
    order = make_order()

    assert order.to_draft().order_number == order.order_number
    assert order.to_draft() == order.to_draft()
