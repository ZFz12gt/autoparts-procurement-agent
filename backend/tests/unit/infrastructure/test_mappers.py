"""映射器测试：ERP 的 camelCase + 宽松类型 → 领域实体的严格类型。

这是全项目唯一允许做字段名转换的地方，所以每条断言都在钉「契约」：
字段名错了、金额变 float 了、日期格式变了，都要在这里炸，而不是在下游算出个 0。
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

import pytest

from autoparts.domain.enums import (
    BrandLevel,
    CreditRating,
    OrderStatus,
    PartCategory,
    SupplierStatus,
)
from autoparts.infrastructure.erp.mappers import (
    details_to_payload,
    order_to_payload,
    part_to_payload,
    supplier_to_payload,
    to_inventory,
    to_order,
    to_order_line_view,
    to_order_statistics,
    to_page,
    to_part,
    to_supplier,
)
from autoparts.shared.errors import InfrastructureError
from autoparts.shared.pagination import PageQuery

RAW_PART: dict[str, Any] = {
    "id": 1,
    "partCode": "AP-1001",
    "oemNumber": "06L115562B",
    "name": "机油滤清器",
    "brand": "曼牌",
    "model": "W712/95",
    "applicableModels": ["大众速腾 1.4T 2018-2022", "奥迪A3 1.4T"],
    "specification": "M20x1.5",
    "unit": "个",
    "purchasePrice": 25.5,
    "suggestedRetailPrice": 58.0,
    "stockWarningValue": 50,
    "supplierId": 1,
    "category": "滤清系统",
    "warrantyPeriod": "12个月/2万公里",
    "description": "常用保养件",
}

RAW_SUPPLIER: dict[str, Any] = {
    "id": 1,
    "name": "博世汽车部件",
    "status": 1,
    "creditRating": "A",
    "contactPerson": "张伟",
    "phone": "13800000001",
    "supplyCapacity": "月供 5000 件",
    "brandLevel": "原厂件",
    "leadTimeDays": 7,
}

RAW_INVENTORY: dict[str, Any] = {
    "id": 1,
    "partId": 1,
    "partName": "机油滤清器",
    "quantity": 35,
    "safeStock": 50,
    "warehouseLocation": "A-01-03",
    "batchNo": "B20260315-01",
}

RAW_ORDER: dict[str, Any] = {
    "id": 1,
    "orderNumber": "PO20260101001",
    "orderDetail": [
        {"partId": 1, "quantity": 10, "unitPrice": 25.5},
        {"partId": 2, "quantity": 4, "unitPrice": 68},
    ],
    "status": 1,
    "createBy": "张伟",
    "createTime": "2026-01-01 09:00:00",
    "expectedArrivalDate": "2026-01-10",
}


def raw(**overrides: Any) -> dict[str, Any]:
    return {**RAW_ORDER, **overrides}


# ---------------------------------------------------------------- 零部件


def test_to_part_converts_camel_case_and_types() -> None:
    part = to_part(RAW_PART)

    assert part.part_code == "AP-1001"
    assert part.oem_number == "06L115562B"
    assert part.applicable_models == ("大众速腾 1.4T 2018-2022", "奥迪A3 1.4T")
    assert part.category is PartCategory.FILTRATION
    assert part.purchase_price == Decimal("25.50")  # float 25.5 收敛到分
    assert part.suggested_retail_price == Decimal("58.00")
    assert part.description == "常用保养件"


def test_to_part_tolerates_missing_description() -> None:
    without_description = {key: value for key, value in RAW_PART.items() if key != "description"}
    assert to_part(without_description).description == ""


def test_missing_field_names_the_field_and_the_entity() -> None:
    broken = {key: value for key, value in RAW_PART.items() if key != "oemNumber"}

    with pytest.raises(InfrastructureError) as excinfo:
        to_part(broken)

    assert "oemNumber" in excinfo.value.message
    assert "零部件" in excinfo.value.message
    assert "重试" in excinfo.value.hint


def test_invalid_domain_value_is_reported_as_infrastructure_error() -> None:
    """数据是从 ERP 出来的，锅不在调用方，不能报成 ParamError 让模型改参数。"""
    with pytest.raises(InfrastructureError) as excinfo:
        to_part({**RAW_PART, "category": "美容养护"})

    assert "数据不合法" in excinfo.value.message
    assert "id=1" in excinfo.value.message


def test_identity_falls_back_when_no_identifying_field_is_usable() -> None:
    """报错里带上「谁的数据」——但四个标识字段全为空时也不能崩。"""
    broken = {**RAW_PART, "id": "", "partCode": "", "name": ""}
    with pytest.raises(InfrastructureError, match="无标识"):
        to_part(broken)


# ---------------------------------------------------------------- 供应商与库存


def test_to_supplier() -> None:
    supplier = to_supplier(RAW_SUPPLIER)

    assert supplier.status is SupplierStatus.ACTIVE
    assert supplier.credit_rating is CreditRating.A
    assert supplier.brand_level is BrandLevel.OEM
    assert supplier.lead_time_days == 7


def test_to_supplier_requires_brand_level() -> None:
    """件等级缺失不能悄悄补默认值，否则采购会误以为买的是原厂件。"""
    broken = {key: value for key, value in RAW_SUPPLIER.items() if key != "brandLevel"}
    with pytest.raises(InfrastructureError, match="brandLevel"):
        to_supplier(broken)


def test_to_inventory() -> None:
    inventory = to_inventory(RAW_INVENTORY)
    assert inventory.batch_no == "B20260315-01"
    assert inventory.is_below_safe is True


# ---------------------------------------------------------------- 订单


def test_to_order_converts_details_and_dates() -> None:
    order = to_order(RAW_ORDER)

    assert order.status is OrderStatus.APPROVED
    assert order.create_time == datetime(2026, 1, 1, 9, 0)
    assert order.expected_arrival_date == date(2026, 1, 10)
    assert order.item_count == 2
    assert order.total_amount == Decimal("527.00")  # 25.50*10 + 68.00*4


def test_to_order_accepts_datetime_objects() -> None:
    order = to_order(
        raw(createTime=datetime(2026, 1, 1, 9, 0, tzinfo=UTC), expectedArrivalDate=None)
    )
    assert order.create_time.tzinfo is not None
    assert order.expected_arrival_date is None


def test_to_order_accepts_missing_arrival_date() -> None:
    assert to_order(raw(expectedArrivalDate="")).expected_arrival_date is None


def test_to_order_accepts_datetime_for_arrival_date() -> None:
    order = to_order(raw(expectedArrivalDate=datetime(2026, 1, 10, 8, 0)))
    assert order.expected_arrival_date == date(2026, 1, 10)


@pytest.mark.parametrize(
    ("overrides", "fragment"),
    [
        ({"createTime": "01/01/2026"}, "不是合法时间"),
        ({"createTime": 20260101}, "类型非法"),
        ({"expectedArrivalDate": "2026年1月10日"}, "不是合法日期"),
        ({"expectedArrivalDate": 20260110}, "类型非法"),
        ({"orderDetail": ()}, "订单明细"),
        ({"status": 9}, "订单状态"),
    ],
)
def test_to_order_failures(overrides: dict[str, Any], fragment: str) -> None:
    with pytest.raises(InfrastructureError) as excinfo:
        to_order(raw(**overrides))
    assert fragment in excinfo.value.message


def test_to_order_line_view() -> None:
    view = to_order_line_view(
        {
            "orderId": 1,
            "orderNumber": "PO20260101001",
            "partId": 7,
            "partName": "机油滤清器",
            "quantity": 10,
            "unitPrice": 25.5,
            "status": 3,
            "createTime": "2026-01-01T09:00:00",
        }
    )
    assert view.amount == Decimal("255.00")
    assert view.status is OrderStatus.RECEIVED


# ---------------------------------------------------------------- 统计


def test_to_order_statistics_with_breakdown() -> None:
    stats = to_order_statistics(
        {
            "totalOrders": 10,
            "totalAmount": "1200.50",
            "byStatus": [{"status": 0, "count": 3}, {"status": 4, "count": 7}],
        }
    )

    assert stats.total_orders == 10
    assert stats.total_amount == Decimal("1200.50")
    assert stats.count_of(OrderStatus.COMPLETED) == 7


def test_to_order_statistics_without_breakdown() -> None:
    stats = to_order_statistics({"totalOrders": 0, "totalAmount": 0, "byStatus": []})
    assert stats.by_status == ()


def test_to_order_statistics_rejects_malformed_row() -> None:
    with pytest.raises(InfrastructureError, match="分组格式非法"):
        to_order_statistics({"totalOrders": 1, "totalAmount": 1, "byStatus": [{"count": 1}]})


# ---------------------------------------------------------------- 分页


def test_to_page_maps_rows_and_keeps_metadata() -> None:
    page = to_page(
        {"records": [RAW_PART, {**RAW_PART, "id": 2}], "total": 137, "current": 2, "size": 2},
        to_part,
        PageQuery(current=2, size=2),
    )

    assert [part.id for part in page.items] == [1, 2]
    assert page.total == 137
    assert page.has_next is True


@pytest.mark.parametrize("key", ["records", "list", "rows", "items"])
def test_to_page_accepts_all_known_row_keys(key: str) -> None:
    page = to_page({key: [RAW_PART], "total": 1}, to_part, PageQuery())
    assert page.items[0].id == 1


def test_to_page_defaults_total_to_row_count() -> None:
    page = to_page({"records": [RAW_PART]}, to_part, PageQuery())
    assert page.total == 1


def test_to_page_falls_back_to_query_for_missing_size_and_current() -> None:
    page = to_page({"records": [], "size": 0, "current": ""}, to_part, PageQuery(current=3, size=5))
    assert (page.current, page.size) == (3, 5)


def test_to_page_missing_rows_field() -> None:
    with pytest.raises(InfrastructureError, match="缺少行数组"):
        to_page({"data": []}, to_part, PageQuery())


def test_to_page_rejects_non_list_rows() -> None:
    with pytest.raises(InfrastructureError, match="不是 list"):
        to_page({"records": {"a": 1}}, to_part, PageQuery())


# ---------------------------------------------------------------- 出站


def test_part_payload_uses_erp_field_names() -> None:
    payload = part_to_payload(to_part(RAW_PART))

    assert payload["partCode"] == "AP-1001"
    assert payload["applicableModels"] == ["大众速腾 1.4T 2018-2022", "奥迪A3 1.4T"]
    assert payload["category"] == "滤清系统"
    assert "purchase_price" not in payload


def test_money_is_sent_as_exact_decimal_string() -> None:
    """JSON 数字无法表达精确小数，金额以字符串出站，避免 BinaryFloat 漂移。"""
    payload = part_to_payload(to_part(RAW_PART))
    assert payload["purchasePrice"] == "25.50"
    assert payload["suggestedRetailPrice"] == "58.00"


def test_supplier_payload_uses_erp_representations() -> None:
    payload = supplier_to_payload(to_supplier(RAW_SUPPLIER))

    assert payload["status"] == 1  # 不是 "ACTIVE"
    assert payload["creditRating"] == "A"
    assert payload["brandLevel"] == "原厂件"


def test_order_payload_round_trip() -> None:
    order = to_order(RAW_ORDER)
    payload = order_to_payload(order)

    assert payload["orderNumber"] == "PO20260101001"
    assert payload["orderDetail"] == [
        {"partId": 1, "quantity": 10, "unitPrice": "25.50"},
        {"partId": 2, "quantity": 4, "unitPrice": "68.00"},
    ]
    assert payload["expectedArrivalDate"] == "2026-01-10"


def test_order_payload_omits_absent_arrival_date() -> None:
    payload = order_to_payload(to_order(raw(expectedArrivalDate=None)))
    assert "expectedArrivalDate" not in payload


def test_details_payload_is_empty_for_empty_details() -> None:
    assert details_to_payload(()) == []
