"""仓储端口：领域「需要什么能力」，不关心能力从哪来。

为什么用 Protocol 而不是抽象基类：适配器不需要继承任何东西，测试里的内存假实现
也不需要。领域只声明签名，infrastructure 负责满足它——依赖方向因此永远指向领域。

约定：
- 所有方法都是 async。ERP 是网络调用，同步签名会诱使上层在事件循环里阻塞。
- 查询类方法找不到时返回 None，不抛异常：``None`` 是正常业务结果，
  「记录不存在」的语义由工具层翻译成 hint 交给模型。
- 分页统一返回 ``Page``，不要返回裸 list——那会丢掉「还有多少条」这个信息，
  模型就无法判断要不要翻页。
"""

from __future__ import annotations

from datetime import date
from typing import Protocol, runtime_checkable

from ..shared.pagination import Page, PageQuery
from .enums import OrderStatus, SupplierStatus
from .inventory import Inventory, StockOverview
from .order import OrderDetail, OrderDraft, PurchaseOrder
from .part import Part, PartDraft
from .supplier import Supplier, SupplierDraft
from .views import OrderLineView, OrderStatistics

__all__ = [
    "InventoryRepository",
    "OrderRepository",
    "PartRepository",
    "SupplierRepository",
]


@runtime_checkable
class PartRepository(Protocol):
    """零部件读取与创建。

    ``runtime_checkable`` 只做方法名存在性检查，用于测试里断言假实现没漏方法；
    真正的类型校验交给 mypy。
    """

    async def get(self, part_id: int) -> Part | None: ...

    async def search_by_name(self, name: str) -> tuple[Part, ...]: ...

    async def page(self, query: PageQuery) -> Page[Part]: ...

    async def list_by_supplier(self, supplier_id: int) -> tuple[Part, ...]: ...

    async def create(self, draft: PartDraft) -> Part: ...


@runtime_checkable
class SupplierRepository(Protocol):
    async def get(self, supplier_id: int) -> Supplier | None: ...

    async def search_by_name(self, name: str) -> tuple[Supplier, ...]: ...

    async def page(self, query: PageQuery) -> Page[Supplier]: ...

    async def create(self, draft: SupplierDraft) -> Supplier: ...

    async def update_status(self, supplier_id: int, status: SupplierStatus) -> Supplier: ...


@runtime_checkable
class InventoryRepository(Protocol):
    async def get(self, inventory_id: int) -> Inventory | None: ...

    async def page(self, query: PageQuery) -> Page[Inventory]: ...

    async def list_all(self) -> tuple[Inventory, ...]: ...

    async def overview(self) -> StockOverview: ...

    async def list_below_safe(self) -> tuple[Inventory, ...]: ...

    async def inbound(self, inventory_id: int, quantity: int) -> Inventory: ...

    async def outbound(self, inventory_id: int, quantity: int) -> Inventory: ...


@runtime_checkable
class OrderRepository(Protocol):
    async def get(self, order_id: int) -> PurchaseOrder | None: ...

    async def page(self, query: PageQuery) -> Page[PurchaseOrder]: ...

    async def search_lines(
        self,
        *,
        part_id: int | None = None,
        status: OrderStatus | None = None,
        start: date | None = None,
        end: date | None = None,
        query: PageQuery | None = None,
    ) -> Page[OrderLineView]: ...

    async def statistics(
        self, *, start: date | None = None, end: date | None = None
    ) -> OrderStatistics: ...

    async def create(self, draft: OrderDraft) -> PurchaseOrder: ...

    async def update_details(
        self, order_id: int, details: tuple[OrderDetail, ...]
    ) -> PurchaseOrder: ...

    async def update_status(self, order_id: int, status: OrderStatus) -> PurchaseOrder: ...
