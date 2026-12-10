"""领域枚举测试：外部取值必须在入口处收敛，非法值当场炸。"""

from __future__ import annotations

import pytest

from autoparts.domain.enums import (
    BrandLevel,
    CreditRating,
    OrderStatus,
    PartCategory,
    SupplierStatus,
)
from autoparts.domain.errors import DomainError

# ---------------------------------------------------------------- SupplierStatus


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (1, SupplierStatus.ACTIVE),
        ("1", SupplierStatus.ACTIVE),
        (0, SupplierStatus.INACTIVE),
        ("0", SupplierStatus.INACTIVE),
    ],
)
def test_supplier_status_from_erp(raw: object, expected: SupplierStatus) -> None:
    assert SupplierStatus.from_erp(raw) is expected


@pytest.mark.parametrize("raw", [2, -1, "启用", None, 1.5, True])
def test_supplier_status_rejects_unknown(raw: object) -> None:
    with pytest.raises(DomainError, match="供应商状态取值非法"):
        SupplierStatus.from_erp(raw)


@pytest.mark.parametrize(
    ("label", "expected"),
    [
        ("合作中", SupplierStatus.ACTIVE),
        (" 启用 ", SupplierStatus.ACTIVE),
        ("active", SupplierStatus.ACTIVE),
        ("已停用", SupplierStatus.INACTIVE),
        ("停用", SupplierStatus.INACTIVE),
        ("Inactive", SupplierStatus.INACTIVE),
        (1, SupplierStatus.ACTIVE),
        (0, SupplierStatus.INACTIVE),
    ],
)
def test_supplier_status_from_label_accepts_human_words(
    label: object, expected: SupplierStatus
) -> None:
    """模型说的是「停用」，ERP 里是 0；翻译只该在枚举里做一次。"""
    assert SupplierStatus.from_label(label) is expected


@pytest.mark.parametrize("label", ["暂停一下", "", None, True, 2, 1.5])
def test_supplier_status_from_label_rejects_unknown(label: object) -> None:
    with pytest.raises(DomainError, match="供应商状态取值非法"):
        SupplierStatus.from_label(label)


def test_supplier_status_label_is_chinese() -> None:
    assert SupplierStatus.ACTIVE.label == "合作中"
    assert SupplierStatus.INACTIVE.label == "已停用"


# ---------------------------------------------------------------- CreditRating


@pytest.mark.parametrize(
    ("raw", "expected"),
    [("A", CreditRating.A), (" b ", CreditRating.B), ("c", CreditRating.C)],
)
def test_credit_rating_from_erp(raw: str, expected: CreditRating) -> None:
    assert CreditRating.from_erp(raw) is expected


@pytest.mark.parametrize("raw", ["E", "", None, 1, "AA"])
def test_credit_rating_rejects_unknown(raw: object) -> None:
    with pytest.raises(DomainError, match="信用评级取值非法"):
        CreditRating.from_erp(raw)


@pytest.mark.parametrize(
    ("rating", "high_risk"),
    [
        (CreditRating.A, False),
        (CreditRating.B, False),
        (CreditRating.C, True),
        (CreditRating.D, True),
    ],
)
def test_credit_rating_risk(rating: CreditRating, high_risk: bool) -> None:
    assert rating.is_high_risk is high_risk


# ---------------------------------------------------------------- BrandLevel


@pytest.mark.parametrize("level", list(BrandLevel))
def test_brand_level_round_trip(level: BrandLevel) -> None:
    assert BrandLevel.from_erp(level.value) is level


def test_brand_level_error_lists_allowed_values() -> None:
    with pytest.raises(DomainError) as excinfo:
        BrandLevel.from_erp("水货件")
    assert "原厂件" in excinfo.value.message
    assert "副厂件" in excinfo.value.message


@pytest.mark.parametrize("raw", [None, 1, ["原厂件"]])
def test_brand_level_rejects_non_string(raw: object) -> None:
    with pytest.raises(DomainError, match="件等级取值非法"):
        BrandLevel.from_erp(raw)


# ---------------------------------------------------------------- PartCategory


@pytest.mark.parametrize("category", list(PartCategory))
def test_part_category_round_trip(category: PartCategory) -> None:
    assert PartCategory.from_erp(category.value) is category


@pytest.mark.parametrize("raw", ["美容养护", "", None, 3])
def test_part_category_rejects_unknown(raw: object) -> None:
    with pytest.raises(DomainError, match="零部件分类取值非法"):
        PartCategory.from_erp(raw)


def test_enum_values_match_erp_text() -> None:
    """这些字符串是 ERP 里真实存的值，改了就会和线上数据对不上。"""
    assert PartCategory.FILTRATION.value == "滤清系统"
    assert PartCategory.BRAKING.value == "制动系统"
    assert BrandLevel.OEM.value == "原厂件"
    assert int(SupplierStatus.ACTIVE) == 1


# ---------------------------------------------------------------- OrderStatus


@pytest.mark.parametrize(
    ("raw", "expected"),
    [(0, OrderStatus.PENDING), ("4", OrderStatus.COMPLETED), (2, OrderStatus.SHIPPED)],
)
def test_order_status_from_erp(raw: object, expected: OrderStatus) -> None:
    assert OrderStatus.from_erp(raw) is expected


@pytest.mark.parametrize("raw", [5, -1, 1.5, True, "已发货", None])
def test_order_status_rejects_unknown(raw: object) -> None:
    with pytest.raises(DomainError, match="订单状态取值非法"):
        OrderStatus.from_erp(raw)


def test_order_status_labels() -> None:
    assert [status.label for status in OrderStatus] == [
        "待审核",
        "已审核",
        "已发货",
        "已收货",
        "已完成",
    ]


def test_order_status_terminal_only_for_completed() -> None:
    assert [status.is_terminal for status in OrderStatus] == [False, False, False, False, True]


def test_order_status_allowed_next_is_single_step() -> None:
    """状态机每一步只有一个后继：出现分叉就说明业务流程没定清楚。"""
    for status in OrderStatus:
        assert len(status.allowed_next) <= 1


# ---------------------------------------------------------------- OrderStatus


@pytest.mark.parametrize(
    ("label", "expected"),
    [
        ("待审核", OrderStatus.PENDING),
        ("已审核", OrderStatus.APPROVED),
        (" 已发货 ", OrderStatus.SHIPPED),
        ("已收货", OrderStatus.RECEIVED),
        ("已完成", OrderStatus.COMPLETED),
        ("approved", OrderStatus.APPROVED),
        ("2", OrderStatus.SHIPPED),
        (3, OrderStatus.RECEIVED),
    ],
)
def test_order_status_from_label(label: object, expected: OrderStatus) -> None:
    """模型说的是「已审核」，ERP 里是 1；翻译只该在枚举里做一次。"""
    assert OrderStatus.from_label(label) is expected


@pytest.mark.parametrize("label", ["随便", "", None, True, 9, 1.5])
def test_order_status_from_label_rejects_unknown(label: object) -> None:
    with pytest.raises(DomainError, match="订单状态取值非法"):
        OrderStatus.from_label(label)


def test_order_status_labels_are_chinese() -> None:
    assert [status.label for status in OrderStatus] == [
        "待审核",
        "已审核",
        "已发货",
        "已收货",
        "已完成",
    ]
