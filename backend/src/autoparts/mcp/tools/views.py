"""实体 → 模型可见的 dict。

为什么不让领域实体直接序列化：

1. **字段名**：实体是 Python 风格（``purchase_price``），而模型和 ERP 文档看到的是
   camelCase（``purchasePrice``）。两套名字混用，模型会把同一样东西当成两个字段。
2. **金额**：一律字符串保两位小数。Decimal 进 JSON 会变 float，
   18.10 输出成 18.1，更糟的是可能变成 18.099999……，而采购单差一分钱就要重开单。
3. **派生值**：毛利率、是否有货这类给判断用的字段放在这里，
   放进实体就污染了领域模型（它不该知道「模型想看什么」）。
"""

from __future__ import annotations

from collections.abc import Callable
from decimal import Decimal
from typing import Any

from ...domain.part import Part
from ...domain.supplier import Supplier
from ...shared.pagination import Page

__all__ = ["money_out", "page_view", "part_view", "supplier_view"]


def money_out(value: Decimal) -> str:
    """金额统一输出两位小数字符串，不输出数字类型。"""
    return f"{value:.2f}"


def part_view(part: Part) -> dict[str, Any]:
    return {
        "id": part.id,
        "partCode": part.part_code,
        "oemNumber": part.oem_number,
        "name": part.name,
        "brand": part.brand,
        "model": part.model,
        "applicableModels": list(part.applicable_models),
        "specification": part.specification,
        "unit": part.unit,
        "purchasePrice": money_out(part.purchase_price),
        "suggestedRetailPrice": money_out(part.suggested_retail_price),
        "stockWarningValue": part.stock_warning_value,
        "supplierId": part.supplier_id,
        "category": part.category.value,
        "warrantyPeriod": part.warranty_period,
        "description": part.description,
        # 派生值：采购决策真正看的两个数
        "grossMarginRate": str(part.gross_margin_rate),
    }


def supplier_view(supplier: Supplier) -> dict[str, Any]:
    """信用等级、交期、件等级换成模型能直接判断的布尔值：让它自己比大小容易漏。"""
    return {
        "id": supplier.id,
        "name": supplier.name,
        "status": supplier.status.label,
        "statusCode": int(supplier.status),
        "creditRating": supplier.credit_rating.value,
        "contactPerson": supplier.contact_person,
        "phone": supplier.phone,
        "supplyCapacity": supplier.supply_capacity,
        "brandLevel": supplier.brand_level.value,
        "leadTimeDays": supplier.lead_time_days,
        "isHighRisk": supplier.is_high_risk,
        "isSlow": supplier.is_slow,
        "needsConfirmation": supplier.needs_confirmation,
    }


def page_view(page: Page[Any], mapper: Callable[[Any], dict[str, Any]]) -> dict[str, Any]:
    """把一页实体摊成信封里的 data。

    键名用 ``records/total/current/size/pages``：信封层认得这套名字，
    会自动补 ``meta.total`` 并在截断时保留总数——模型据此知道该翻页。
    """
    return {
        "records": [mapper(item) for item in page.items],
        "total": page.total,
        "current": page.current,
        "size": page.size,
        "pages": page.pages,
    }
