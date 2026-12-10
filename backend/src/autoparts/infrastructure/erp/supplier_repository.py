"""供应商仓储：实现 ``domain.ports.SupplierRepository``。"""

from __future__ import annotations

from ...domain.enums import SupplierStatus
from ...domain.supplier import Supplier, SupplierDraft
from ...shared.pagination import Page, PageQuery
from .base import get_or_none, unwrap
from .client import ErpClient
from .mappers import supplier_to_payload, to_page, to_supplier

__all__ = ["ErpSupplierRepository"]


class ErpSupplierRepository:
    def __init__(self, client: ErpClient) -> None:
        self._client = client

    async def get(self, supplier_id: int) -> Supplier | None:
        data = await get_or_none(self._client, f"/api/suppliers/get/{supplier_id}")
        return to_supplier(data) if data else None

    async def search_by_name(self, name: str) -> tuple[Supplier, ...]:
        body = await self._client.get("/api/suppliers/search", params={"name": name})
        rows = unwrap(body) or ()
        return tuple(to_supplier(row) for row in rows)

    async def page(self, query: PageQuery) -> Page[Supplier]:
        body = await self._client.get(
            "/api/suppliers/page", params={"current": query.current, "size": query.size}
        )
        return to_page(unwrap(body), to_supplier, query)

    async def create(self, draft: SupplierDraft) -> Supplier:
        body = await self._client.post(
            "/api/suppliers/create", payload=supplier_to_payload(draft)
        )
        return to_supplier(unwrap(body))

    async def update_status(self, supplier_id: int, status: SupplierStatus) -> Supplier:
        body = await self._client.put(
            f"/api/suppliers/status/{supplier_id}", payload={"status": int(status)}
        )
        return to_supplier(unwrap(body))
