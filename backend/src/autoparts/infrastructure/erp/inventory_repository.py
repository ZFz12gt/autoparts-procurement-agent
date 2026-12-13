"""库存仓储：实现 ``domain.ports.InventoryRepository``。

出入库是写操作，但数量校验发生在领域层（``with_inbound`` / ``with_outbound``），
这里只把结果回读并转成实体——否则「负库存」这类规则会在两个地方各写一遍。
"""

from __future__ import annotations

from ...domain.inventory import Inventory, StockOverview
from ...shared.pagination import Page, PageQuery
from .base import get_or_none, unwrap
from .client import ErpClient
from .mappers import to_inventory, to_overview, to_page

__all__ = ["ErpInventoryRepository"]


class ErpInventoryRepository:
    def __init__(self, client: ErpClient) -> None:
        self._client = client

    async def get(self, inventory_id: int) -> Inventory | None:
        data = await get_or_none(self._client, f"/api/inventory/get/{inventory_id}")
        return to_inventory(data) if data else None

    async def page(self, query: PageQuery) -> Page[Inventory]:
        body = await self._client.get("/api/inventory/page", params=query.params())
        return to_page(unwrap(body), to_inventory, query)

    async def list_all(self) -> tuple[Inventory, ...]:
        body = await self._client.get("/api/inventory/check")
        rows = unwrap(body) or ()
        return tuple(to_inventory(row) for row in rows)

    async def overview(self) -> StockOverview:
        """全库总览。走 ERP 的汇总接口，不把逐行数据拉回来自己加。"""
        body = await self._client.get("/api/inventory/overview")
        return to_overview(unwrap(body))

    async def list_below_safe(self) -> tuple[Inventory, ...]:
        body = await self._client.get("/api/inventory/warning")
        rows = unwrap(body) or ()
        return tuple(to_inventory(row) for row in rows)

    async def inbound(self, inventory_id: int, quantity: int) -> Inventory:
        body = await self._client.post(
            "/api/inventory/inbound", payload={"id": inventory_id, "quantity": quantity}
        )
        return to_inventory(unwrap(body))

    async def outbound(self, inventory_id: int, quantity: int) -> Inventory:
        body = await self._client.post(
            "/api/inventory/outbound", payload={"id": inventory_id, "quantity": quantity}
        )
        return to_inventory(unwrap(body))
