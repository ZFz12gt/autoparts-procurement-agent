"""基础设施层测试夹具：一份「像真 ERP 返回的」原始数据。

刻意保持 camelCase + float 金额 + 字符串日期——这正是映射器要处理的东西，
用领域对象当夹具就测不到映射了。
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest

from autoparts.infrastructure.erp.client import ErpClient

BASE = "http://erp.test"

RAW_PART: dict[str, Any] = {
    "id": 1,
    "partCode": "AP-1001",
    "oemNumber": "06L115562B",
    "name": "机油滤清器",
    "brand": "曼牌",
    "model": "W712/95",
    "applicableModels": ["大众速腾 1.4T 2018-2022"],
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
    "orderDetail": [{"partId": 1, "quantity": 10, "unitPrice": 25.5}],
    "status": 1,
    "createBy": "张伟",
    "createTime": "2026-01-01 09:00:00",
    "expectedArrivalDate": "2026-01-10",
}

RAW_ORDER_LINE: dict[str, Any] = {
    "orderId": 1,
    "orderNumber": "PO20260101001",
    "partId": 7,
    "partName": "机油滤清器",
    "quantity": 10,
    "unitPrice": 25.5,
    "status": 3,
    "createTime": "2026-01-01 09:00:00",
}

RAW_STATISTICS: dict[str, Any] = {
    "totalOrders": 10,
    "totalAmount": "1200.50",
    "byStatus": [{"status": 0, "count": 3}, {"status": 4, "count": 7}],
}

Raw = Callable[..., dict[str, Any]]


def _factory(defaults: dict[str, Any]) -> Raw:
    def _make(**overrides: Any) -> dict[str, Any]:
        return {**defaults, **overrides}

    return _make


@pytest.fixture
def raw_part() -> Raw:
    return _factory(RAW_PART)


@pytest.fixture
def raw_supplier() -> Raw:
    return _factory(RAW_SUPPLIER)


@pytest.fixture
def raw_inventory() -> Raw:
    return _factory(RAW_INVENTORY)


@pytest.fixture
def raw_order() -> Raw:
    return _factory(RAW_ORDER)


@pytest.fixture
def raw_order_line() -> Raw:
    return _factory(RAW_ORDER_LINE)


@pytest.fixture
def raw_statistics() -> Raw:
    return _factory(RAW_STATISTICS)


@pytest.fixture
async def erp_client() -> ErpClient:
    client = ErpClient(BASE, timeout=1.0, max_retries=0, backoff=0)
    try:
        yield client
    finally:
        await client.aclose()
