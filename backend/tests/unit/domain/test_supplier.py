"""供应商实体的不变量测试。

重点在「高风险」怎么定义：信用差、交期长、已停用是三件不同的事，
混成一个布尔值之后，前端就再也说不清为什么这单要人工确认。
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest

from autoparts.domain.enums import BrandLevel, CreditRating, SupplierStatus
from autoparts.domain.errors import DomainError
from autoparts.domain.supplier import Supplier

MakeSupplier = Callable[..., Supplier]

# ---------------------------------------------------------------- 合法构造


def test_valid_supplier(make_supplier: MakeSupplier) -> None:
    supplier = make_supplier(name="  博世汽车部件  ", phone=" +86 138-0000-0001 ")

    assert supplier.name == "博世汽车部件"
    assert supplier.phone == "+86 138-0000-0001"
    assert supplier.status is SupplierStatus.ACTIVE
    assert supplier.credit_rating is CreditRating.A
    assert supplier.brand_level is BrandLevel.OEM


@pytest.mark.parametrize(
    ("raw", "expected"),
    [(1, SupplierStatus.ACTIVE), ("0", SupplierStatus.INACTIVE)],
)
def test_status_accepts_erp_representations(
    make_supplier: MakeSupplier, raw: object, expected: SupplierStatus
) -> None:
    assert make_supplier(status=raw).status is expected


@pytest.mark.parametrize(
    ("raw", "expected"),
    [("a", CreditRating.A), (" c ", CreditRating.C), (CreditRating.D, CreditRating.D)],
)
def test_credit_rating_accepts_erp_representations(
    make_supplier: MakeSupplier, raw: object, expected: CreditRating
) -> None:
    assert make_supplier(credit_rating=raw).credit_rating is expected


@pytest.mark.parametrize("level", ["原厂件", "品牌件", "副厂件"])
def test_brand_level_accepts_all_known_values(make_supplier: MakeSupplier, level: str) -> None:
    assert make_supplier(brand_level=level).brand_level is BrandLevel(level)


# ---------------------------------------------------------------- 非法构造

INVALID_CASES: list[tuple[str, dict[str, Any], str]] = [
    ("id 为 0", {"id": 0}, "供应商 id"),
    ("名称为空", {"name": " "}, "供应商名称"),
    ("状态非法", {"status": 2}, "供应商状态"),
    ("状态是文本", {"status": "enabled"}, "供应商状态"),
    ("信用等级非法", {"credit_rating": "E"}, "信用评级"),
    ("信用等级为空", {"credit_rating": ""}, "信用评级"),
    ("联系人为空", {"contact_person": ""}, "联系人"),
    ("电话为空", {"phone": ""}, "联系电话"),
    ("电话含字母", {"phone": "138abcd0000"}, "联系电话"),
    ("电话过短", {"phone": "12345"}, "联系电话"),
    ("供货能力为空", {"supply_capacity": ""}, "供货能力"),
    ("件等级非法", {"brand_level": "水货件"}, "件等级"),
    ("交期为负", {"lead_time_days": -1}, "交货周期"),
    ("交期超上限", {"lead_time_days": 121}, "交货周期"),
    ("交期是布尔", {"lead_time_days": True}, "交货周期"),
]


@pytest.mark.parametrize(
    ("case", "overrides", "expected_fragment"),
    INVALID_CASES,
    ids=[case for case, _, _ in INVALID_CASES],
)
def test_invalid_supplier_raises_with_actionable_message(
    make_supplier: MakeSupplier, case: str, overrides: dict[str, Any], expected_fragment: str
) -> None:
    with pytest.raises(DomainError) as excinfo:
        make_supplier(**overrides)
    assert expected_fragment in excinfo.value.message


# ---------------------------------------------------------------- 派生行为


@pytest.mark.parametrize(
    ("overrides", "is_active", "is_high_risk", "is_slow", "needs_confirmation"),
    [
        ({}, True, False, False, False),  # 正常：无需确认
        ({"status": SupplierStatus.INACTIVE}, False, False, False, True),
        ({"credit_rating": CreditRating.C}, True, True, False, True),
        ({"credit_rating": CreditRating.D}, True, True, False, True),
        ({"credit_rating": CreditRating.B}, True, False, False, False),
        ({"lead_time_days": 30}, True, False, False, False),
        ({"lead_time_days": 31}, True, False, True, True),
    ],
)
def test_risk_flag_matrix(
    make_supplier: MakeSupplier,
    overrides: dict[str, Any],
    is_active: bool,
    is_high_risk: bool,
    is_slow: bool,
    needs_confirmation: bool,
) -> None:
    supplier = make_supplier(**overrides)
    assert supplier.is_active is is_active
    assert supplier.is_high_risk is is_high_risk
    assert supplier.is_slow is is_slow
    assert supplier.needs_confirmation is needs_confirmation


def test_three_risk_flags_stay_independent(make_supplier: MakeSupplier) -> None:
    """一个布尔值糊不清三件事：停用 ≠ 高风险 ≠ 交期长，前端要分别展示原因。"""
    supplier = make_supplier(
        status=SupplierStatus.INACTIVE, credit_rating=CreditRating.D, lead_time_days=60
    )
    assert (supplier.is_active, supplier.is_high_risk, supplier.is_slow) == (False, True, True)


# ---------------------------------------------------------------- 草稿（未入库）


def test_supplier_draft_has_no_id(make_supplier_draft: Any) -> None:
    draft = make_supplier_draft()

    assert not hasattr(draft, "id")
    assert draft.name == "博世汽车部件"


def test_supplier_draft_defaults_to_active() -> None:
    """新建供应商默认「合作中」：先录进来、再走审批改状态，比反着来安全。"""
    from autoparts.domain.supplier import SupplierDraft

    assert SupplierDraft(name="临时供应商").status is SupplierStatus.ACTIVE


@pytest.mark.parametrize(
    ("overrides", "expected"),
    [
        ({"name": "  "}, "供应商名称"),
        ({"phone": "abc"}, "联系电话"),
        ({"lead_time_days": 200}, "交货周期"),
        ({"credit_rating": "A+"}, "信用评级"),
        ({"brand_level": "翻新件"}, "件等级"),
        ({"status": 7}, "供应商状态"),
    ],
)
def test_invalid_supplier_draft_is_rejected(
    overrides: dict[str, Any], expected: str, make_supplier_draft: Any
) -> None:
    with pytest.raises(DomainError) as excinfo:
        make_supplier_draft(**overrides)
    assert expected in str(excinfo.value)


def test_supplier_to_draft_roundtrip(make_supplier: Any) -> None:
    supplier = make_supplier()

    assert supplier.to_draft() == supplier.to_draft()
    assert supplier.to_draft().name == supplier.name
