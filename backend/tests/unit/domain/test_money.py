"""金额转换测试：这里错一位小数，对账时没人说得清那分钱去哪了。"""

from __future__ import annotations

from decimal import Decimal

import pytest

from autoparts.domain.errors import DomainError
from autoparts.domain.money import CENTS, MAX_MONEY, to_money


def test_precision_is_normalized_to_cents() -> None:
    assert Decimal("0.01") == CENTS
    assert to_money("12.5") == Decimal("12.50")
    assert to_money(12) == Decimal("12.00")
    assert to_money(Decimal("12")) == Decimal("12.00")


def test_float_is_converted_through_shortest_repr() -> None:
    """Decimal(0.1) 会得到 0.1000000000000000055…，str(0.1) 才是最短真值。"""
    assert to_money(0.1) == Decimal("0.10")
    assert to_money(0.1 + 0.2) == Decimal("0.30")
    assert to_money(1.005) == Decimal("1.01")


@pytest.mark.parametrize(
    ("raw", "expected"),
    [("0.005", "0.01"), ("0.004", "0.00"), ("1.005", "1.01"), ("2.675", "2.68")],
)
def test_rounding_is_half_up(raw: str, expected: str) -> None:
    """会计口径是四舍五入，不是银行家舍入（round-half-even 会把 0.005 变 0.00）。"""
    assert to_money(raw) == Decimal(expected)


def test_negative_amounts_are_allowed() -> None:
    """退货/折让需要负数，领域层不能一刀切拒绝。"""
    assert to_money("-5.5") == Decimal("-5.50")


@pytest.mark.parametrize("raw", [True, False])
def test_bool_is_rejected(raw: bool) -> None:
    """bool 是 int 的子类，不拦就会静默变成 1.00 / 0.00。"""
    with pytest.raises(DomainError, match="布尔"):
        to_money(raw)


@pytest.mark.parametrize("raw", ["二十", "", "12,5", None])
def test_non_numeric_input_is_rejected(raw: object) -> None:
    with pytest.raises(DomainError, match="不是合法数字"):
        to_money(raw)  # type: ignore[arg-type]


@pytest.mark.parametrize("raw", [float("nan"), float("inf"), Decimal("NaN"), Decimal("-Infinity")])
def test_non_finite_is_rejected(raw: object) -> None:
    with pytest.raises(DomainError, match="有限数字"):
        to_money(raw)  # type: ignore[arg-type]


def test_absurd_amount_hints_at_unit_mistake() -> None:
    """填了 1 亿以上，八成是把「分」当「元」写的。"""
    with pytest.raises(DomainError, match="单位"):
        to_money(MAX_MONEY + 1)


def test_field_name_is_included_in_message() -> None:
    with pytest.raises(DomainError, match="单价 不是合法数字"):
        to_money("abc", field="单价")
