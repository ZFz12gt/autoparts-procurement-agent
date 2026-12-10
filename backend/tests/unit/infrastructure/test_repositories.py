"""仓储实现测试（respx 模拟 ERP）。

仓储的职责很窄：拼路径、解信封、调映射器。所以这里的断言也只盯三件事：
1. 请求打到了正确的路径与参数；
2. 回包被正确转成领域对象；
3. 「查不到」的语义统一——单对象查询返回 None，列表查询不吞 404。
"""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import date
from typing import Any

import httpx
import pytest
import respx

from autoparts.domain.enums import OrderStatus, SupplierStatus
from autoparts.domain.order import OrderDetail
from autoparts.domain.ports import (
    InventoryRepository,
    OrderRepository,
    PartRepository,
    SupplierRepository,
)
from autoparts.infrastructure.erp import (
    ErpClient,
    ErpInventoryRepository,
    ErpOrderRepository,
    ErpPartRepository,
    ErpSupplierRepository,
)
from autoparts.infrastructure.erp.mappers import to_order, to_part, to_supplier
from autoparts.shared.errors import BusinessError
from autoparts.shared.pagination import PageQuery

BASE = "http://erp.test"
#: ERP 原始 dict 的工厂函数类型（由 conftest 提供）
Raw = Callable[..., dict[str, Any]]


def ok(data: object) -> httpx.Response:
    return httpx.Response(200, json={"code": 200, "message": "success", "data": data})


# ================================================================ 零部件


@respx.mock
async def test_part_get(erp_client: ErpClient, raw_part: Raw) -> None:
    respx.get(f"{BASE}/api/parts/get/1").mock(return_value=ok(raw_part()))

    part = await ErpPartRepository(erp_client).get(1)

    assert part is not None
    assert part.part_code == "AP-1001"


@respx.mock
async def test_part_get_missing_returns_none(erp_client: ErpClient) -> None:
    """ERP 对不存在的记录既可能返回空对象也可能 404，两种都算「查不到」。"""
    respx.get(f"{BASE}/api/parts/get/99").mock(return_value=ok({}))
    assert await ErpPartRepository(erp_client).get(99) is None


@respx.mock
async def test_part_get_404_returns_none(erp_client: ErpClient) -> None:
    respx.get(f"{BASE}/api/parts/get/99").mock(
        return_value=httpx.Response(404, json={"message": "零部件不存在"})
    )
    assert await ErpPartRepository(erp_client).get(99) is None


@respx.mock
async def test_part_search_passes_name(erp_client: ErpClient, raw_part: Raw) -> None:
    route = respx.get(f"{BASE}/api/parts/search").mock(return_value=ok([raw_part()]))

    parts = await ErpPartRepository(erp_client).search_by_name("机油")

    assert [part.name for part in parts] == ["机油滤清器"]
    assert route.calls[0].request.url.params["name"] == "机油"


@respx.mock
async def test_part_page_keeps_total(erp_client: ErpClient, raw_part: Raw) -> None:
    route = respx.get(f"{BASE}/api/parts/page").mock(
        return_value=ok({"records": [raw_part()], "total": 42, "current": 2, "size": 1})
    )

    page = await ErpPartRepository(erp_client).page(PageQuery(current=2, size=1))

    assert page.total == 42
    assert page.has_next is True
    params = route.calls[0].request.url.params
    assert (params["current"], params["size"]) == ("2", "1")


@respx.mock
async def test_part_list_by_supplier(erp_client: ErpClient, raw_part: Raw) -> None:
    respx.get(f"{BASE}/api/parts/by-supplier/3").mock(return_value=ok([raw_part()]))
    assert len(await ErpPartRepository(erp_client).list_by_supplier(3)) == 1


@respx.mock
async def test_part_create_sends_erp_payload(erp_client: ErpClient, raw_part: Raw) -> None:
    route = respx.post(f"{BASE}/api/parts/create").mock(return_value=ok(raw_part()))
    repository = ErpPartRepository(erp_client)

    created = await repository.create(to_part(raw_part()))

    payload = json.loads(route.calls[0].request.content)
    assert payload["partCode"] == "AP-1001"
    assert payload["purchasePrice"] == "25.50"  # 精确小数，不是 25.5
    assert created.id == 1


# ================================================================ 供应商


@respx.mock
async def test_supplier_get(erp_client: ErpClient, raw_supplier: Raw) -> None:
    respx.get(f"{BASE}/api/suppliers/get/1").mock(return_value=ok(raw_supplier()))
    supplier = await ErpSupplierRepository(erp_client).get(1)
    assert supplier is not None
    assert supplier.is_active is True


@respx.mock
async def test_supplier_search(erp_client: ErpClient, raw_supplier: Raw) -> None:
    route = respx.get(f"{BASE}/api/suppliers/search").mock(return_value=ok([raw_supplier()]))
    suppliers = await ErpSupplierRepository(erp_client).search_by_name("博世")
    assert route.calls[0].request.url.params["name"] == "博世"
    assert suppliers[0].name == "博世汽车部件"


@respx.mock
async def test_supplier_page(erp_client: ErpClient, raw_supplier: Raw) -> None:
    respx.get(f"{BASE}/api/suppliers/page").mock(
        return_value=ok({"records": [raw_supplier()], "total": 1})
    )
    page = await ErpSupplierRepository(erp_client).page(PageQuery())
    assert page.total == 1


@respx.mock
async def test_supplier_create(erp_client: ErpClient, raw_supplier: Raw) -> None:
    route = respx.post(f"{BASE}/api/suppliers/create").mock(return_value=ok(raw_supplier()))

    await ErpSupplierRepository(erp_client).create(to_supplier(raw_supplier()))

    payload = json.loads(route.calls[0].request.content)
    assert payload["status"] == 1
    assert payload["brandLevel"] == "原厂件"


@respx.mock
async def test_supplier_update_status_sends_int(
    erp_client: ErpClient, raw_supplier: Raw
) -> None:
    route = respx.put(f"{BASE}/api/suppliers/status/1").mock(
        return_value=ok(raw_supplier(status=0))
    )

    supplier = await ErpSupplierRepository(erp_client).update_status(
        1, SupplierStatus.INACTIVE
    )

    assert json.loads(route.calls[0].request.content) == {"status": 0}
    assert supplier.status is SupplierStatus.INACTIVE


# ================================================================ 库存


@respx.mock
async def test_inventory_get(erp_client: ErpClient, raw_inventory: Raw) -> None:
    respx.get(f"{BASE}/api/inventory/get/1").mock(return_value=ok(raw_inventory()))
    inventory = await ErpInventoryRepository(erp_client).get(1)
    assert inventory is not None
    assert inventory.is_below_safe is True


@respx.mock
async def test_inventory_page(erp_client: ErpClient, raw_inventory: Raw) -> None:
    respx.get(f"{BASE}/api/inventory/page").mock(
        return_value=ok({"records": [raw_inventory()], "total": 1})
    )
    assert await ErpInventoryRepository(erp_client).page(PageQuery()) is not None


@respx.mock
async def test_inventory_list_all(erp_client: ErpClient, raw_inventory: Raw) -> None:
    respx.get(f"{BASE}/api/inventory/check").mock(return_value=ok([raw_inventory()]))
    assert len(await ErpInventoryRepository(erp_client).list_all()) == 1


@respx.mock
async def test_inventory_warning_list(erp_client: ErpClient, raw_inventory: Raw) -> None:
    respx.get(f"{BASE}/api/inventory/warning").mock(return_value=ok([raw_inventory()]))
    rows = await ErpInventoryRepository(erp_client).list_below_safe()
    assert rows[0].shortage == 15


@respx.mock
async def test_inventory_inbound_and_outbound(
    erp_client: ErpClient, raw_inventory: Raw
) -> None:
    inbound = respx.post(f"{BASE}/api/inventory/inbound").mock(
        return_value=ok(raw_inventory(quantity=40))
    )
    outbound = respx.post(f"{BASE}/api/inventory/outbound").mock(
        return_value=ok(raw_inventory(quantity=30))
    )
    repository = ErpInventoryRepository(erp_client)

    assert (await repository.inbound(1, 5)).quantity == 40
    assert (await repository.outbound(1, 5)).quantity == 30
    assert json.loads(inbound.calls[0].request.content) == {"id": 1, "quantity": 5}
    assert json.loads(outbound.calls[0].request.content) == {"id": 1, "quantity": 5}


# ================================================================ 订单


@respx.mock
async def test_order_get(erp_client: ErpClient, raw_order: Raw) -> None:
    respx.get(f"{BASE}/api/orders/get/1").mock(return_value=ok(raw_order()))
    order = await ErpOrderRepository(erp_client).get(1)
    assert order is not None
    assert order.status is OrderStatus.APPROVED


@respx.mock
async def test_order_page(erp_client: ErpClient, raw_order: Raw) -> None:
    respx.get(f"{BASE}/api/orders/page").mock(
        return_value=ok({"records": [raw_order()], "total": 1})
    )
    page = await ErpOrderRepository(erp_client).page(PageQuery())
    assert page.items[0].order_number == "PO20260101001"


@respx.mock
async def test_order_search_lines_with_all_filters(
    erp_client: ErpClient, raw_order_line: Raw
) -> None:
    route = respx.get(f"{BASE}/api/orders/details").mock(
        return_value=ok({"records": [raw_order_line()], "total": 1})
    )

    page = await ErpOrderRepository(erp_client).search_lines(
        part_id=7,
        status=OrderStatus.RECEIVED,
        start=date(2026, 1, 1),
        end=date(2026, 1, 31),
        query=PageQuery(current=1, size=20),
    )

    params = route.calls[0].request.url.params
    assert params["partId"] == "7"
    assert params["status"] == "3"
    assert params["start"] == "2026-01-01"
    assert params["end"] == "2026-01-31"
    assert params["size"] == "20"
    assert page.items[0].amount is not None


@respx.mock
async def test_order_search_lines_without_filters_uses_default_page(
    erp_client: ErpClient,
) -> None:
    route = respx.get(f"{BASE}/api/orders/details").mock(
        return_value=ok({"records": [], "total": 0})
    )

    page = await ErpOrderRepository(erp_client).search_lines()

    params = route.calls[0].request.url.params
    assert params["current"] == "1"
    assert params["size"] == "10"
    assert "partId" not in params
    assert page.is_empty is True


@respx.mock
async def test_order_statistics(erp_client: ErpClient, raw_statistics: Raw) -> None:
    route = respx.get(f"{BASE}/api/orders/statistics").mock(return_value=ok(raw_statistics()))

    stats = await ErpOrderRepository(erp_client).statistics(
        start=date(2026, 1, 1), end=date(2026, 1, 31)
    )

    assert stats.total_orders == 10
    assert stats.count_of(OrderStatus.COMPLETED) == 7
    assert route.calls[0].request.url.params["start"] == "2026-01-01"


@respx.mock
async def test_order_statistics_without_range_sends_no_params(
    erp_client: ErpClient, raw_statistics: Raw
) -> None:
    route = respx.get(f"{BASE}/api/orders/statistics").mock(return_value=ok(raw_statistics()))
    await ErpOrderRepository(erp_client).statistics()
    assert not route.calls[0].request.url.params


@respx.mock
async def test_order_create_sends_details_as_decimal_strings(
    erp_client: ErpClient, raw_order: Raw
) -> None:
    route = respx.post(f"{BASE}/api/orders/create").mock(return_value=ok(raw_order()))

    await ErpOrderRepository(erp_client).create(to_order(raw_order()))

    payload = json.loads(route.calls[0].request.content)
    assert payload["orderDetail"] == [{"partId": 1, "quantity": 10, "unitPrice": "25.50"}]


@respx.mock
async def test_order_update_details(erp_client: ErpClient, raw_order: Raw) -> None:
    route = respx.put(f"{BASE}/api/orders/update/1").mock(return_value=ok(raw_order()))

    await ErpOrderRepository(erp_client).update_details(
        1, (OrderDetail(part_id=2, quantity=3, unit_price="10.00"),)
    )

    payload = json.loads(route.calls[0].request.content)
    assert payload == {"orderDetail": [{"partId": 2, "quantity": 3, "unitPrice": "10.00"}]}


@respx.mock
async def test_order_update_status(erp_client: ErpClient, raw_order: Raw) -> None:
    route = respx.put(f"{BASE}/api/orders/status/1").mock(
        return_value=ok(raw_order(status=2))
    )

    order = await ErpOrderRepository(erp_client).update_status(1, OrderStatus.SHIPPED)

    assert json.loads(route.calls[0].request.content) == {"status": 2}
    assert order.status is OrderStatus.SHIPPED


# ================================================================ 契约


def test_repositories_satisfy_their_ports() -> None:
    """C08 定义的 Protocol 与 C11 的实现必须对得上，漏一个方法这里就红。"""
    client = ErpClient(BASE)
    assert isinstance(ErpPartRepository(client), PartRepository)
    assert isinstance(ErpSupplierRepository(client), SupplierRepository)
    assert isinstance(ErpInventoryRepository(client), InventoryRepository)
    assert isinstance(ErpOrderRepository(client), OrderRepository)


@respx.mock
async def test_list_query_does_not_swallow_404(erp_client: ErpClient) -> None:
    """列表查询遇到 404 是路径配错了，不能悄悄变成「没有数据」。"""
    respx.get(f"{BASE}/api/parts/search").mock(return_value=httpx.Response(404))

    with pytest.raises(BusinessError):
        await ErpPartRepository(erp_client).search_by_name("机油")


@respx.mock
async def test_single_get_propagates_non_404_errors(erp_client: ErpClient) -> None:
    """只有 404 翻译成 None；409 这类冲突必须让调用方看见。"""
    respx.get(f"{BASE}/api/parts/get/1").mock(
        return_value=httpx.Response(409, json={"message": "记录被占用"})
    )
    with pytest.raises(BusinessError, match="记录被占用"):
        await ErpPartRepository(erp_client).get(1)
