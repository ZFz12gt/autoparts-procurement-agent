"""零部件仓储：实现 ``domain.ports.PartRepository``。

这一层只做「拼路径 + 解信封 + 调映射器」，不写业务分支。
一旦出现 ``if part.purchase_price > x`` 这样的判断，说明它该回到领域层去。
"""

from __future__ import annotations

from ...domain.part import Part, PartDraft
from ...shared.pagination import Page, PageQuery
from .base import get_or_none, unwrap
from .client import ErpClient
from .mappers import part_to_payload, to_page, to_part

__all__ = ["ErpPartRepository"]


class ErpPartRepository:
    def __init__(self, client: ErpClient) -> None:
        self._client = client

    async def get(self, part_id: int) -> Part | None:
        data = await get_or_none(self._client, f"/api/parts/get/{part_id}")
        return to_part(data) if data else None

    async def search_by_name(self, name: str) -> tuple[Part, ...]:
        body = await self._client.get("/api/parts/search", params={"name": name})
        rows = unwrap(body) or ()
        return tuple(to_part(row) for row in rows)

    async def page(self, query: PageQuery) -> Page[Part]:
        body = await self._client.get(
            "/api/parts/page", params={"current": query.current, "size": query.size}
        )
        return to_page(unwrap(body), to_part, query)

    async def list_by_supplier(self, supplier_id: int) -> tuple[Part, ...]:
        body = await self._client.get(f"/api/parts/by-supplier/{supplier_id}")
        rows = unwrap(body) or ()
        return tuple(to_part(row) for row in rows)

    async def create(self, draft: PartDraft) -> Part:
        body = await self._client.post("/api/parts/create", payload=part_to_payload(draft))
        return to_part(unwrap(body))
