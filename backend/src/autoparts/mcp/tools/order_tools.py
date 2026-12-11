"""订单工具（7 个）。

订单是整条链路上唯一「写」的核心对象，也是最贵的一类错：建错单要么多发一批货，
要么把审批流程卡在错误的状态上。所以这里把三件事显式交给模型看：

- 状态机能往哪走（``allowedNextStatuses``），而不是让它背流转表；
- 明细金额由数量 × 单价推导，入参里没有总价这个字段；
- 改明细只有待审核可以，已审核后改数量等于让审批结论失效。

写操作（create / update / set_status）会进入人工审批，工具本身不做审批。
"""

from __future__ import annotations

from datetime import date
from typing import Annotated

from fastmcp import FastMCP
from pydantic import Field

from ...domain.enums import OrderStatus
from ...domain.money import to_money
from ...domain.order import OrderDetail, OrderDraft
from ...shared.envelope import ToolResult, envelope
from ...shared.errors import BusinessError, ParamError
from ...shared.pagination import page_size_hint
from ..deps import Dependencies
from .base import as_param, page_of, param_id, param_text
from .schemas import OrderLineInput
from .views import order_line_view, order_statistics_view, order_view, page_view

__all__ = ["register_order_tools"]


def _to_details(lines: list[OrderLineInput]) -> tuple[OrderDetail, ...]:
    """工具入参 → 领域明细。校验（数量 > 0、单价 > 0、同件不可重复）全在领域层。"""
    if not lines:
        raise ParamError(
            "订单明细不能为空",
            hint="至少传一行明细：part_id / quantity / unit_price",
        )
    return tuple(
        OrderDetail(
            part_id=line.part_id,
            quantity=line.quantity,
            unit_price=to_money(line.unit_price, field="明细单价"),
        )
        for line in lines
    )


def _parse_date(field: str, value: str | None) -> date | None:
    if value is None or not value.strip():
        return None
    try:
        return date.fromisoformat(value.strip())
    except ValueError:
        raise ParamError(
            f"{field} 必须是 YYYY-MM-DD 格式，收到 {value!r}",
            hint="如 2026-03-01；不确定就先不传，别猜",
        ) from None


def _order_status_code(value: str | None) -> int | None:
    """把「已审核 / 2 / approved」翻译成 ERP 要的 0~4。没传就不筛。"""
    if value is None or not str(value).strip():
        return None
    with as_param("状态筛选不合法"):
        return int(OrderStatus.from_label(value))


async def _resolve_part(
    deps: Dependencies, part_id: int | None, part_name: str | None
) -> int | None:
    """把「零部件名称」换成 ERP 能筛的 part_id。

    上游的明细接口只支持 ``partId``，所以按名称查必须先定位到唯一一个零部件。
    命中多个时**不猜**：报 param 错并列出候选，让模型改用 part_id——
    随手挑一个会把「多个件的采购量」当成一个件的结论。
    """
    if part_name is None or not str(part_name).strip():
        return param_id("part_id", part_id) if part_id is not None else None
    if part_id is not None:
        raise ParamError(
            "part_id 和 part_name 只能给一个",
            hint="想按名称查就给 part_name；已经知道 ID 就直接给 part_id",
        )
    keyword = param_text("part_name", part_name, max_length=64)
    matches = await deps.parts.search_by_name(keyword)
    if not matches:
        raise BusinessError(
            f"没有名称包含「{keyword}」的零部件",
            hint="先用 part_search 确认品名（可能是别名或错字），或改用 part_id",
        )
    if len(matches) > 1:
        candidates = "、".join(f"{part.id}={part.name}" for part in matches[:5])
        more = "" if len(matches) <= 5 else f" 等 {len(matches)} 个"
        raise ParamError(
            f"「{keyword}」匹配到 {len(matches)} 个零部件，无法确定是哪一个",
            hint=f"请改用 part_id 精确指定：{candidates}{more}",
        )
    return matches[0].id


def register_order_tools(server: FastMCP, deps: Dependencies) -> None:
    @server.tool()
    @envelope
    async def order_get(
        id: Annotated[int, Field(description="订单 ID")],
    ) -> ToolResult:
        """按 ID 查订单详情：明细行、金额、当前状态、以及**接下来允许流转到哪些状态**。

        任何关于「这单能不能改 / 能不能发货」的判断都先查这里，别凭状态名猜。
        """
        order_id = param_id("id", id)
        order = await deps.orders.get(order_id)
        if order is None:
            raise ParamError(
                f"订单 {order_id} 不存在",
                hint="用 order_page 浏览订单列表，拿到真实订单 ID",
            )
        return ToolResult.success(order_view(order))

    @server.tool()
    @envelope
    async def order_page(
        current: Annotated[int, Field(description="页码，从 1 开始")] = 1,
        size: Annotated[int, Field(description=f"每页条数，{page_size_hint()}")] = 10,
        order_number: Annotated[str | None, Field(description="订单号，精确/前缀匹配")] = None,
        status: Annotated[str | None, Field(description="只看某状态，如「已审核」")] = None,
        start_date: Annotated[str | None, Field(description="下单日 >= YYYY-MM-DD")] = None,
        end_date: Annotated[str | None, Field(description="下单日 <= YYYY-MM-DD")] = None,
    ) -> ToolResult:
        """分页浏览采购订单，可按订单号 / 状态 / 时间范围筛。

        筛选发生在**服务端**，所以 ``total`` 是筛完的总数；不要用「翻完所有页
        再自己找」代替，那会烧掉整段上下文预算。只看明细行用 order_search_details。
        """
        page = await deps.orders.page(
            page_of(
                current,
                size,
                order_number=order_number,
                # 人话 → 0~4：ERP 的筛选参数是数字
                status=_order_status_code(status),
                start_date=_parse_date("start_date", start_date),
                end_date=_parse_date("end_date", end_date),
            )
        )
        return ToolResult.success(page_view(page, order_view))

    @server.tool()
    @envelope
    async def order_search_details(
        part_id: Annotated[int | None, Field(description="只看某个零部件（ID）")] = None,
        part_name: Annotated[
            str | None, Field(description="只看某个零部件（名称，模糊匹配）")
        ] = None,
        status: Annotated[str | None, Field(description="只看某状态，如「已审核」")] = None,
        start: Annotated[str | None, Field(description="下单日 >= YYYY-MM-DD")] = None,
        end: Annotated[str | None, Field(description="下单日 <= YYYY-MM-DD")] = None,
        current: Annotated[int, Field(description="页码，从 1 开始")] = 1,
        size: Annotated[int, Field(description=f"每页条数，{page_size_hint()}")] = 10,
    ) -> ToolResult:
        """按零部件 / 状态 / 时间范围查订单明细行（订单头 + 明细 + 零部件名摊平）。

        「这件今年采购了多少」「已审核但还没发货的有哪些行」这类分析用这个，
        它比 order_page 更适合按条件筛，因为筛选发生在服务端。
        零部件可以用 ID 或名称指定，但**只能给一个**：名称命中多个件时会报错并
        列出候选，此时改用 part_id——挑一个会对不上「这件到底买了多少」。
        """
        pid = await _resolve_part(deps, part_id, part_name)
        target: OrderStatus | None = None
        if status is not None:
            with as_param("状态筛选不合法"):
                target = OrderStatus.from_label(status)
        page = await deps.orders.search_lines(
            part_id=pid,
            status=target,
            start=_parse_date("start", start),
            end=_parse_date("end", end),
            query=page_of(current, size),
        )
        return ToolResult.success(page_view(page, order_line_view))

    @server.tool()
    @envelope
    async def order_statistics(
        start: Annotated[str | None, Field(description="下单日 >= YYYY-MM-DD")] = None,
        end: Annotated[str | None, Field(description="下单日 <= YYYY-MM-DD")] = None,
    ) -> ToolResult:
        """采购统计：订单总数、总金额、按状态分布、客单价（可按时间范围过滤）。

        回答「这段时间采购花了多少」「还有几单没到货」用这个，
        不要自己把 order_page 的结果加起来——分页会漏。
        """
        stats = await deps.orders.statistics(
            start=_parse_date("start", start), end=_parse_date("end", end)
        )
        return ToolResult.success(order_statistics_view(stats))

    @server.tool()
    @envelope
    async def order_create(
        order_number: Annotated[str, Field(description="订单号，PO + 至少 6 位数字")],
        lines: Annotated[list[OrderLineInput], Field(description="订单明细，至少一行")],
        create_by: Annotated[str, Field(description="创建人")],
        expected_arrival_date: Annotated[
            str | None, Field(description="预计到货日 YYYY-MM-DD，可留空")
        ] = None,
    ) -> ToolResult:
        """创建采购订单（初始状态：待审核）。

        下单前请确认：供应商可合作、价格来自 part 数据而不是记忆、订单号未被占用。
        同一零部件不要拆成多行——同一单里重复的件会被拒绝并要求合并。
        写操作，创建后必须走人工审批才会流转。
        """
        with as_param("新建订单参数不合法"):
            draft = OrderDraft(
                order_number=order_number,
                details=_to_details(lines),
                create_by=create_by,
                expected_arrival_date=_parse_date("expected_arrival_date", expected_arrival_date),
            )
        created = await deps.orders.create(draft)
        return ToolResult.success(order_view(created))

    @server.tool()
    @envelope
    async def order_update(
        id: Annotated[int, Field(description="订单 ID")],
        lines: Annotated[list[OrderLineInput], Field(description="新的完整明细，覆盖原明细")],
    ) -> ToolResult:
        """修改订单明细（整单覆盖，不是增量）。

        只有「待审核」状态可以改：已审核之后改数量等于让审批结论失效，必须先红冲。
        不传的行会被删除，所以要么传全量，要么先 order_get 拿原明细再改。
        写操作，会进入人工审批。
        """
        order_id = param_id("id", id)
        with as_param("修改明细参数不合法"):
            details = _to_details(lines)
        updated = await deps.orders.update_details(order_id, details)
        return ToolResult.success(order_view(updated))

    @server.tool()
    @envelope
    async def order_update_status(
        id: Annotated[int, Field(description="订单 ID")],
        status: Annotated[str, Field(description="目标状态：已审核 / 已发货 / 已收货 / 已完成")],
    ) -> ToolResult:
        """流转订单状态（只能沿 待审核→已审核→已发货→已收货→已完成 前进）。

        不允许跳跃，也不允许回退：回退意味着撤销一笔已发生的业务，那是红冲单据，
        不是改状态。当前状态允许的下一步见 order_get 的 allowedNextStatuses。
        写操作，会进入人工审批。
        """
        order_id = param_id("id", id)
        with as_param("目标状态不合法"):
            target = OrderStatus.from_label(status)
        current = await deps.orders.get(order_id)
        if current is None:
            raise ParamError(
                f"订单 {order_id} 不存在",
                hint="用 order_page 浏览订单列表，拿到真实订单 ID",
            )
        if not current.can_transition_to(target):
            raise BusinessError(
                f"订单 {current.order_number} 当前为 {current.status.label}，"
                f"不能流转到 {target.label}",
                hint=(
                    "允许的下一步："
                    + (
                        "、".join(item.label for item in sorted(current.status.allowed_next))
                        or "无（已是终态）"
                    )
                ),
            )
        updated = await deps.orders.update_status(order_id, target)
        return ToolResult.success(order_view(updated))
