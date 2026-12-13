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

from ...domain.inventory import Inventory
from ...domain.order import PurchaseOrder
from ...domain.part import Part
from ...domain.supplier import Supplier
from ...domain.views import OrderLineView, OrderStatistics
from ...shared.pagination import Page

__all__ = [
    "inventory_view",
    "money_out",
    "order_line_view",
    "order_statistics_view",
    "order_view",
    "page_view",
    "part_view",
    "stock_summary",
    "supplier_view",
]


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
        # 只给风险事实，不给「要不要人工确认」的结论：写操作一律进审批，
        # 那个「确认」就是审批本身。再给一个 needsConfirmation，模型就会拿它
        # 当拦截条件，停在嘴上等用户点头，单子反而提交不上去。
        "isHighRisk": supplier.is_high_risk,
        "isSlow": supplier.is_slow,
    }


def inventory_view(inventory: Inventory) -> dict[str, Any]:
    """单个库位/批次的库存快照。

    ``belowSafe``/``shortage`` 是算好的：让模型自己比 quantity < safeStock，
    它会在长对话里把两个数字搞混，然后报一个「库存充足」的错误结论。
    """
    return {
        "id": inventory.id,
        "partId": inventory.part_id,
        "partName": inventory.part_name,
        "quantity": inventory.quantity,
        "safeStock": inventory.safe_stock,
        "warehouseLocation": inventory.warehouse_location,
        "batchNo": inventory.batch_no,
        "belowSafe": inventory.is_below_safe,
        "shortage": inventory.shortage,
    }


def stock_summary(part_id: int, rows: list[Inventory]) -> dict[str, Any]:
    """同一零部件的多批次汇总。

    安全库存取任一行的值：同一零部件的安全库存由物料档案决定，各批次应当一致。
    取平均会在某批次档案填错时造出一个「看起来够用」的假结论。
    """
    first = rows[0]
    total = sum(row.quantity for row in rows)
    safe = first.safe_stock
    return {
        "partId": part_id,
        "partName": first.part_name,
        "totalQuantity": total,
        "safeStock": safe,
        "belowSafe": total < safe,
        "shortage": max(0, safe - total),
        "batchCount": len(rows),
        "batches": [
            {
                "inventoryId": row.id,
                "quantity": row.quantity,
                "warehouseLocation": row.warehouse_location,
                "batchNo": row.batch_no,
            }
            for row in rows
        ],
    }


def order_view(order: PurchaseOrder) -> dict[str, Any]:
    """订单详情。``allowedNextStatuses`` 是给模型看的：它不该自己推导状态机能往哪走。"""
    return {
        "id": order.id,
        "orderNumber": order.order_number,
        "status": order.status.label,
        "statusCode": int(order.status),
        "itemCount": order.item_count,
        "totalQuantity": order.total_quantity,
        "totalAmount": money_out(order.total_amount),
        "createBy": order.create_by,
        "createTime": order.create_time.isoformat(sep=" "),
        "expectedArrivalDate": (
            order.expected_arrival_date.isoformat() if order.expected_arrival_date else None
        ),
        "allowedNextStatuses": [
            {"statusCode": int(item), "status": item.label}
            for item in sorted(order.status.allowed_next)
        ],
        "lines": [
            {
                "partId": detail.part_id,
                "quantity": detail.quantity,
                "unitPrice": money_out(detail.unit_price),
                "amount": money_out(detail.amount),
            }
            for detail in order.details
        ],
    }


def order_line_view(line: OrderLineView) -> dict[str, Any]:
    """订单明细宽表的一行：订单头 + 明细 + 零部件名，供分析类问题直接聚合。"""
    return {
        "orderId": line.order_id,
        "orderNumber": line.order_number,
        "partId": line.part_id,
        "partName": line.part_name,
        "quantity": line.quantity,
        "unitPrice": money_out(line.unit_price),
        "amount": money_out(line.amount),
        "status": line.status.label,
        "statusCode": int(line.status),
        "createTime": line.create_time.isoformat(sep=" "),
    }


def order_statistics_view(stats: OrderStatistics) -> dict[str, Any]:
    return {
        "totalOrders": stats.total_orders,
        "totalAmount": money_out(stats.total_amount),
        "byStatus": [
            {
                "status": status.label,
                "statusCode": int(status),
                "count": count,
                "amount": None if amount is None else money_out(amount),
            }
            for status, count, amount in stats.by_status
        ],
        "averageAmount": (
            money_out(stats.total_amount / stats.total_orders) if stats.total_orders else "0.00"
        ),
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
