"""MCP Server 的依赖装配。

只在这里把「配置 → 客户端 → 仓储」串起来。工具函数拿到的是 ``Dependencies``，
不自己去 new 客户端，也不自己去读环境变量——否则测试里就没法把 ERP 换掉。

不用全局单例散落各处：一个 ``get_dependencies()`` 带缓存的工厂，加一个
``reset_dependencies()`` 给测试用，就够清楚了。
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache

from ..domain.ports import (
    InventoryRepository,
    OrderRepository,
    PartRepository,
    SupplierRepository,
)
from ..infrastructure.erp import (
    ErpClient,
    ErpInventoryRepository,
    ErpOrderRepository,
    ErpPartRepository,
    ErpSupplierRepository,
)
from ..settings import get_settings

__all__ = ["Dependencies", "build_dependencies", "get_dependencies", "reset_dependencies"]


@dataclass(frozen=True, slots=True)
class Dependencies:
    """工具层需要的全部能力。类型是 Protocol，所以测试可以塞内存实现。"""

    client: ErpClient
    parts: PartRepository
    suppliers: SupplierRepository
    inventory: InventoryRepository
    orders: OrderRepository


def build_dependencies(client: ErpClient | None = None) -> Dependencies:
    """按当前配置装配一套依赖。传 client 可以接管连接（测试、多租户）。"""
    settings = get_settings()
    erp = client or ErpClient(
        settings.erp_base_url,
        timeout=settings.erp_timeout_seconds,
        max_retries=settings.erp_max_retries,
    )
    return Dependencies(
        client=erp,
        parts=ErpPartRepository(erp),
        suppliers=ErpSupplierRepository(erp),
        inventory=ErpInventoryRepository(erp),
        orders=ErpOrderRepository(erp),
    )


@lru_cache(maxsize=1)
def get_dependencies() -> Dependencies:
    return build_dependencies()


def reset_dependencies() -> None:
    """仅供测试：清缓存后重新装配。"""
    get_dependencies.cache_clear()
