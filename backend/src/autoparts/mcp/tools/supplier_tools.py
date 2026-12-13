"""供应商工具（5 个）。

采购 Agent 最容易犯的错不是「选贵了」，而是「选了一个不该下这家」：信用 C 级、
已停用、交期 60 天。所以这里除了搬运字段，还把风险判断算成布尔值直接给出去
（``isHighRisk`` / ``isSlow`` / ``status``），模型不需要自己比较枚举大小。

只说事实，不说「要不要人工确认」：写操作一律进审批，那个确认就是审批本身。
把结论也塞给模型，它就会拿它当拦截条件，停在嘴上等用户点头。
"""

from __future__ import annotations

from typing import Annotated

from fastmcp import FastMCP
from pydantic import Field

from ...domain.enums import BrandLevel, CreditRating, SupplierStatus
from ...domain.supplier import SupplierDraft
from ...shared.envelope import ToolResult, envelope
from ...shared.errors import ParamError
from ..deps import Dependencies
from .base import as_param, page_of, page_size_hint, param_id, param_text
from .views import page_view, supplier_view

__all__ = ["register_supplier_tools"]


def _supplier_status_code(value: str | None) -> int | None:
    """把「合作中 / 已停用 / 1 / active」翻译成 ERP 要的 0/1。没传就不筛。"""
    if value is None or not str(value).strip():
        return None
    with as_param("状态筛选不合法"):
        return int(SupplierStatus.from_label(value))


def register_supplier_tools(server: FastMCP, deps: Dependencies) -> None:
    @server.tool()
    @envelope
    async def supplier_get(
        id: Annotated[int, Field(description="供应商 ID")],
    ) -> ToolResult:
        """按 ID 查供应商详情：合作状态、信用等级、交期、件等级。

        下单、比价、判断「能不能换这家」之前都应该先查一次，不要凭记忆。
        `isHighRisk` / `isSlow` 是**提示**，不是拦截：高风险就照常提交订单，在结论里
        说明风险，由审批人决定；真正不能下单的只有 `status` 为停用（statusCode=0）。
        """
        supplier_id = param_id("id", id)
        supplier = await deps.suppliers.get(supplier_id)
        if supplier is None:
            raise ParamError(
                f"供应商 {supplier_id} 不存在",
                hint="用 supplier_query 按名称搜索，或 supplier_page 浏览，拿到真实 ID 再查",
            )
        return ToolResult.success(supplier_view(supplier))

    @server.tool()
    @envelope
    async def supplier_query(
        name: Annotated[str, Field(description="供应商名称关键词，如「曼牌」")],
    ) -> ToolResult:
        """按名称关键词模糊搜索供应商。

        客户说「还是找上次那家」而只有名字时用。命中可能多家（同名不同区域），
        拿到 ID 后用 supplier_get 逐个确认信用与交期。
        """
        keyword = param_text("name", name, max_length=100)
        suppliers = await deps.suppliers.search_by_name(keyword)
        return ToolResult.success(
            {
                "keyword": keyword,
                "records": [supplier_view(item) for item in suppliers],
                "total": len(suppliers),
            }
        )

    @server.tool()
    @envelope
    async def supplier_page(
        current: Annotated[int, Field(description="页码，从 1 开始")] = 1,
        size: Annotated[int, Field(description=f"每页条数，{page_size_hint()}")] = 10,
        name: Annotated[str | None, Field(description="供应商名称，模糊匹配")] = None,
        status: Annotated[str | None, Field(description="合作状态，如「合作中」")] = None,
        credit_rating: Annotated[str | None, Field(description="信用等级 A/B/C/D")] = None,
    ) -> ToolResult:
        """分页浏览供应商，可按名称 / 状态 / 信用等级筛。

        用于「有哪些可选货源」这类没有具体名字的探索。筛条件在服务端生效。
        """
        page = await deps.suppliers.page(
            page_of(
                current,
                size,
                name=name,
                # 人话 → 0/1：ERP 的筛选参数是数字，直接传「合作中」它会筛出 0 条
                status=_supplier_status_code(status),
                credit_rating=credit_rating,
            )
        )
        return ToolResult.success(page_view(page, supplier_view))

    @server.tool()
    @envelope
    async def supplier_create(
        name: Annotated[str, Field(description="供应商名称，全称")],
        contact_person: Annotated[str, Field(description="联系人")],
        phone: Annotated[str, Field(description="联系电话，手机或座机")],
        supply_capacity: Annotated[str, Field(description="供货能力，如「月供 500 套」")],
        credit_rating: Annotated[str, Field(description="信用等级 A/B/C/D")],
        brand_level: Annotated[str, Field(description="件等级：原厂件 / 品牌件 / 副厂件")],
        lead_time_days: Annotated[int, Field(description="交货周期（天），0..120")],
    ) -> ToolResult:
        """新建供应商档案（默认「合作中」状态）。

        新建的供应商一律先处于合作中，状态变更用 supplier_update_status。
        信用等级与件等级直接影响后续能不能下单，请按实际资料填写，不要猜。
        写操作，会进入人工审批。
        """
        with as_param("新建供应商参数不合法"):
            draft = SupplierDraft(
                name=name,
                contact_person=contact_person,
                phone=phone,
                supply_capacity=supply_capacity,
                credit_rating=CreditRating.from_erp(credit_rating),
                brand_level=BrandLevel.from_erp(brand_level),
                lead_time_days=lead_time_days,
            )
        created = await deps.suppliers.create(draft)
        return ToolResult.success(supplier_view(created))

    @server.tool()
    @envelope
    async def supplier_update_status(
        id: Annotated[int, Field(description="供应商 ID")],
        status: Annotated[str, Field(description="目标状态：合作中 / 已停用")],
    ) -> ToolResult:
        """变更供应商合作状态（合作中 / 已停用）。

        停用前请确认该供应商名下零部件是否已转到其他货源——停用只改状态，
        不会处理在途订单与关联物料。写操作会进入人工审批。
        """
        supplier_id = param_id("id", id)
        with as_param("目标状态不合法"):
            target = SupplierStatus.from_label(status)
        updated = await deps.suppliers.update_status(supplier_id, target)
        return ToolResult.success(supplier_view(updated))
