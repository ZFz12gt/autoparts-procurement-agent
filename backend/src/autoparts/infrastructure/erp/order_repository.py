"""订单仓储：实现 ``domain.ports.OrderRepository``。

唯一带「写」的仓储。状态流转规则在领域层（``PurchaseOrder.with_status``），
这里的 ``update_status`` 只负责把目标状态发给 ERP 再回读——如果在这里再判断一次
「能不能流转」，两处规则迟早会不一致。
"""

from __future__ import annotations

from datetime import date

from ...domain.enums import OrderStatus
from ...domain.order import OrderDetail, OrderDraft, PurchaseOrder
from ...domain.views import OrderLineView, OrderStatistics
from ...shared.pagination import Page, PageQuery
from .base import get_or_none, unwrap
from .client import ErpClient
from .mappers import (
    details_to_payload,
    order_to_payload,
    to_order,
    to_order_line_view,
    to_order_statistics,
    to_page,
)

__all__ = ["ErpOrderRepository"]


class ErpOrderRepository:
    def __init__(self, client: ErpClient) -> None:
        self._client = client

    async def get(self, order_id: int) -> PurchaseOrder | None:
        data = await get_or_none(self._client, f"/api/orders/get/{order_id}")
        return to_order(data) if data else None

    async def page(self, query: PageQuery) -> Page[PurchaseOrder]:
        body = await self._client.get(
            "/api/orders/page", params={"current": query.current, "size": query.size}
        )
        return to_page(unwrap(body), to_order, query)

    async def search_lines(
        self,
        *,
        part_id: int | None = None,
        status: OrderStatus | None = None,
        start: date | None = None,
        end: date | None = None,
        query: PageQuery | None = None,
    ) -> Page[OrderLineView]:
        page_query = query or PageQuery()
        params: dict[str, object] = {"current": page_query.current, "size": page_query.size}
        if part_id is not None:
            params["partId"] = part_id
        if status is not None:
            params["status"] = int(status)
        if start is not None:
            params["start"] = start.isoformat()
        if end is not None:
            params["end"] = end.isoformat()
        body = await self._client.get("/api/orders/details", params=params)
        return to_page(unwrap(body), to_order_line_view, page_query)

    async def statistics(
        self, *, start: date | None = None, end: date | None = None
    ) -> OrderStatistics:
        params: dict[str, object] = {}
        if start is not None:
            params["start"] = start.isoformat()
        if end is not None:
            params["end"] = end.isoformat()
        body = await self._client.get("/api/orders/statistics", params=params or None)
        return to_order_statistics(unwrap(body))

    async def create(self, draft: OrderDraft) -> PurchaseOrder:
        body = await self._client.post("/api/orders/create", payload=order_to_payload(draft))
        return to_order(unwrap(body))

    async def update_details(
        self, order_id: int, details: tuple[OrderDetail, ...]
    ) -> PurchaseOrder:
        body = await self._client.put(
            f"/api/orders/update/{order_id}",
            payload={"orderDetail": details_to_payload(details)},
        )
        return to_order(unwrap(body))

    async def update_status(self, order_id: int, status: OrderStatus) -> PurchaseOrder:
        body = await self._client.put(
            f"/api/orders/status/{order_id}", payload={"status": int(status)}
        )
        return to_order(unwrap(body))
