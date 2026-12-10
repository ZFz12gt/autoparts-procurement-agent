"""领域实体测试夹具。

``make_part()`` / ``make_supplier()`` 的默认参数就是一份「合法数据」：
测哪个字段就只覆盖哪个字段，其他字段永远合法，报错就一定能定位到被测字段。
"""

from __future__ import annotations

from collections.abc import Callable
from decimal import Decimal
from typing import Any

import pytest

from autoparts.domain.enums import BrandLevel, CreditRating, PartCategory, SupplierStatus
from autoparts.domain.part import Part
from autoparts.domain.supplier import Supplier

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

MakePart = Callable[..., Part]
MakeSupplier = Callable[..., Supplier]


@pytest.fixture
def make_part() -> MakePart:
    def _make(**overrides: Any) -> Part:
        return Part(**{**PART_DEFAULTS, **overrides})

    return _make


@pytest.fixture
def make_supplier() -> MakeSupplier:
    def _make(**overrides: Any) -> Supplier:
        return Supplier(**{**SUPPLIER_DEFAULTS, **overrides})

    return _make
