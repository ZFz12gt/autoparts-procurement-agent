"""ERP 数据与领域实体之间的唯一转换点。

为什么必须「唯一」：ERP 用 camelCase、用 0/1 表示状态、用字符串表示金额和日期；
一旦这些转换散落在仓储、工具、API 各处，改一个字段名就要全项目搜一遍，而且
一定会有漏掉的那一处，表现为「某个页面显示 0」。

归责：
- 缺字段、类型不对、日期解析失败 → ``InfrastructureError``（system）
  这不是模型能修的，让它重试只会烧钱。
- 值不合法但不变量能说清 → 领域抛 ``DomainError``，这里统一翻成 ``InfrastructureError``，
  因为数据是从 ERP 出来的，锅不在调用方。

金额出站：JSON 数字无法表达精确小数，所以用字符串发送 ``Decimal`` 的原文。
如果将来对接的 ERP 只收数字，改 ``_money_out`` 一处即可——这就是单一转换点的价值。
"""

from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from datetime import date, datetime
from decimal import Decimal
from typing import Any, TypeVar

from ...domain.enums import BrandLevel, CreditRating, OrderStatus, PartCategory, SupplierStatus
from ...domain.errors import DomainError
from ...domain.inventory import CategoryStock, Inventory, StockOverview
from ...domain.order import OrderDetail, OrderDraft, PurchaseOrder
from ...domain.part import Part, PartDraft
from ...domain.supplier import Supplier, SupplierDraft
from ...domain.views import OrderLineView, OrderStatistics
from ...shared.errors import InfrastructureError
from ...shared.pagination import Page, PageQuery

__all__ = [
    "details_to_payload",
    "order_to_payload",
    "part_to_payload",
    "supplier_to_payload",
    "to_inventory",
    "to_order",
    "to_order_line_view",
    "to_order_statistics",
    "to_overview",
    "to_page",
    "to_part",
    "to_supplier",
]

T = TypeVar("T")

#: ERP 分页信封里可能出现的行数组字段名（不同接口历史上用过不同的名字）
_ROWS_KEYS = ("records", "list", "rows", "items")

_MISSING = object()


# ---------------------------------------------------------------- 基础设施


def _field(raw: Mapping[str, Any], key: str, label: str) -> Any:
    value = raw.get(key, _MISSING)
    if value is _MISSING:
        raise InfrastructureError(
            f"ERP 返回的{label}缺少字段 {key}",
            hint="检查 ERP 接口版本或字段名是否变更，不要重试",
            context={"field": key},
        )
    return value


def _identify(raw: Mapping[str, Any]) -> str:
    for key in ("id", "orderNumber", "partCode", "name"):
        if raw.get(key) not in (None, ""):
            return f"{key}={raw[key]}"
    return "无标识"


@contextmanager
def _as_infrastructure(label: str, raw: Mapping[str, Any]) -> Iterator[None]:
    """领域不变量失败时补上「这是谁的数据」，再归到 system。"""
    try:
        yield
    except DomainError as exc:
        raise InfrastructureError(
            f"ERP 返回的{label}数据不合法（{_identify(raw)}）：{exc.message}",
            hint="ERP 数据与领域模型不一致，先修数据或映射，重试无效",
            context={"label": label},
        ) from exc


def _to_datetime(value: Any, label: str) -> datetime:
    if isinstance(value, datetime):
        return value
    if isinstance(value, str):
        try:
            return datetime.fromisoformat(value)
        except ValueError as exc:
            raise InfrastructureError(
                f"{label} 不是合法时间：{value!r}",
                hint="期望 ISO 格式，如 2026-01-01 09:00:00",
            ) from exc
    raise InfrastructureError(f"{label} 类型非法：{type(value).__name__}，期望字符串时间")


def _to_date(value: Any, label: str) -> date | None:
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, str):
        try:
            return date.fromisoformat(value)
        except ValueError as exc:
            raise InfrastructureError(
                f"{label} 不是合法日期：{value!r}", hint="期望格式如 2026-01-10"
            ) from exc
    raise InfrastructureError(f"{label} 类型非法：{type(value).__name__}，期望日期字符串")


def _money_out(value: Decimal) -> str:
    """金额出站：用字符串保留精确小数，见模块 docstring。"""
    return f"{value:.2f}"


# ---------------------------------------------------------------- 入站：实体


def to_part(raw: Mapping[str, Any]) -> Part:
    with _as_infrastructure("零部件", raw):
        return Part(
            id=_field(raw, "id", "零部件"),
            part_code=_field(raw, "partCode", "零部件"),
            oem_number=_field(raw, "oemNumber", "零部件"),
            name=_field(raw, "name", "零部件"),
            brand=_field(raw, "brand", "零部件"),
            model=_field(raw, "model", "零部件"),
            applicable_models=tuple(_field(raw, "applicableModels", "零部件") or ()),
            specification=_field(raw, "specification", "零部件"),
            unit=_field(raw, "unit", "零部件"),
            purchase_price=_field(raw, "purchasePrice", "零部件"),
            suggested_retail_price=_field(raw, "suggestedRetailPrice", "零部件"),
            stock_warning_value=_field(raw, "stockWarningValue", "零部件"),
            supplier_id=_field(raw, "supplierId", "零部件"),
            category=PartCategory.from_erp(_field(raw, "category", "零部件")),
            warranty_period=_field(raw, "warrantyPeriod", "零部件"),
            description=raw.get("description") or "",
        )


def to_supplier(raw: Mapping[str, Any]) -> Supplier:
    with _as_infrastructure("供应商", raw):
        return Supplier(
            id=_field(raw, "id", "供应商"),
            name=_field(raw, "name", "供应商"),
            status=SupplierStatus.from_erp(_field(raw, "status", "供应商")),
            credit_rating=CreditRating.from_erp(_field(raw, "creditRating", "供应商")),
            contact_person=_field(raw, "contactPerson", "供应商"),
            phone=_field(raw, "phone", "供应商"),
            supply_capacity=_field(raw, "supplyCapacity", "供应商"),
            brand_level=BrandLevel.from_erp(_field(raw, "brandLevel", "供应商")),
            lead_time_days=_field(raw, "leadTimeDays", "供应商"),
        )


def to_inventory(raw: Mapping[str, Any]) -> Inventory:
    with _as_infrastructure("库存", raw):
        return Inventory(
            id=_field(raw, "id", "库存"),
            part_id=_field(raw, "partId", "库存"),
            part_name=_field(raw, "partName", "库存"),
            quantity=_field(raw, "quantity", "库存"),
            safe_stock=_field(raw, "safeStock", "库存"),
            warehouse_location=_field(raw, "warehouseLocation", "库存"),
            batch_no=_field(raw, "batchNo", "库存"),
        )


def _to_detail(raw: Mapping[str, Any]) -> OrderDetail:
    with _as_infrastructure("订单明细", raw):
        return OrderDetail(
            part_id=_field(raw, "partId", "订单明细"),
            quantity=_field(raw, "quantity", "订单明细"),
            unit_price=_field(raw, "unitPrice", "订单明细"),
        )


def to_order(raw: Mapping[str, Any]) -> PurchaseOrder:
    with _as_infrastructure("订单", raw):
        return PurchaseOrder(
            id=_field(raw, "id", "订单"),
            order_number=_field(raw, "orderNumber", "订单"),
            details=tuple(_to_detail(item) for item in _field(raw, "orderDetail", "订单") or ()),
            status=OrderStatus.from_erp(_field(raw, "status", "订单")),
            create_by=_field(raw, "createBy", "订单"),
            create_time=_to_datetime(_field(raw, "createTime", "订单"), "下单时间"),
            expected_arrival_date=_to_date(raw.get("expectedArrivalDate"), "预计到货日"),
        )


# ---------------------------------------------------------------- 入站：读模型


def to_order_line_view(raw: Mapping[str, Any]) -> OrderLineView:
    with _as_infrastructure("订单行", raw):
        return OrderLineView(
            order_id=_field(raw, "orderId", "订单行"),
            order_number=_field(raw, "orderNumber", "订单行"),
            part_id=_field(raw, "partId", "订单行"),
            part_name=_field(raw, "partName", "订单行"),
            quantity=_field(raw, "quantity", "订单行"),
            unit_price=_field(raw, "unitPrice", "订单行"),
            status=OrderStatus.from_erp(_field(raw, "status", "订单行")),
            create_time=_to_datetime(_field(raw, "createTime", "订单行"), "下单时间"),
        )


def to_order_statistics(raw: Mapping[str, Any]) -> OrderStatistics:
    with _as_infrastructure("订单统计", raw):
        rows = raw.get("byStatus") or ()
        breakdown = []
        for row in rows:
            if not isinstance(row, Mapping) or "status" not in row or "count" not in row:
                raise InfrastructureError(
                    f"ERP 返回的订单统计分组格式非法：{row!r}",
                    hint="期望 [{'status': 0, 'count': 3, 'amount': '300.00'}] 这样的结构",
                )
            # amount 可选：有的 ERP 只按状态给数量。缺了就当没有，不拿总数除一除编一个。
            breakdown.append((row["status"], row["count"], row.get("amount")))
        return OrderStatistics(
            total_orders=_field(raw, "totalOrders", "订单统计"),
            total_amount=_field(raw, "totalAmount", "订单统计"),
            by_status=tuple(breakdown),
        )


def to_overview(raw: Mapping[str, Any]) -> StockOverview:
    """ERP 的分类汇总 → 领域总览。字段名只在这里出现一次。"""
    with _as_infrastructure("库存总览", raw):
        return StockOverview(
            total_parts=_field(raw, "totalParts", "库存总览"),
            total_quantity=_field(raw, "totalQuantity", "库存总览"),
            below_safe=_field(raw, "belowSafe", "库存总览"),
            total_shortage=_field(raw, "totalShortage", "库存总览"),
            by_category=tuple(
                CategoryStock(
                    category=_field(item, "category", "库存总览"),
                    parts=_field(item, "parts", "库存总览"),
                    quantity=_field(item, "quantity", "库存总览"),
                    below_safe=_field(item, "belowSafe", "库存总览"),
                    shortage=_field(item, "shortage", "库存总览"),
                )
                for item in _field(raw, "byCategory", "库存总览") or ()
            ),
        )


def to_page(
    raw: Mapping[str, Any],
    mapper: Callable[[Mapping[str, Any]], T],
    query: PageQuery,
) -> Page[T]:
    """把 ERP 的分页信封翻成 Page。行数组字段名不同接口不统一，这里一次性收敛。"""
    rows: Any = None
    for key in _ROWS_KEYS:
        if key in raw:
            rows = raw[key]
            break
    if rows is None:
        raise InfrastructureError(
            f"ERP 分页响应缺少行数组字段（期望 {_ROWS_KEYS} 之一）",
            hint="检查 ERP 接口版本",
            context={"keys": sorted(raw)},
        )
    if not isinstance(rows, list):
        raise InfrastructureError(f"ERP 分页响应的行数组不是 list：{type(rows).__name__}")

    total = raw.get("total")
    if total is None:
        total = len(rows)
    raw_size = raw.get("size")
    raw_current = raw.get("current")
    return Page(
        items=tuple(mapper(row) for row in rows),
        total=total,
        current=int(raw_current) if raw_current not in (None, "") else query.current,
        size=int(raw_size) if raw_size not in (None, "", 0) else query.size,
    )


# ---------------------------------------------------------------- 出站：payload


def part_to_payload(part: Part | PartDraft) -> dict[str, Any]:
    return {
        "partCode": part.part_code,
        "oemNumber": part.oem_number,
        "name": part.name,
        "brand": part.brand,
        "model": part.model,
        "applicableModels": list(part.applicable_models),
        "specification": part.specification,
        "unit": part.unit,
        "purchasePrice": _money_out(part.purchase_price),
        "suggestedRetailPrice": _money_out(part.suggested_retail_price),
        "stockWarningValue": part.stock_warning_value,
        "supplierId": part.supplier_id,
        "category": str(part.category.value),
        "warrantyPeriod": part.warranty_period,
        "description": part.description,
    }


def supplier_to_payload(supplier: Supplier | SupplierDraft) -> dict[str, Any]:
    return {
        "name": supplier.name,
        "status": int(supplier.status),
        "creditRating": str(supplier.credit_rating.value),
        "contactPerson": supplier.contact_person,
        "phone": supplier.phone,
        "supplyCapacity": supplier.supply_capacity,
        "brandLevel": str(supplier.brand_level.value),
        "leadTimeDays": supplier.lead_time_days,
    }


def details_to_payload(details: tuple[OrderDetail, ...]) -> list[dict[str, Any]]:
    return [
        {
            "partId": detail.part_id,
            "quantity": detail.quantity,
            "unitPrice": _money_out(detail.unit_price),
        }
        for detail in details
    ]


def order_to_payload(order: PurchaseOrder | OrderDraft) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "orderNumber": order.order_number,
        "orderDetail": details_to_payload(order.details),
        "createBy": order.create_by,
    }
    if order.expected_arrival_date is not None:
        payload["expectedArrivalDate"] = order.expected_arrival_date.isoformat()
    return payload
