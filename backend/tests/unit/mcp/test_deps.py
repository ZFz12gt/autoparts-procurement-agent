"""依赖装配测试：装配错的表现是「工具能列出来但一调就 500」，所以要钉住几件事。"""

from __future__ import annotations

import httpx
import pytest

from autoparts.domain.ports import (
    InventoryRepository,
    OrderRepository,
    PartRepository,
    SupplierRepository,
)
from autoparts.infrastructure.erp import ErpClient
from autoparts.mcp.deps import (
    Dependencies,
    build_dependencies,
    get_dependencies,
    reset_dependencies,
)
from autoparts.settings import get_settings


@pytest.fixture(autouse=True)
def _clear_cache() -> None:
    reset_dependencies()
    yield
    reset_dependencies()


def test_repositories_satisfy_ports() -> None:
    deps = build_dependencies()

    assert isinstance(deps.parts, PartRepository)
    assert isinstance(deps.suppliers, SupplierRepository)
    assert isinstance(deps.inventory, InventoryRepository)
    assert isinstance(deps.orders, OrderRepository)


def test_client_is_built_from_settings() -> None:
    settings = get_settings()
    deps = build_dependencies()

    assert deps.client.base_url == settings.erp_base_url
    assert deps.client.max_retries == settings.erp_max_retries


def test_injected_client_is_used_and_shared() -> None:
    """四个仓储必须共用同一个客户端，否则每次调用都要重新建连接池。"""
    external = httpx.AsyncClient(base_url="http://injected.erp")
    deps = build_dependencies(ErpClient("http://injected.erp", client=external))

    assert deps.client.base_url == "http://injected.erp"
    assert deps.parts._client is deps.client


def test_get_dependencies_is_cached() -> None:
    assert get_dependencies() is get_dependencies()


def test_reset_dependencies_rebuilds() -> None:
    first = get_dependencies()
    reset_dependencies()
    assert get_dependencies() is not first


def test_dependencies_is_immutable() -> None:
    from dataclasses import FrozenInstanceError

    deps = build_dependencies()
    with pytest.raises(FrozenInstanceError):
        deps.parts = deps.orders  # type: ignore[misc]


def test_dependencies_holds_no_mutable_global_state() -> None:
    """数据契约只有五个字段；多一个就说明有人把业务状态塞进依赖容器了。"""
    assert [field for field in Dependencies.__dataclass_fields__] == [
        "client",
        "parts",
        "suppliers",
        "inventory",
        "orders",
    ]
