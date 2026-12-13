"""库存工具（6 个）。

库存是这条链路上最容易造成「账面没错、仓库没货」的地方，所以三件事分开做：

- 看单个库位/批次：``inventory_get``
- 看某个零部件整体还有多少（跨批次汇总）：``inventory_check``
- 看哪些件已经低于安全库存：``inventory_warning``

出入库是写操作，数量校验发生在领域层（``with_inbound`` / ``with_outbound``），
这里只负责把「出库超过现有库存」这类 ERP 拒绝原样翻译成模型能读懂的话。
"""

from __future__ import annotations

from collections import defaultdict
from typing import Annotated, Any

from fastmcp import FastMCP
from pydantic import Field

from ...domain.inventory import Inventory, StockOverview
from ...shared.envelope import ToolResult, envelope
from ...shared.errors import ParamError
from ..deps import Dependencies
from .base import as_param, page_of, page_size_hint, param_id, param_int
from .views import inventory_view, page_view, stock_summary

__all__ = ["register_inventory_tools"]


def _group_by_part(rows: tuple[Inventory, ...]) -> list[dict[str, Any]]:
    """按零部件聚合批次，顺序保持 ERP 返回顺序（便于人工对照盘点表）。"""
    grouped: dict[int, list[Inventory]] = defaultdict(list)
    for row in rows:
        grouped[row.part_id].append(row)
    return [stock_summary(part_id, batches) for part_id, batches in grouped.items()]


def _overview_view(overview: StockOverview) -> dict[str, Any]:
    """全库总览视图：分类明细 + 全局合计。固定 6 行，不随零部件数量增长。"""
    return {
        "byCategory": [
            {
                "category": row.category,
                "parts": row.parts,
                "quantity": row.quantity,
                "belowSafe": row.below_safe,
                "shortage": row.shortage,
            }
            for row in overview.by_category
        ],
        "totalParts": overview.total_parts,
        "totalQuantity": overview.total_quantity,
        "belowSafe": overview.below_safe,
        "totalShortage": overview.total_shortage,
    }


async def _precheck_move(
    deps: Dependencies, inventory_id: int, delta: int, *, inbound: bool
) -> None:
    """写之前用领域规则预检；记录不存在时交给 ERP 返回 404。

    跨用户并发时查与写之间仍有窗口，真 ERP 的数量校验是最后一道。
    """
    current = await deps.inventory.get(inventory_id)
    if current is None:
        return
    with as_param("入库参数不合法" if inbound else "出库参数不合法"):
        if inbound:
            current.with_inbound(delta)
        else:
            current.with_outbound(delta)


def register_inventory_tools(server: FastMCP, deps: Dependencies) -> None:
    @server.tool()
    @envelope
    async def inventory_get(
        id: Annotated[int, Field(description="库存记录 ID（不是零部件 ID）")],
    ) -> ToolResult:
        """按库存记录 ID 查一个库位/批次的库存快照。

        注意 id 是库存记录 ID，来自 inventory_page / inventory_warning 的结果。
        想知道「某个零部件总共还有多少」，用 inventory_check 并传零部件 ID。
        """
        inventory_id = param_id("id", id)
        record = await deps.inventory.get(inventory_id)
        if record is None:
            raise ParamError(
                f"库存记录 {inventory_id} 不存在",
                hint="库存 ID 不是零部件 ID：先用 inventory_page 或 inventory_warning 拿到真实 ID",
            )
        return ToolResult.success(inventory_view(record))

    @server.tool()
    @envelope
    async def inventory_page(
        current: Annotated[int, Field(description="页码，从 1 开始")] = 1,
        size: Annotated[int, Field(description=f"每页条数，{page_size_hint()}")] = 10,
        part_name: Annotated[str | None, Field(description="零部件名称，模糊匹配")] = None,
        warehouse_location: Annotated[str | None, Field(description="仓库/库位名")] = None,
    ) -> ToolResult:
        """分页浏览库存快照（按库位/批次一条记录）。只看预警项请用 inventory_warning。

        筛条件在**服务端**生效：先筛再分页，所以 ``total`` 是筛完的总数。
        不要用「翻遍所有页再自己挑」代替：那会烧掉整段上下文预算。
        """
        page = await deps.inventory.page(
            page_of(current, size, part_name=part_name, warehouse_location=warehouse_location)
        )
        return ToolResult.success(page_view(page, inventory_view))

    @server.tool()
    @envelope
    async def inventory_check(
        part_id: Annotated[
            int | None, Field(description="零部件 ID；留空则汇总全库（盘点总览）")
        ] = None,
    ) -> ToolResult:
        """库存盘点：传 part_id 看单个零部件的跨批次汇总，留空看全库总览。

        回答「这件还能做多少台」「是不是该补货」时传 part_id，别用单条库存记录下结论：
        同一零部件往往分散在多个批次，只看一条会低估或缺货。
        回答「仓库整体情况怎么样」时留空：返回**按分类汇总**（固定 6 行）+ 全局缺口合计。
        不再逐零部件返回——上万行物料的全库快照谁也读不完。
        只要「快没了的」则用 inventory_warning。
        """
        if part_id is None:
            return ToolResult.success(_overview_view(await deps.inventory.overview()))
        rows = await deps.inventory.list_all()
        pid = param_id("part_id", part_id)
        selected = tuple(row for row in rows if row.part_id == pid)
        if not selected:
            raise ParamError(
                f"零部件 {pid} 没有任何库存记录",
                hint="先确认零部件 ID 正确（part_search / part_page），再查库存",
            )
        return ToolResult.success(stock_summary(pid, list(selected)))

    @server.tool()
    @envelope
    async def inventory_warning() -> ToolResult:
        """列出所有低于安全库存的批次，按缺口从大到小排序。

        「哪些件快没了」的标准入口。返回里的 shortage 是距安全库存还差多少件，
        直接用它决定补货数量，不要自己拿 safeStock 减 quantity。
        """
        rows = await deps.inventory.list_below_safe()
        items = sorted(
            (inventory_view(row) for row in rows),
            key=lambda view: view["shortage"],
            reverse=True,
        )
        return ToolResult.success(
            {
                "records": items,
                "total": len(items),
                "totalShortage": sum(int(view["shortage"]) for view in items),
            }
        )

    @server.tool()
    @envelope
    async def inventory_inbound(
        id: Annotated[int, Field(description="库存记录 ID")],
        quantity: Annotated[int, Field(description="入库数量（件），必须 > 0")],
    ) -> ToolResult:
        """入库：给指定库存记录增加数量，返回变更后的快照。

        写操作，会进入人工审批。批次与库位不会因入库而改变；新批次请单独建档。
        """
        inventory_id = param_id("id", id)
        delta = param_int("入库数量", quantity, minimum=1)
        await _precheck_move(deps, inventory_id, delta, inbound=True)
        updated = await deps.inventory.inbound(inventory_id, delta)
        return ToolResult.success(inventory_view(updated))

    @server.tool()
    @envelope
    async def inventory_outbound(
        id: Annotated[int, Field(description="库存记录 ID")],
        quantity: Annotated[int, Field(description="出库数量（件），必须 > 0")],
    ) -> ToolResult:
        """出库：从指定库存记录扣减数量，返回变更后的快照。

        出库不能超过现有库存（ERP 会拒绝，负库存等于账实不符）。
        提交前先用 inventory_get 或 inventory_check 确认手里真的有这么多。
        写操作，会进入人工审批。
        """
        inventory_id = param_id("id", id)
        delta = param_int("出库数量", quantity, minimum=1)
        await _precheck_move(deps, inventory_id, delta, inbound=False)
        updated = await deps.inventory.outbound(inventory_id, delta)
        return ToolResult.success(inventory_view(updated))
