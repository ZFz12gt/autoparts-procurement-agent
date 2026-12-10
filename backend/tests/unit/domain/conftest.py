"""领域实体测试夹具。

``make_xxx()`` 的默认参数就是一份「合法数据」：测哪个字段就只覆盖哪个字段，
其他字段永远合法，报错就一定能定位到被测字段。
"""

from __future__ import annotations

from collections.abc import Callable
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
from autoparts.domain.inventory import Inventory
from autoparts.domain.order import OrderDetail, OrderDraft, PurchaseOrder
from autoparts.domain.part import Part, PartDraft
from autoparts.domain.supplier import Supplier, SupplierDraft

PART_DEFAULTS: dict[str, Any] = {
    "id": 1,
    "part_code": "AP-1001",
    "oem_number": "06L115562B",
    "name": "机油滤清器",
    "brand": "曼牌",
    "model": "W712/95",
    "applicable_models": ("大众速腾 1.4T 2018-2022",),
    "specification": "M20x1.5",
    "unit": "个",
    "purchase_price": Decimal("25.50"),
    "suggested_retail_price": Decimal("58.00"),
    "stock_warning_value": 50,
    "supplier_id": 1,
    "category": PartCategory.FILTRATION,
    "warranty_period": "12个月/2万公里",
}

SUPPLIER_DEFAULTS: dict[str, Any] = {
    "id": 1,
    "name": "博世汽车部件",
    "status": SupplierStatus.ACTIVE,
    "credit_rating": CreditRating.A,
    "contact_person": "张伟",
    "phone": "13800000001",
    "supply_capacity": "月供 5000 件",
    "brand_level": BrandLevel.OEM,
    "lead_time_days": 7,
}

INVENTORY_DEFAULTS: dict[str, Any] = {
    "id": 1,
    "part_id": 1,
    "part_name": "机油滤清器",
    "quantity": 35,
    "safe_stock": 50,
    "warehouse_location": "A-01-03",
    "batch_no": "B20260315-01",
}

DETAIL_DEFAULTS: dict[str, Any] = {
    "part_id": 1,
    "quantity": 10,
    "unit_price": Decimal("25.50"),
}

ORDER_DEFAULTS: dict[str, Any] = {
    "id": 1,
    "order_number": "PO20260101001",
    "details": (OrderDetail(**DETAIL_DEFAULTS),),
    "status": OrderStatus.PENDING,
    "create_by": "张伟",
    "create_time": datetime(2026, 1, 1, 9, 0, tzinfo=UTC),
    "expected_arrival_date": date(2026, 1, 10),
}

MakePart = Callable[..., Part]
MakeSupplier = Callable[..., Supplier]
MakeInventory = Callable[..., Inventory]
MakeDetail = Callable[..., OrderDetail]
MakeOrder = Callable[..., PurchaseOrder]


@pytest.fixture
def make_part() -> MakePart:
    def _make(**overrides: Any) -> Part:
        return Part(**{**PART_DEFAULTS, **overrides})

    return _make


@pytest.fixture
def make_part_draft() -> Callable[..., PartDraft]:
    draft_defaults = {key: value for key, value in PART_DEFAULTS.items() if key != "id"}

    def _make(**overrides: Any) -> PartDraft:
        return PartDraft(**{**draft_defaults, **overrides})

    return _make


@pytest.fixture
def make_supplier() -> MakeSupplier:
    def _make(**overrides: Any) -> Supplier:
        return Supplier(**{**SUPPLIER_DEFAULTS, **overrides})

    return _make


@pytest.fixture
def make_supplier_draft() -> Callable[..., SupplierDraft]:
    draft_defaults = {key: value for key, value in SUPPLIER_DEFAULTS.items() if key != "id"}

    def _make(**overrides: Any) -> SupplierDraft:
        return SupplierDraft(**{**draft_defaults, **overrides})

    return _make


@pytest.fixture
def make_order_draft() -> Callable[..., OrderDraft]:
    draft_defaults = {
        key: value
        for key, value in ORDER_DEFAULTS.items()
        # 固定日期的订单默认值不能带进草稿：create_time 是「现在」，写死的到货日
        # 会变成「早于下单日」，测的就不是草稿本身了。
        if key not in ("id", "status", "create_time", "expected_arrival_date")
    }

    def _make(**overrides: Any) -> OrderDraft:
        return OrderDraft(**{**draft_defaults, **overrides})

    return _make


@pytest.fixture
def make_inventory() -> MakeInventory:
    def _make(**overrides: Any) -> Inventory:
        return Inventory(**{**INVENTORY_DEFAULTS, **overrides})

    return _make


@pytest.fixture
def make_detail() -> MakeDetail:
    def _make(**overrides: Any) -> OrderDetail:
        return OrderDetail(**{**DETAIL_DEFAULTS, **overrides})

    return _make


@pytest.fixture
def make_order() -> MakeOrder:
    def _make(**overrides: Any) -> PurchaseOrder:
        return PurchaseOrder(**{**ORDER_DEFAULTS, **overrides})

    return _make
