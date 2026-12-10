"""仓储端口测试。

Protocol 的价值在编译期，但有两个运行时特性值得钉住：
1. ``runtime_checkable`` 能发现假实现漏方法（测试替身最容易漏的就是「没被调用的那个」）；
2. 所有方法必须是 async——同步签名会诱使上层在事件循环里阻塞。
"""

from __future__ import annotations

import inspect
from datetime import date

from autoparts.domain.enums import OrderStatus, SupplierStatus
from autoparts.domain.inventory import Inventory
from autoparts.domain.order import OrderDetail, PurchaseOrder
from autoparts.domain.part import Part
from autoparts.domain.ports import (
    InventoryRepository,
    OrderRepository,
    PartRepository,
    SupplierRepository,
)
from autoparts.domain.supplier import Supplier
from autoparts.domain.views import OrderLineView, OrderStatistics
from autoparts.shared.pagination import Page, PageQuery


class FakePartRepository:
    async def get(self, part_id: int) -> Part | None:
        return None

    async def search_by_name(self, name: str) -> tuple[Part, ...]:
        return ()

    async def page(self, query: PageQuery) -> Page[Part]:
        return Page(items=(), total=0, current=query.current, size=query.size)

    async def list_by_supplier(self, supplier_id: int) -> tuple[Part, ...]:
        return ()

    async def create(self, part: Part) -> Part:
        return part


class IncompletePartRepository:
    """少一个 create：真实项目里最常漏的就是写方法。"""

    async def get(self, part_id: int) -> Part | None:
        return None

    async def search_by_name(self, name: str) -> tuple[Part, ...]:
        return ()

    async def page(self, query: PageQuery) -> Page[Part]:
        return Page(items=(), total=0, current=query.current, size=query.size)

    async def list_by_supplier(self, supplier_id: int) -> tuple[Part, ...]:
        return ()


class FakeSupplierRepository:
    async def get(self, supplier_id: int) -> Supplier | None:
        return None

    async def search_by_name(self, name: str) -> tuple[Supplier, ...]:
        return ()

    async def page(self, query: PageQuery) -> Page[Supplier]:
        return Page(items=(), total=0, current=query.current, size=query.size)

    async def create(self, supplier: Supplier) -> Supplier:
        return supplier

    async def update_status(self, supplier_id: int, status: SupplierStatus) -> Supplier:
        raise NotImplementedError


class FakeInventoryRepository:
    async def get(self, inventory_id: int) -> Inventory | None:
        return None

    async def page(self, query: PageQuery) -> Page[Inventory]:
        return Page(items=(), total=0, current=query.current, size=query.size)

    async def list_all(self) -> tuple[Inventory, ...]:
        return ()

    async def list_below_safe(self) -> tuple[Inventory, ...]:
        return ()

    async def inbound(self, inventory_id: int, quantity: int) -> Inventory:
        raise NotImplementedError

    async def outbound(self, inventory_id: int, quantity: int) -> Inventory:
        raise NotImplementedError


class FakeOrderRepository:
    async def get(self, order_id: int) -> PurchaseOrder | None:
        return None

    async def page(self, query: PageQuery) -> Page[PurchaseOrder]:
        return Page(items=(), total=0, current=query.current, size=query.size)

    async def search_lines(
        self,
        *,
        part_id: int | None = None,
        status: OrderStatus | None = None,
        start: date | None = None,
        end: date | None = None,
        query: PageQuery | None = None,
    ) -> Page[OrderLineView]:
        return Page(items=(), total=0, current=1, size=10)

    async def statistics(
        self, *, start: date | None = None, end: date | None = None
    ) -> OrderStatistics:
        return OrderStatistics(total_orders=0, total_amount=0)

    async def create(self, order: PurchaseOrder) -> PurchaseOrder:
        return order

    async def update_details(
        self, order_id: int, details: tuple[OrderDetail, ...]
    ) -> PurchaseOrder:
        raise NotImplementedError

    async def update_status(self, order_id: int, status: OrderStatus) -> PurchaseOrder:
        raise NotImplementedError


PROTOCOLS = [
    (PartRepository, FakePartRepository),
    (SupplierRepository, FakeSupplierRepository),
    (InventoryRepository, FakeInventoryRepository),
    (OrderRepository, FakeOrderRepository),
]


def test_fakes_satisfy_protocols() -> None:
    for protocol, fake_class in PROTOCOLS:
        assert isinstance(fake_class(), protocol), protocol.__name__


def test_incomplete_fake_is_detected() -> None:
    assert not isinstance(IncompletePartRepository(), PartRepository)


def test_protocol_methods_are_all_async() -> None:
    """同步方法会让调用方在事件循环里阻塞，这类改动在 review 里最难看出来。"""
    for protocol, _ in PROTOCOLS:
        for name, member in inspect.getmembers(protocol):
            if name.startswith("_") or not callable(member):
                continue
            assert inspect.iscoroutinefunction(member), f"{protocol.__name__}.{name} 必须是 async"


def test_ports_do_not_expose_http_concepts() -> None:
    """端口是领域语言：签名里出现 url/status_code/headers 就是把传输细节漏进来了。"""
    forbidden = {"url", "status_code", "headers", "response", "payload"}
    for protocol, _ in PROTOCOLS:
        for name, member in inspect.getmembers(protocol):
            if name.startswith("_") or not callable(member):
                continue
            parameters = set(inspect.signature(member).parameters)
            assert not parameters & forbidden, f"{protocol.__name__}.{name} 泄漏了传输细节"
