"""读模型测试。

读模型守的是「一份统计是否自洽」，不是「一条数据是否合法」。
最有价值的一条：分组之和必须等于总数——对不上就说明上游统计口径有问题，
这种时候给结论比不给结论危险得多。
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

import pytest

from autoparts.domain.enums import OrderStatus
from autoparts.domain.errors import DomainError
from autoparts.domain.views import OrderLineView, OrderStatistics

LINE_DEFAULTS: dict[str, Any] = {
    "order_id": 1,
    "order_number": "PO20260101001",
    "part_id": 7,
    "part_name": "机油滤清器",
    "quantity": 10,
    "unit_price": Decimal("25.50"),
    "status": OrderStatus.APPROVED,
    "create_time": datetime(2026, 1, 1, 9, 0, tzinfo=UTC),
}


def make_line(**overrides: Any) -> OrderLineView:
    return OrderLineView(**{**LINE_DEFAULTS, **overrides})


# ---------------------------------------------------------------- OrderLineView


def test_line_amount() -> None:
    assert make_line(quantity=10, unit_price="25.50").amount == Decimal("255.00")


INVALID_LINES: list[tuple[str, dict[str, Any], str]] = [
    ("order_id 为 0", {"order_id": 0}, "订单 id"),
    ("订单号为空", {"order_number": ""}, "订单号"),
    ("part_id 为 0", {"part_id": 0}, "part_id"),
    ("零部件名为空", {"part_name": ""}, "零部件名称"),
    ("数量为 0", {"quantity": 0}, "数量"),
    ("单价为 0", {"unit_price": 0}, "单价"),
    ("状态非法", {"status": 9}, "订单状态"),
    ("下单时间给了 date", {"create_time": date(2026, 1, 1)}, "下单时间"),
]


@pytest.mark.parametrize(
    ("case", "overrides", "fragment"),
    INVALID_LINES,
    ids=[case for case, _, _ in INVALID_LINES],
)
def test_invalid_line(case: str, overrides: dict[str, Any], fragment: str) -> None:
    with pytest.raises(DomainError) as excinfo:
        make_line(**overrides)
    assert fragment in excinfo.value.message


# ---------------------------------------------------------------- OrderStatistics


def test_statistics_without_breakdown() -> None:
    stats = OrderStatistics(total_orders=12, total_amount="3456.78")
    assert stats.by_status == ()
    assert stats.total_amount == Decimal("3456.78")


def test_statistics_with_consistent_breakdown() -> None:
    stats = OrderStatistics(
        total_orders=10,
        total_amount=1000,
        by_status=((OrderStatus.PENDING, 3), (OrderStatus.COMPLETED, 7)),
    )
    assert stats.count_of(OrderStatus.PENDING) == 3
    assert stats.count_of(OrderStatus.SHIPPED) == 0


def test_breakdown_must_sum_to_total() -> None:
    with pytest.raises(DomainError) as excinfo:
        OrderStatistics(
            total_orders=10,
            total_amount=1000,
            by_status=((OrderStatus.PENDING, 3),),
        )
    message = excinfo.value.message
    assert "3" in message
    assert "10" in message
    assert "统计口径" in message


def test_duplicate_status_in_breakdown() -> None:
    with pytest.raises(DomainError, match="重复出现"):
        OrderStatistics(
            total_orders=2,
            total_amount=10,
            by_status=((OrderStatus.PENDING, 1), (OrderStatus.PENDING, 1)),
        )


@pytest.mark.parametrize(
    ("total_orders", "total_amount", "fragment"),
    [
        (-1, 0, "订单总数"),
        (0, "-1", "订单总额"),
        (0, "abc", "订单总额"),
    ],
)
def test_invalid_statistics_numbers(total_orders: int, total_amount: object, fragment: str) -> None:
    with pytest.raises(DomainError) as excinfo:
        OrderStatistics(total_orders=total_orders, total_amount=total_amount)  # type: ignore[arg-type]
    assert fragment in excinfo.value.message


@pytest.mark.parametrize("by_status", ["PENDING", ((1, 1, 1),), ((0, "一"),)])
def test_invalid_breakdown_shape(by_status: object) -> None:
    with pytest.raises(DomainError):
        OrderStatistics(total_orders=1, total_amount=1, by_status=by_status)  # type: ignore[arg-type]
