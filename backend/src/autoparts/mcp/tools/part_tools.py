"""零部件工具（5 个）。

工具是「模型的手」，所以每个函数的 docstring 都在回答同一个问题：
**什么时候该用它，而不是别的工具？** 描述写得含糊，模型就会拿 part_query 去猜名字，
或者拿 part_search 去翻整个库——两次失败之后它就开始编数据。

参数校验与信封不在这里：``base`` 负责把领域校验翻成 param 错，``envelope`` 负责
序列化、异常归一与输出预算。
"""

from __future__ import annotations

from typing import Annotated

from fastmcp import FastMCP
from pydantic import Field

from ...domain.money import to_money
from ...domain.part import PartDraft
from ...shared.envelope import ToolResult, envelope
from ...shared.errors import ParamError
from ..deps import Dependencies
from .base import as_param, page_of, page_size_hint, param_id, param_text
from .views import page_view, part_view

__all__ = ["register_part_tools"]


def register_part_tools(server: FastMCP, deps: Dependencies) -> None:
    @server.tool()
    @envelope
    async def part_query(
        id: Annotated[int, Field(description="零部件 ID")],
    ) -> ToolResult:
        """按 ID 查询单个零部件的完整信息（含采购价、零售价、毛利率、适用车型、质保）。

        ID 从 part_search / part_page / part_by_supplier 的结果里拿。
        不知道 ID 时不要猜数字：先搜索。
        """
        part_id = param_id("id", id)
        part = await deps.parts.get(part_id)
        if part is None:
            raise ParamError(
                f"零部件 {part_id} 不存在",
                hint="用 part_search 按名称搜索，或 part_page 浏览，拿到真实 ID 再查",
            )
        return ToolResult.success(part_view(part))

    @server.tool()
    @envelope
    async def part_search(
        name: Annotated[str, Field(description="品名关键词，如「机油滤清器」")],
        brand: Annotated[
            str | None,
            Field(description="品牌，如「博世」。用户提了牌子就一定带上，别靠翻页找"),
        ] = None,
    ) -> ToolResult:
        """按品名关键词模糊搜索零部件，可再按品牌筛。

        适合「客户说想换空调滤芯」「有没有博世的刹车片」这类入口。
        **有品牌就用 brand 一次筛完**：光搜「刹车片」会命中几十条、信封装不下，
        而翻页补全既贵又多轮——一次带全条件才是对的做法。
        要精确筛价格/车型，用 part_query 拿到 ID 后逐个看。
        """
        keyword = param_text("name", name, max_length=64)
        wanted = param_text("brand", brand, max_length=64) if brand else ""
        parts = await deps.parts.search_by_name(keyword)
        if wanted:
            # 在已取回的结果里筛：search_by_name 本来就返回全部命中，不额外多打一次 ERP。
            # 品牌是采购的第一筛选条件，放在这一层而不是逼用户翻几十页。
            parts = tuple(part for part in parts if wanted in part.brand)
        return ToolResult.success(
            {
                "keyword": keyword,
                "brand": wanted or None,
                "records": [part_view(part) for part in parts],
                "total": len(parts),
            }
        )

    @server.tool()
    @envelope
    async def part_page(
        current: Annotated[int, Field(description="页码，从 1 开始")] = 1,
        size: Annotated[int, Field(description=f"每页条数，{page_size_hint()}")] = 10,
        name: Annotated[str | None, Field(description="零部件名称，模糊匹配")] = None,
        category: Annotated[str | None, Field(description="分类，如「制动系统」")] = None,
        supplier_id: Annotated[int | None, Field(description="只看某个供应商供的件")] = None,
    ) -> ToolResult:
        """分页浏览零部件，可按名称 / 分类 / 供应商筛。

        没有明确线索、需要「先看看库里都有什么」时用。筛条件在服务端生效，
        不要靠放大 size 一次拿完：结果超预算会被截断，正确做法是翻页。
        """
        page = await deps.parts.page(
            page_of(
                current,
                size,
                name=name,
                category=category,
                supplier_id=param_id("supplier_id", supplier_id)
                if supplier_id is not None
                else None,
            )
        )
        return ToolResult.success(page_view(page, part_view))

    @server.tool()
    @envelope
    async def part_by_supplier(
        supplier_id: Annotated[int, Field(description="供应商 ID")],
    ) -> ToolResult:
        """列出某个供应商供应的全部零部件。

        用于「这家还能供什么」或比价前确认可替代货源。supplier_id 从供应商工具拿。
        """
        sid = param_id("supplier_id", supplier_id)
        # 先确认供应商存在：ERP 对「不存在」和「没有关联件」都返回空数组，
        # 不区分的话模型会以为这家供应商只是暂时没货。
        if await deps.suppliers.get(sid) is None:
            raise ParamError(
                f"供应商 {sid} 不存在",
                hint="先用 supplier_query 按名称搜索，或 supplier_page 浏览，拿到真实 ID",
            )
        parts = await deps.parts.list_by_supplier(sid)
        return ToolResult.success(
            {
                "supplierId": sid,
                "records": [part_view(part) for part in parts],
                "total": len(parts),
            }
        )

    @server.tool()
    @envelope
    async def part_create(
        part_code: Annotated[str, Field(description="内部编码，格式 AP-1001")],
        oem_number: Annotated[str, Field(description="原厂件号，大写字母数字，如 06L115562B")],
        name: Annotated[str, Field(description="品名")],
        brand: Annotated[str, Field(description="品牌")],
        model: Annotated[str, Field(description="型号")],
        applicable_models: Annotated[
            list[str], Field(description="适用车型，至少一条，如「大众速腾 1.4T 2018-2022」")
        ],
        specification: Annotated[str, Field(description="规格，如 M20x1.5")],
        unit: Annotated[str, Field(description="计量单位，如 个 / 套 / 升")],
        purchase_price: Annotated[float, Field(description="采购价（元），必须 > 0")],
        suggested_retail_price: Annotated[float, Field(description="建议零售价（元），>= 0")],
        stock_warning_value: Annotated[int, Field(description="库存预警值（件），低于它要补货")],
        supplier_id: Annotated[int, Field(description="供应商 ID")],
        category: Annotated[str, Field(description="类别，如 滤清系统 / 制动系统")],
        warranty_period: Annotated[str, Field(description="质保期，如 12个月/2万公里")],
        description: Annotated[str, Field(description="备注，可留空")] = "",
    ) -> ToolResult:
        """新建零部件档案。

        调用前必须确认：供应商存在且在合作状态、内部编码未被占用（part_query 查不到即可）、
        OEM 件号与车型已从客户或供应商处核对。写操作会进入人工审批，参数错一次就白等一轮。
        """
        with as_param("新建零部件参数不合法"):
            draft = PartDraft(
                part_code=part_code,
                oem_number=oem_number,
                name=name,
                brand=brand,
                model=model,
                applicable_models=tuple(applicable_models),
                specification=specification,
                unit=unit,
                purchase_price=to_money(purchase_price, field="采购价"),
                suggested_retail_price=to_money(suggested_retail_price, field="建议零售价"),
                stock_warning_value=stock_warning_value,
                supplier_id=supplier_id,
                category=category,  # type: ignore[arg-type]
                warranty_period=warranty_period,
                description=description,
            )
        created = await deps.parts.create(draft)
        return ToolResult.success(part_view(created))
