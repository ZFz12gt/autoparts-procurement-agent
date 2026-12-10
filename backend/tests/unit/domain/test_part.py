"""零部件实体的不变量测试。

每条用例对应采购场景里一次真实踩坑：编码抄错、车型漏填、价格填成 0、
金额用了 float。领域层的作用就是让这些错误在构造那一刻就炸，而不是在
Agent 的结论里悄悄变成一句「库存充足」。
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import FrozenInstanceError
from decimal import Decimal
from typing import Any

import pytest

from autoparts.domain.enums import PartCategory
from autoparts.domain.errors import DomainError
from autoparts.domain.part import Part

MakePart = Callable[..., Part]

# ---------------------------------------------------------------- 合法构造


def test_valid_part_is_normalized(make_part: MakePart) -> None:
    part = make_part(
        part_code=" ap-2002 ",
        oem_number=" 06l115562b ",
        name="  机油滤清器  ",
        applicable_models=["大众速腾 1.4T 2018-2022", " 大众速腾 1.4T 2018-2022 ", "奥迪A3 1.4T"],
        description="  常用保养件  ",
    )

    assert part.part_code == "AP-2002"
    assert part.oem_number == "06L115562B"
    assert part.name == "机油滤清器"
    assert part.applicable_models == ("大众速腾 1.4T 2018-2022", "奥迪A3 1.4T")
    assert part.description == "常用保养件"


def test_single_model_string_is_accepted(make_part: MakePart) -> None:
    """ERP 有的接口返回字符串而不是数组，领域层容忍这种形态，别让上游格式决定成败。"""
    assert make_part(applicable_models="宝马3系 2.0T").applicable_models == ("宝马3系 2.0T",)


def test_categories_accept_enum_or_raw_text(make_part: MakePart) -> None:
    assert make_part(category=PartCategory.BRAKING).category is PartCategory.BRAKING
    assert make_part(category="制动系统").category is PartCategory.BRAKING


def test_description_defaults_to_empty_and_none_is_tolerated(make_part: MakePart) -> None:
    assert make_part().description == ""
    assert make_part(description=None).description == ""


def test_description_is_capped(make_part: MakePart) -> None:
    assert len(make_part(description="字" * 5000).description) == 1000


# ---------------------------------------------------------------- 非法构造

INVALID_CASES: list[tuple[str, dict[str, Any], str]] = [
    ("id 为 0", {"id": 0}, "零部件 id"),
    ("id 为负", {"id": -1}, "零部件 id"),
    ("id 为布尔", {"id": True}, "零部件 id"),
    ("supplier_id 为 0", {"supplier_id": 0}, "supplier_id"),
    ("内部编码为空", {"part_code": "   "}, "内部编码"),
    ("内部编码缺前缀", {"part_code": "P-1001"}, "内部编码"),
    ("内部编码位数不足", {"part_code": "AP-12"}, "内部编码"),
    ("原厂件号为空", {"oem_number": ""}, "原厂件号"),
    ("原厂件号过短", {"oem_number": "AB1"}, "原厂件号"),
    ("原厂件号含空格", {"oem_number": "06L 115562B"}, "原厂件号"),
    ("名称为空", {"name": ""}, "零部件名称"),
    ("品牌为空", {"brand": "  "}, "品牌"),
    ("型号为空", {"model": ""}, "型号"),
    ("规格为空", {"specification": ""}, "规格"),
    ("单位为空", {"unit": ""}, "单位"),
    ("质保期为空", {"warranty_period": ""}, "质保期"),
    ("适用车型为空", {"applicable_models": ()}, "适用车型"),
    ("适用车型只有空白", {"applicable_models": ("   ",)}, "适用车型[0]"),
    ("适用车型类型错误", {"applicable_models": 123}, "适用车型"),
    ("分类非法", {"category": "美容养护"}, "零部件分类"),
    ("采购价为 0", {"purchase_price": 0}, "采购价"),
    ("采购价为负", {"purchase_price": "-1"}, "采购价"),
    ("采购价是文本", {"purchase_price": "二十"}, "采购价"),
    ("零售价为负", {"suggested_retail_price": -1}, "建议零售价"),
    ("库存预警值为负", {"stock_warning_value": -1}, "库存预警值"),
    ("库存预警值超上限", {"stock_warning_value": 10_000_001}, "库存预警值"),
    ("描述类型错误", {"description": 42}, "描述"),
]


@pytest.mark.parametrize(
    ("case", "overrides", "expected_fragment"),
    INVALID_CASES,
    ids=[case for case, _, _ in INVALID_CASES],
)
def test_invalid_part_raises_with_actionable_message(
    make_part: MakePart, case: str, overrides: dict[str, Any], expected_fragment: str
) -> None:
    with pytest.raises(DomainError) as excinfo:
        make_part(**overrides)
    assert expected_fragment in excinfo.value.message


# ---------------------------------------------------------------- 金额精度


def test_float_money_is_converted_without_binary_drift(make_part: MakePart) -> None:
    """0.1 + 0.2 在 float 里是 0.30000000000000004，落库对账时会差一分钱。"""
    part = make_part(purchase_price=0.1 + 0.2)
    assert part.purchase_price == Decimal("0.30")
    assert str(part.purchase_price) == "0.30"


def test_zero_retail_price_is_allowed(make_part: MakePart) -> None:
    """赠品/停产件的建议零售价就是 0，不能因此拒绝入库。"""
    assert make_part(suggested_retail_price=0).suggested_retail_price == Decimal("0.00")


# ---------------------------------------------------------------- 派生行为


@pytest.mark.parametrize(("stock", "expected"), [(49, True), (50, False), (51, False)])
def test_is_below_warning(make_part: MakePart, stock: int, expected: bool) -> None:
    assert make_part(stock_warning_value=50).is_below_warning(stock) is expected


def test_gross_margin_rate(make_part: MakePart) -> None:
    part = make_part(purchase_price="25.50", suggested_retail_price="58.00")
    assert part.gross_margin_rate == Decimal("56.0")


def test_gross_margin_rate_does_not_divide_by_zero(make_part: MakePart) -> None:
    assert make_part(suggested_retail_price=0).gross_margin_rate == Decimal("0.0")


def test_with_price_returns_a_new_entity(make_part: MakePart) -> None:
    original = make_part(purchase_price="25.50")
    updated = original.with_price("26.00")

    assert updated is not original
    assert updated.purchase_price == Decimal("26.00")
    assert original.purchase_price == Decimal("25.50")


# ---------------------------------------------------------------- 值对象语义


def test_part_is_immutable(make_part: MakePart) -> None:
    part = make_part()
    with pytest.raises(FrozenInstanceError):
        part.name = "改个名"  # type: ignore[misc]


def test_part_uses_slots(make_part: MakePart) -> None:
    """slots 不只是省内存：它能挡住「随手挂个临时属性」这种隐性耦合。"""
    part = make_part()
    assert not hasattr(part, "__dict__")
    with pytest.raises(AttributeError):
        part.temp_cache = {}  # type: ignore[attr-defined]


def test_equal_parts_are_equal(make_part: MakePart) -> None:
    assert make_part() == make_part()
    assert make_part(name="空气滤清器") != make_part()


# ---------------------------------------------------------------- 草稿（未入库）


def test_draft_has_no_id(make_part_draft: Any) -> None:
    """新建零部件时 ERP 才分配 id，草稿类型故意不带 id。"""
    draft = make_part_draft()
    assert not hasattr(draft, "id")
    assert draft.part_code == "AP-1001"


def test_draft_normalizes_like_part(make_part_draft: Any) -> None:
    draft = make_part_draft(part_code=" ap-3003 ", applicable_models=["宝马3系", " 宝马3系 "])

    assert draft.part_code == "AP-3003"
    assert draft.applicable_models == ("宝马3系",)


INVALID_DRAFT_CASES: list[tuple[str, dict[str, Any], str]] = [
    ("内部编码缺前缀", {"part_code": "P-1001"}, "内部编码"),
    ("车型为空", {"applicable_models": []}, "适用车型"),
    ("采购价为 0", {"purchase_price": Decimal("0")}, "采购价"),
    ("预警值为负", {"stock_warning_value": -1}, "预警值"),
    ("类别不认识", {"category": "不存在的类别"}, "类别"),
]


@pytest.mark.parametrize(("label", "overrides", "expected"), INVALID_DRAFT_CASES)
def test_invalid_draft_is_rejected(
    label: str, overrides: dict[str, Any], expected: str, make_part_draft: Any
) -> None:
    """草稿不是「随便写」的通道：字段规则与已入库零部件完全一致。"""
    with pytest.raises(DomainError) as excinfo:
        make_part_draft(**overrides)
    assert expected in str(excinfo.value), label


def test_part_to_draft_roundtrip(make_part: MakePart) -> None:
    part = make_part()
    draft = part.to_draft()

    assert draft.part_code == part.part_code
    assert draft.purchase_price == part.purchase_price
    assert draft == part.to_draft()
