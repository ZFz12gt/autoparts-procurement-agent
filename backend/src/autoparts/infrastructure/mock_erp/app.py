"""演示用假 ERP 服务（FastAPI）。

存在的意义：没有真实 ERP 也能把「查询 → 分析 → 审批 → 下单」整条链路跑通。
它不是 ERP 的行为契约，契约在 ``infrastructure/erp`` 的仓储与映射器里——
本服务只是恰好满足那些调用。

启动：
    python -m autoparts.infrastructure.mock_erp      # 默认 127.0.0.1:8081
"""

from __future__ import annotations

from datetime import date
from typing import Any

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from ...settings import get_settings
from .store import MockErpStore

__all__ = ["create_app"]


def ok(data: Any) -> dict[str, Any]:
    return {"code": 200, "message": "success", "data": data}


def create_app(store: MockErpStore | None = None) -> FastAPI:
    """应用工厂：测试里传自己的 store，避免用例之间互相污染。"""
    state = store or MockErpStore()
    # 单页上限与 MCP 工具层共用一个部署参数，否则工具放行 size=100、这里 422
    max_page_size = get_settings().mcp_max_page_size
    app = FastAPI(title="Mock ERP（演示用）", version="0.1.0")

    @app.exception_handler(HTTPException)
    async def http_error_handler(_: Request, exc: HTTPException) -> JSONResponse:
        """把失败也套进 ERP 信封，客户端才能统一从 message 里取原因。"""
        return JSONResponse(
            status_code=exc.status_code,
            content={"code": exc.status_code, "message": str(exc.detail), "data": None},
        )

    @app.exception_handler(RequestValidationError)
    async def validation_error_handler(_: Request, exc: RequestValidationError) -> JSONResponse:
        first = exc.errors()[0] if exc.errors() else {}
        field = ".".join(str(part) for part in first.get("loc", ()))
        return JSONResponse(
            status_code=400,
            content={"code": 400, "message": f"参数校验失败：{field} {first.get('msg', '')}"},
        )

    @app.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    # ------------------------------------------------------------ 零部件
    @app.get("/api/parts/get/{part_id}")
    async def part_get(part_id: int) -> dict[str, Any]:
        return ok(state.part_get(part_id))

    @app.get("/api/parts/search")
    async def part_search(name: str = "") -> dict[str, Any]:
        return ok(state.part_search(name))

    @app.get("/api/parts/page")
    async def part_page(
        current: int = Query(1, ge=1),
        size: int = Query(10, ge=1, le=max_page_size),
        name: str = "",
        category: str = "",
        supplier_id: int | None = Query(None),
    ) -> dict[str, Any]:
        return ok(
            state.part_page(current, size, name=name, category=category, supplier_id=supplier_id)
        )

    @app.get("/api/parts/by-supplier/{supplier_id}")
    async def part_by_supplier(supplier_id: int) -> dict[str, Any]:
        return ok(state.part_by_supplier(supplier_id))

    @app.post("/api/parts/create")
    async def part_create(payload: dict[str, Any]) -> dict[str, Any]:
        return ok(state.part_create(payload))

    # ------------------------------------------------------------ 供应商
    @app.get("/api/suppliers/get/{supplier_id}")
    async def supplier_get(supplier_id: int) -> dict[str, Any]:
        return ok(state.supplier_get(supplier_id))

    @app.get("/api/suppliers/search")
    async def supplier_search(name: str = "") -> dict[str, Any]:
        return ok(state.supplier_search(name))

    @app.get("/api/suppliers/page")
    async def supplier_page(
        current: int = Query(1, ge=1),
        size: int = Query(10, ge=1, le=max_page_size),
        name: str = "",
        status: int | None = Query(None),
        credit_rating: str = "",
    ) -> dict[str, Any]:
        return ok(
            state.supplier_page(
                current, size, name=name, status=status, credit_rating=credit_rating
            )
        )

    @app.post("/api/suppliers/create")
    async def supplier_create(payload: dict[str, Any]) -> dict[str, Any]:
        return ok(state.supplier_create(payload))

    @app.put("/api/suppliers/status/{supplier_id}")
    async def supplier_update_status(supplier_id: int, payload: dict[str, Any]) -> dict[str, Any]:
        return ok(state.supplier_update_status(supplier_id, payload.get("status")))

    # ------------------------------------------------------------ 库存
    @app.get("/api/inventory/get/{inventory_id}")
    async def inventory_get(inventory_id: int) -> dict[str, Any]:
        return ok(state.inventory_get(inventory_id))

    @app.get("/api/inventory/page")
    async def inventory_page(
        current: int = Query(1, ge=1),
        size: int = Query(10, ge=1, le=max_page_size),
        part_name: str = "",
        warehouse_location: str = "",
    ) -> dict[str, Any]:
        return ok(
            state.inventory_page(
                current, size, part_name=part_name, warehouse_location=warehouse_location
            )
        )

    @app.get("/api/inventory/check")
    async def inventory_check() -> dict[str, Any]:
        return ok(state.inventory_all())

    @app.get("/api/inventory/overview")
    async def inventory_overview() -> dict[str, Any]:
        return ok(state.inventory_overview())

    @app.get("/api/inventory/warning")
    async def inventory_warning() -> dict[str, Any]:
        return ok(state.inventory_warning())

    @app.post("/api/inventory/inbound")
    async def inventory_inbound(payload: dict[str, Any]) -> dict[str, Any]:
        return ok(state.inventory_move(payload.get("id"), payload.get("quantity"), inbound=True))

    @app.post("/api/inventory/outbound")
    async def inventory_outbound(payload: dict[str, Any]) -> dict[str, Any]:
        return ok(state.inventory_move(payload.get("id"), payload.get("quantity"), inbound=False))

    # ------------------------------------------------------------ 订单
    @app.get("/api/orders/get/{order_id}")
    async def order_get(order_id: int) -> dict[str, Any]:
        return ok(state.order_get(order_id))

    @app.get("/api/orders/page")
    async def order_page(
        current: int = Query(1, ge=1),
        size: int = Query(10, ge=1, le=max_page_size),
        order_number: str = "",
        status: int | None = Query(None),
        start_date: date | None = None,
        end_date: date | None = None,
    ) -> dict[str, Any]:
        return ok(
            state.order_page(
                current,
                size,
                order_number=order_number,
                status=status,
                start_date=start_date,
                end_date=end_date,
            )
        )

    @app.get("/api/orders/details")
    async def order_details(
        partId: int | None = None,  # noqa: N803 - 与 ERP 的驼峰参数名对齐
        status: int | None = None,
        start: date | None = None,
        end: date | None = None,
        current: int = Query(1, ge=1),
        size: int = Query(10, ge=1, le=max_page_size),
    ) -> dict[str, Any]:
        return ok(
            state.order_lines(
                part_id=partId, status=status, start=start, end=end, current=current, size=size
            )
        )

    @app.get("/api/orders/statistics")
    async def order_statistics(
        start: date | None = None, end: date | None = None
    ) -> dict[str, Any]:
        return ok(state.order_statistics(start=start, end=end))

    @app.post("/api/orders/create")
    async def order_create(payload: dict[str, Any]) -> dict[str, Any]:
        return ok(state.order_create(payload))

    @app.put("/api/orders/update/{order_id}")
    async def order_update(order_id: int, payload: dict[str, Any]) -> dict[str, Any]:
        return ok(state.order_update_details(order_id, payload))

    @app.put("/api/orders/status/{order_id}")
    async def order_update_status(order_id: int, payload: dict[str, Any]) -> dict[str, Any]:
        return ok(state.order_update_status(order_id, payload))

    return app
