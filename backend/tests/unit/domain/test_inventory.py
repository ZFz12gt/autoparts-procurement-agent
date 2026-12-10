"""库存实体的不变量测试。

核心是两条：低于安全库存才算预警（等于不算，否则常年一片红噪声），
以及出库不允许出成负库存（负库存等于账实不符，事后对不清）。
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import FrozenInstanceError
from typing import Any

import pytest

from autoparts.domain.errors import DomainError
from autoparts.domain.inventory import Inventory

MakeInventory = Callable[..., Inventory]

# ---------------------------------------------------------------- 合法构造


def test_valid_inventory_is_normalized(make_inventory: MakeInventory) -> None:
    inventory = make_inventory(warehouse_location=" a-01-03 ", batch_no=" b20260315-01 ")

    assert inventory.warehouse_location == "A-01-03"
    assert inventory.batch_no == "B20260315-01"


# ---------------------------------------------------------------- 非法构造

INVALID_CASES: list[tuple[str, dict[str, Any], str]] = [
    ("id 为 0", {"id": 0}, "库存 id"),
    ("part_id 为 0", {"part_id": 0}, "part_id"),
    ("零部件名为空", {"part_name": ""}, "零部件名称"),
    ("数量为负", {"quantity": -1}, "库存数量"),
    ("数量超上限", {"quantity": 1_000_001}, "库存数量"),
    ("安全库存为负", {"safe_stock": -1}, "安全库存"),
    ("库位为空", {"warehouse_location": ""}, "库位"),
    ("库位无分段", {"warehouse_location": "A01"}, "库位"),
    ("批次号过短", {"batch_no": "AB1"}, "批次号"),
    ("批次号含空格", {"batch_no": "B 2026"}, "批次号"),
    ("批次号为空", {"batch_no": ""}, "批次号"),
]


@pytest.mark.parametrize(
    ("case", "overrides", "expected_fragment"),
    INVALID_CASES,
    ids=[case for case, _, _ in INVALID_CASES],
)
def test_invalid_inventory_raises_with_actionable_message(
    make_inventory: MakeInventory, case: str, overrides: dict[str, Any], expected_fragment: str
) -> None:
    with pytest.raises(DomainError) as excinfo:
        make_inventory(**overrides)
    assert expected_fragment in excinfo.value.message


def test_zero_quantity_is_legal(make_inventory: MakeInventory) -> None:
    """库位空着不等于数据错：0 是真实的「这个批次用完了」。"""
    assert make_inventory(quantity=0).quantity == 0


# ---------------------------------------------------------------- 预警判断


@pytest.mark.parametrize(
    ("quantity", "safe_stock", "below", "shortage"),
    [
        (34, 50, True, 16),
        (49, 50, True, 1),
        (50, 50, False, 0),  # 等于安全库存不预警
        (51, 50, False, 0),
        (0, 0, False, 0),  # 安全库存为 0 时不预警
    ],
)
def test_warning_boundary(
    make_inventory: MakeInventory, quantity: int, safe_stock: int, below: bool, shortage: int
) -> None:
    inventory = make_inventory(quantity=quantity, safe_stock=safe_stock)
    assert inventory.is_below_safe is below
    assert inventory.shortage == shortage


# ---------------------------------------------------------------- 出入库


def test_inbound_returns_a_new_snapshot(make_inventory: MakeInventory) -> None:
    inventory = make_inventory(quantity=35)
    updated = inventory.with_inbound(15)

    assert updated is not inventory
    assert updated.quantity == 50
    assert inventory.quantity == 35


def test_outbound_reduces_quantity(make_inventory: MakeInventory) -> None:
    assert make_inventory(quantity=35).with_outbound(35).quantity == 0


@pytest.mark.parametrize("quantity", [0, -1])
def test_inbound_and_outbound_require_positive_delta(
    make_inventory: MakeInventory, quantity: int
) -> None:
    inventory = make_inventory()
    with pytest.raises(DomainError, match="入库数量"):
        inventory.with_inbound(quantity)
    with pytest.raises(DomainError, match="出库数量"):
        inventory.with_outbound(quantity)


def test_outbound_cannot_go_negative(make_inventory: MakeInventory) -> None:
    with pytest.raises(DomainError) as excinfo:
        make_inventory(quantity=35, part_name="机油滤清器").with_outbound(36)

    message = excinfo.value.message
    assert "36" in message
    assert "35" in message
    assert "机油滤清器" in message


def test_inventory_is_immutable(make_inventory: MakeInventory) -> None:
    inventory = make_inventory()
    with pytest.raises(FrozenInstanceError):
        inventory.quantity = 999  # type: ignore[misc]
