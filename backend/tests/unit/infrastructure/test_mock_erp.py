"""假 ERP 服务测试（httpx ASGITransport，不起真实端口）。

除了接口行为，这里还有一条更重要的断言：**种子数据必须能通过领域校验**。
否则演示时会出现「ERP 有数据但 Agent 一查就报数据不合法」这种最难解释的情况。
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import date, timedelta
from typing import Any

import httpx
import pytest

from autoparts.infrastructure.erp import (
    ErpClient,
    ErpInventoryRepository,
    ErpOrderRepository,
    ErpPartRepository,
    ErpSupplierRepository,
)
from autoparts.infrastructure.erp.mappers import (
    to_inventory,
    to_order,
    to_part,
    to_supplier,
)
from autoparts.infrastructure.mock_erp import create_app
from autoparts.infrastructure.mock_erp.seed import INVENTORY, ORDERS, PARTS, SUPPLIERS
from autoparts.shared.pagination import PageQuery

BASE = "http://mock.erp"


@pytest.fixture
async def api() -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=create_app())
    async with httpx.AsyncClient(transport=transport, base_url=BASE) as client:
        yield client


async def data(response: httpx.Response) -> Any:
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["code"] == 200
    return body["data"]


# ---------------------------------------------------------------- 种子数据自洽


def test_seed_passes_domain_validation() -> None:
    """种子数据必须能被映射器+领域实体接受，否则演示从第一步就崩。"""
    parts = [to_part(row) for row in PARTS]
    suppliers = [to_supplier(row) for row in SUPPLIERS]
    inventory = [to_inventory(row) for row in INVENTORY]
    orders = [to_order(row) for row in ORDERS]

    assert len(parts) == 20
    assert len(suppliers) == 6
    assert len(inventory) == 20
    assert len(orders) == 3


def test_seed_has_the_three_demo_conditions() -> None:
    below_safe = [to_inventory(row) for row in INVENTORY if row["quantity"] < row["safeStock"]]
    high_risk = [to_supplier(row) for row in SUPPLIERS if row["creditRating"] in ("C", "D")]
    inactive = [to_supplier(row) for row in SUPPLIERS if row["status"] == 0]

    assert len(below_safe) == 3, "预警演示需要正好 3 条低库存"
    assert high_risk, "风险提示演示需要至少 1 家 C/D 级供应商"
    assert inactive, "停用供应商提示需要至少 1 家"


def test_seed_supplier_ids_all_exist() -> None:
    supplier_ids = {row["id"] for row in SUPPLIERS}
    assert all(row["supplierId"] in supplier_ids for row in PARTS)


def test_seed_inventory_part_ids_all_exist() -> None:
    part_ids = {row["id"] for row in PARTS}
    assert all(row["partId"] in part_ids for row in INVENTORY)


def test_seed_order_part_ids_all_exist() -> None:
    part_ids = {row["id"] for row in PARTS}
    for order in ORDERS:
        assert all(detail["partId"] in part_ids for detail in order["orderDetail"])


# ---------------------------------------------------------------- 接口


async def test_health(api: httpx.AsyncClient) -> None:
    assert (await api.get("/health")).json() == {"status": "ok"}


async def test_part_endpoints(api: httpx.AsyncClient) -> None:
    assert (await data(await api.get("/api/parts/get/1")))["partCode"] == "AP-1001"

    found = await data(await api.get("/api/parts/search", params={"name": "滤清"}))
    assert len(found) >= 3

    page = await data(await api.get("/api/parts/page", params={"current": 2, "size": 5}))
    assert page["total"] == 20
    assert len(page["records"]) == 5

    by_supplier = await data(await api.get("/api/parts/by-supplier/1"))
    assert all(row["supplierId"] == 1 for row in by_supplier)


async def test_part_not_found_is_404_with_erp_envelope(api: httpx.AsyncClient) -> None:
    response = await api.get("/api/parts/get/9999")
    assert response.status_code == 404
    assert "不存在" in response.json()["message"]


async def test_part_create_and_duplicate_code(api: httpx.AsyncClient) -> None:
    payload = {
        "partCode": "AP-9001",
        "oemNumber": "TEST12345",
        "name": "测试件",
        "brand": "测试品牌",
        "model": "T-1",
        "applicableModels": ["测试车型"],
        "specification": "标准",
        "unit": "个",
        "purchasePrice": "10.50",
        "suggestedRetailPrice": "20.00",
        "stockWarningValue": 5,
        "supplierId": 1,
        "category": "滤清系统",
        "warrantyPeriod": "12个月",
    }
    created = await data(await api.post("/api/parts/create", json=payload))
    assert created["purchasePrice"] == 10.5
    assert to_part(created).purchase_price is not None

    duplicate = await api.post("/api/parts/create", json=payload)
    assert duplicate.status_code == 409
    assert "已存在" in duplicate.json()["message"]


async def test_part_create_missing_field_is_400(api: httpx.AsyncClient) -> None:
    response = await api.post("/api/parts/create", json={"partCode": "AP-9002"})
    assert response.status_code == 400
    assert "oemNumber" in response.json()["message"]


async def test_supplier_endpoints(api: httpx.AsyncClient) -> None:
    assert (await data(await api.get("/api/suppliers/get/2")))["name"] == "曼牌滤清器"
    assert len(await data(await api.get("/api/suppliers/search", params={"name": "博世"}))) == 1
    page = await data(await api.get("/api/suppliers/page"))
    assert page["total"] == 6


async def test_supplier_status_update(api: httpx.AsyncClient) -> None:
    updated = await data(await api.put("/api/suppliers/status/1", json={"status": 0}))
    assert updated["status"] == 0


async def test_supplier_status_validation(api: httpx.AsyncClient) -> None:
    response = await api.put("/api/suppliers/status/1", json={"status": 7})
    assert response.status_code == 400


async def test_inventory_warning_returns_only_below_safe(api: httpx.AsyncClient) -> None:
    rows = await data(await api.get("/api/inventory/warning"))
    assert len(rows) == 3
    assert all(row["quantity"] < row["safeStock"] for row in rows)


async def test_inventory_inbound_and_outbound(api: httpx.AsyncClient) -> None:
    before = await data(await api.get("/api/inventory/get/1"))
    after_in = await data(await api.post("/api/inventory/inbound", json={"id": 1, "quantity": 5}))
    assert after_in["quantity"] == before["quantity"] + 5

    after_out = await data(await api.post("/api/inventory/outbound", json={"id": 1, "quantity": 5}))
    assert after_out["quantity"] == before["quantity"]


async def test_outbound_beyond_stock_is_rejected(api: httpx.AsyncClient) -> None:
    response = await api.post("/api/inventory/outbound", json={"id": 20, "quantity": 999})
    assert response.status_code == 400
    assert "超过当前库存" in response.json()["message"]


async def test_outbound_requires_positive_quantity(api: httpx.AsyncClient) -> None:
    response = await api.post("/api/inventory/outbound", json={"id": 1, "quantity": 0})
    assert response.status_code == 400


async def test_order_endpoints(api: httpx.AsyncClient) -> None:
    order = await data(await api.get("/api/orders/get/1"))
    assert order["orderNumber"] == "PO20260101001"

    page = await data(await api.get("/api/orders/page"))
    assert page["total"] == 3


async def test_order_details_are_flattened(api: httpx.AsyncClient) -> None:
    lines = await data(await api.get("/api/orders/details", params={"size": 50}))
    assert lines["total"] == 4  # 3 张订单共 4 行明细
    assert {line["orderId"] for line in lines["records"]} == {1, 2, 3}


async def test_order_details_filters(api: httpx.AsyncClient) -> None:
    by_part = await data(await api.get("/api/orders/details", params={"partId": 6}))
    assert by_part["total"] == 1
    assert by_part["records"][0]["partName"] == "前刹车片"

    by_status = await data(await api.get("/api/orders/details", params={"status": 3}))
    assert by_status["total"] == 2  # 订单 2 有两行明细

    in_range = await data(
        await api.get(
            "/api/orders/details",
            params={"start": "2026-01-06", "end": "2026-01-31"},
        )
    )
    assert in_range["total"] == 1  # 只剩订单 3


async def test_order_statistics_are_consistent(api: httpx.AsyncClient) -> None:
    stats = await data(await api.get("/api/orders/statistics"))
    assert stats["totalOrders"] == 3
    assert stats["totalAmount"] == "2119.00"

    from autoparts.infrastructure.erp.mappers import to_order_statistics

    domain_stats = to_order_statistics(stats)
    assert domain_stats.total_orders == 3


async def test_order_statistics_with_range(api: httpx.AsyncClient) -> None:
    stats = await data(
        await api.get("/api/orders/statistics", params={"start": "2026-01-05", "end": "2026-01-31"})
    )
    assert stats["totalOrders"] == 2


async def test_order_create(api: httpx.AsyncClient) -> None:
    created = await data(
        await api.post(
            "/api/orders/create",
            json={
                "orderNumber": "PO20260201001",
                "orderDetail": [{"partId": 1, "quantity": 2, "unitPrice": "25.50"}],
                "createBy": "张伟",
                # 用相对今天的日期：系统时间一变，写死的日期就会变成「早于下单日」
                "expectedArrivalDate": (date.today() + timedelta(days=30)).isoformat(),
            },
        )
    )
    assert created["status"] == 0
    assert created["orderDetail"][0]["unitPrice"] == 25.5
    assert to_order(created).total_amount is not None


async def test_order_create_duplicate_number_conflicts(api: httpx.AsyncClient) -> None:
    response = await api.post(
        "/api/orders/create",
        json={
            "orderNumber": "PO20260101001",
            "orderDetail": [{"partId": 1, "quantity": 1, "unitPrice": 1}],
            "createBy": "张伟",
        },
    )
    assert response.status_code == 409


async def test_order_create_requires_details(api: httpx.AsyncClient) -> None:
    response = await api.post(
        "/api/orders/create",
        json={"orderNumber": "PO20260201002", "orderDetail": [], "createBy": "张伟"},
    )
    assert response.status_code == 400


async def test_order_update_details_only_before_approval(api: httpx.AsyncClient) -> None:
    done = await data(
        await api.put(
            "/api/orders/update/3",  # 订单 3 是待审核
            json={"orderDetail": [{"partId": 11, "quantity": 25, "unitPrice": "32.00"}]},
        )
    )
    assert done["orderDetail"][0]["quantity"] == 25

    rejected = await api.put(
        "/api/orders/update/1",  # 订单 1 已审核
        json={"orderDetail": [{"partId": 1, "quantity": 1, "unitPrice": "25.50"}]},
    )
    assert rejected.status_code == 409
    assert "已审核" in rejected.json()["message"]


async def test_order_status_transition_rules(api: httpx.AsyncClient) -> None:
    shipped = await data(await api.put("/api/orders/status/1", json={"status": 2}))
    assert shipped["status"] == 2

    # 已经到已发货，再直接跳已完成为非法
    illegal = await api.put("/api/orders/status/1", json={"status": 4})
    assert illegal.status_code == 409
    assert "只能流转到 3" in illegal.json()["message"]


async def test_invalid_query_parameter_is_400(api: httpx.AsyncClient) -> None:
    response = await api.get("/api/parts/page", params={"size": 999})
    assert response.status_code == 400
    assert "参数校验失败" in response.json()["message"]


# ---------------------------------------------------------------- 真链路


@pytest.fixture
async def repositories(
    api: httpx.AsyncClient,
) -> AsyncIterator[tuple[ErpPartRepository, ErpInventoryRepository, ErpOrderRepository]]:
    """把仓储直接接到假 ERP 上：这条链路能跑通，才说明路由约定对得上。"""
    client = ErpClient(BASE, client=api)
    yield (
        ErpPartRepository(client),
        ErpInventoryRepository(client),
        ErpOrderRepository(client),
    )


async def test_repository_round_trip_against_mock_erp(repositories: Any) -> None:
    parts, inventory, orders = repositories

    part = await parts.get(1)
    assert part is not None and part.name == "机油滤清器"

    page = await parts.page(PageQuery(current=1, size=5))
    assert page.total == 20

    warnings = await inventory.list_below_safe()
    assert len(warnings) == 3
    assert all(row.is_below_safe for row in warnings)

    stats = await orders.statistics(start=date(2026, 1, 1))
    assert stats.total_orders == 3

    lines = await orders.search_lines(part_id=6)
    assert lines.items[0].part_name == "前刹车片"


async def test_supplier_repository_round_trip(api: httpx.AsyncClient) -> None:
    repository = ErpSupplierRepository(ErpClient(BASE, client=api))
    supplier = await repository.get(4)
    assert supplier is not None
    assert supplier.is_high_risk is True


async def test_supplier_create(api: httpx.AsyncClient) -> None:
    created = await data(
        await api.post(
            "/api/suppliers/create",
            json={
                "name": "新建供应商",
                "creditRating": "B",
                "contactPerson": "新联系人",
                "phone": "13800000009",
                "supplyCapacity": "月供 800 件",
                "brandLevel": "品牌件",
                "leadTimeDays": 15,
            },
        )
    )
    assert created["status"] == 1
    assert to_supplier(created).lead_time_days == 15


async def test_inventory_page_and_check(api: httpx.AsyncClient) -> None:
    page = await data(await api.get("/api/inventory/page", params={"size": 5}))
    assert page["total"] == 20
    assert len(page["records"]) == 5

    rows = await data(await api.get("/api/inventory/check"))
    assert len(rows) == 20


@pytest.mark.parametrize(
    ("method", "path", "payload"),
    [
        ("get", "/api/suppliers/get/9999", None),
        ("get", "/api/inventory/get/9999", None),
        ("get", "/api/orders/get/9999", None),
        ("put", "/api/suppliers/status/9999", {"status": 0}),
        ("put", "/api/orders/update/9999", {"orderDetail": []}),
        ("put", "/api/orders/status/9999", {"status": 1}),
    ],
)
async def test_missing_resources_are_404(
    api: httpx.AsyncClient, method: str, path: str, payload: dict[str, Any] | None
) -> None:
    response = await getattr(api, method)(path, **({"json": payload} if payload else {}))
    assert response.status_code == 404
    assert "不存在" in response.json()["message"]


async def test_inventory_move_requires_valid_id(api: httpx.AsyncClient) -> None:
    missing = await api.post("/api/inventory/inbound", json={"quantity": 1})
    assert missing.status_code == 400
    assert "id" in missing.json()["message"]

    absent = await api.post("/api/inventory/inbound", json={"id": 9999, "quantity": 1})
    assert absent.status_code == 404


async def test_order_details_single_sided_date_filters(api: httpx.AsyncClient) -> None:
    from_only = await data(await api.get("/api/orders/details", params={"start": "2026-01-08"}))
    assert from_only["total"] == 1

    until_only = await data(await api.get("/api/orders/details", params={"end": "2026-01-01"}))
    assert until_only["total"] == 1


async def test_order_statistics_single_sided_date_filters(api: httpx.AsyncClient) -> None:
    from_only = await data(await api.get("/api/orders/statistics", params={"start": "2026-01-08"}))
    assert from_only["totalOrders"] == 1

    until_only = await data(await api.get("/api/orders/statistics", params={"end": "2026-01-01"}))
    assert until_only["totalOrders"] == 1


def test_module_entrypoint_wires_arguments(monkeypatch: pytest.MonkeyPatch) -> None:
    """`python -m autoparts.infrastructure.mock_erp` 的入口参数必须真的传到 uvicorn。"""
    from autoparts.infrastructure.mock_erp import __main__ as entry

    captured: dict[str, Any] = {}
    monkeypatch.setattr(entry.uvicorn, "run", lambda app, **kwargs: captured.update(kwargs))
    monkeypatch.setattr("sys.argv", ["mock_erp", "--host", "0.0.0.0", "--port", "18081"])

    entry.main()

    assert captured["host"] == "0.0.0.0"
    assert captured["port"] == 18081
