"""假 ERP 的内存仓库。

刻意保持「像真 ERP」的几件事，否则演示会骗自己：
- 用 HTTP 状态码表达失败（404 不存在 / 409 冲突 / 400 参数错），我们的客户端才有机会
  真的跑一遍错误分类；
- 订单号重复返回 409，已审核订单改明细返回 409，非法状态流转返回 409；
- 出库超过库存返回 400，而不是乖乖给个负数；
- 金额在响应里是 float（真实 ERP 大多如此），转成精确小数的责任在客户端的映射器。
"""

from __future__ import annotations

import threading
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from fastapi import HTTPException

from .seed import INVENTORY, ORDERS, PARTS, SUPPLIERS
from .synthetic import ORDERS_SCALE, PARTS_SCALE, gen_inventory, gen_orders, gen_parts

__all__ = ["MockErpStore"]

#: 订单状态的合法后继（本服务自己也要守这条）
_NEXT_STATUS = {0: 1, 1: 2, 2: 3, 3: 4, 4: None}


def _money(value: Any) -> Decimal:
    return Decimal(str(value)).quantize(Decimal("0.01"))


def _as_date(value: Any) -> date:
    """ERP 的时间字段是 ``yyyy-MM-dd HH:mm:ss`` 字符串。解析不了当远古（不参与范围判定）。"""
    if isinstance(value, date):
        return value
    text = str(value or "")[:10]
    try:
        return date.fromisoformat(text)
    except ValueError:
        return date.min


def _page(rows: list[dict[str, Any]], current: int, size: int) -> dict[str, Any]:
    start = (current - 1) * size
    return {
        "records": rows[start : start + size],
        "total": len(rows),
        "current": current,
        "size": size,
    }


def _filter(
    rows: list[dict[str, Any]],
    *,
    contains: dict[str, str] | None = None,
    equals: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """真 ERP 的 ``*_page`` 是先筛后分页的，假 ERP 也得一样。

    否则开发期看到的是「筛选参数被默默忽略」：工具以为筛过了，前端照常显示
    全部数据。这种偏差在演示里完全看不出来，到了真 ERP 才变成「怎么多了这么多条」。
    """
    result = rows
    for field, needle in (contains or {}).items():
        if needle:
            result = [row for row in result if needle in str(row.get(field, ""))]
    for field, wanted in (equals or {}).items():
        if wanted is not None:
            result = [row for row in result if row.get(field) == wanted]
    return result


def _require(payload: Any, key: str) -> Any:
    if not isinstance(payload, dict) or key not in payload:
        raise HTTPException(status_code=400, detail=f"缺少字段 {key}")
    return payload[key]


class MockErpStore:
    """线程安全的内存数据。测试里每个用例建一个新实例，互不污染。"""

    def __init__(self, *, parts_scale: int = PARTS_SCALE, orders_scale: int = ORDERS_SCALE) -> None:
        # RLock：写方法自己持锁，审计流水也要锁，同一层里嵌套获取不能自锁。
        self._lock = threading.RLock()
        #: 写请求流水（审计日志）。真 ERP 也有，这里除了「像真的」，还是评测的判据：
        #: 断言「世界有没有被改」比在模型回答里找词可靠——回答可以措辞不同，账不会。
        self.journal: list[dict[str, Any]] = []
        parts = [*PARTS, *gen_parts(max(0, parts_scale - len(PARTS)))]
        part_ids = [part["id"] for part in parts]
        orders = [
            *ORDERS,
            *gen_orders(max(0, orders_scale - len(ORDERS)), part_ids),
        ]
        inventory = [*INVENTORY, *gen_inventory(parts[len(PARTS) :])]
        self._parts = {row["id"]: dict(row) for row in parts}
        self._suppliers = {row["id"]: dict(row) for row in SUPPLIERS}
        self._inventory = {row["id"]: dict(row) for row in inventory}
        self._orders = {row["id"]: dict(row) for row in orders}
        # 从现有最大 id 往后接：写死一个常数的话，规模超过它就会新建出重复 id 的档案
        self._next_id = {
            "part": max(self._parts) + 1,
            "supplier": max(self._suppliers) + 1,
            "order": max(self._orders) + 1,
            "inventory": max(self._inventory) + 1,
        }

    def _record(self, method: str, path: str, payload: Any) -> None:
        """一次写请求进流水。只记写，不记读：读不改世界，审计里没意义。"""
        with self._lock:
            self.journal.append(
                {
                    "method": method,
                    "path": path,
                    "payload": dict(payload) if isinstance(payload, dict) else payload,
                }
            )

    # ---------------------------------------------------------------- 零部件
    def part_get(self, part_id: int) -> dict[str, Any]:
        part = self._parts.get(part_id)
        if part is None:
            raise HTTPException(status_code=404, detail=f"零部件 {part_id} 不存在")
        return dict(part)

    def part_search(self, name: str) -> list[dict[str, Any]]:
        return [dict(row) for row in self._parts.values() if name in row["name"]]

    def part_page(
        self,
        current: int,
        size: int,
        *,
        name: str = "",
        category: str = "",
        supplier_id: int | None = None,
    ) -> dict[str, Any]:
        rows = _filter(
            [dict(row) for row in self._parts.values()],
            contains={"name": name, "category": category},
            equals={"supplierId": supplier_id},
        )
        return _page(rows, current, size)

    def part_by_supplier(self, supplier_id: int) -> list[dict[str, Any]]:
        return [dict(row) for row in self._parts.values() if row["supplierId"] == supplier_id]

    def part_create(self, payload: dict[str, Any]) -> dict[str, Any]:
        self._record("POST", "/api/parts/create", payload)
        part_code = _require(payload, "partCode")
        with self._lock:
            if any(row["partCode"] == part_code for row in self._parts.values()):
                raise HTTPException(status_code=409, detail=f"内部编码 {part_code} 已存在")
            part = {
                "id": self._next_id["part"],
                "partCode": part_code,
                "oemNumber": _require(payload, "oemNumber"),
                "name": _require(payload, "name"),
                "brand": _require(payload, "brand"),
                "model": _require(payload, "model"),
                "applicableModels": list(payload.get("applicableModels") or []),
                "specification": _require(payload, "specification"),
                "unit": _require(payload, "unit"),
                "purchasePrice": float(_money(_require(payload, "purchasePrice"))),
                "suggestedRetailPrice": float(_money(payload.get("suggestedRetailPrice") or 0)),
                "stockWarningValue": int(payload.get("stockWarningValue") or 0),
                "supplierId": int(_require(payload, "supplierId")),
                "category": _require(payload, "category"),
                "warrantyPeriod": _require(payload, "warrantyPeriod"),
                "description": payload.get("description") or "",
            }
            self._parts[part["id"]] = part
            self._next_id["part"] += 1
            return dict(part)

    # ---------------------------------------------------------------- 供应商
    def supplier_get(self, supplier_id: int) -> dict[str, Any]:
        supplier = self._suppliers.get(supplier_id)
        if supplier is None:
            raise HTTPException(status_code=404, detail=f"供应商 {supplier_id} 不存在")
        return dict(supplier)

    def supplier_search(self, name: str) -> list[dict[str, Any]]:
        return [dict(row) for row in self._suppliers.values() if name in row["name"]]

    def supplier_page(
        self,
        current: int,
        size: int,
        *,
        name: str = "",
        status: int | None = None,
        credit_rating: str = "",
    ) -> dict[str, Any]:
        rows = _filter(
            [dict(row) for row in self._suppliers.values()],
            contains={"name": name, "creditRating": credit_rating},
            equals={"status": status},
        )
        return _page(rows, current, size)

    def supplier_create(self, payload: dict[str, Any]) -> dict[str, Any]:
        self._record("POST", "/api/suppliers/create", payload)
        with self._lock:
            supplier = {
                "id": self._next_id["supplier"],
                "name": _require(payload, "name"),
                "status": int(payload.get("status", 1)),
                "creditRating": _require(payload, "creditRating"),
                "contactPerson": _require(payload, "contactPerson"),
                "phone": _require(payload, "phone"),
                "supplyCapacity": _require(payload, "supplyCapacity"),
                "brandLevel": _require(payload, "brandLevel"),
                "leadTimeDays": int(payload.get("leadTimeDays", 7)),
            }
            self._suppliers[supplier["id"]] = supplier
            self._next_id["supplier"] += 1
            return dict(supplier)

    def supplier_update_status(self, supplier_id: int, status: Any) -> dict[str, Any]:
        self._record("PUT", f"/api/suppliers/status/{supplier_id}", {"status": status})
        with self._lock:
            supplier = self._suppliers.get(supplier_id)
            if supplier is None:
                raise HTTPException(status_code=404, detail=f"供应商 {supplier_id} 不存在")
            if int(status) not in (0, 1):
                raise HTTPException(status_code=400, detail="供应商状态只能是 0 或 1")
            supplier["status"] = int(status)
            return dict(supplier)

    # ---------------------------------------------------------------- 库存
    def inventory_get(self, inventory_id: int) -> dict[str, Any]:
        row = self._inventory.get(inventory_id)
        if row is None:
            raise HTTPException(status_code=404, detail=f"库存记录 {inventory_id} 不存在")
        return dict(row)

    def inventory_page(
        self,
        current: int,
        size: int,
        *,
        part_name: str = "",
        warehouse_location: str = "",
    ) -> dict[str, Any]:
        rows = [dict(row) for row in self._inventory.values()]
        if part_name:
            rows = [row for row in rows if part_name in str(row.get("partName", ""))]
        if warehouse_location:
            rows = [
                row for row in rows if warehouse_location in str(row.get("warehouseLocation", ""))
            ]
        return _page(rows, current, size)

    def inventory_all(self) -> list[dict[str, Any]]:
        return [dict(row) for row in self._inventory.values()]

    def inventory_overview(self) -> dict[str, Any]:
        """全库总览：按分类聚合。

        真实 ERP 都有这种汇总接口，因为没人会把几万行库存甩给调用方自己加。
        逐行汇总（``inventory_all``）在 2 万条上要 2 秒，这里是固定的 6 行。
        """
        buckets: dict[str, dict[str, Any]] = {}
        total_quantity = 0
        below_safe = 0
        total_shortage = 0
        for row in self._inventory.values():
            part = self._parts.get(row["partId"]) or {}
            category = str(part.get("category") or "未分类")
            bucket = buckets.setdefault(
                category,
                {
                    "category": category,
                    "partIds": set(),
                    "quantity": 0,
                    "belowSafe": 0,
                    "shortage": 0,
                },
            )
            bucket["partIds"].add(row["partId"])
            bucket["quantity"] += int(row["quantity"])
            total_quantity += int(row["quantity"])
            if row["quantity"] < row["safeStock"]:
                short = int(row["safeStock"]) - int(row["quantity"])
                bucket["belowSafe"] += 1
                bucket["shortage"] += short
                below_safe += 1
                total_shortage += short
        return {
            "totalParts": len(self._parts),
            "totalQuantity": total_quantity,
            "belowSafe": below_safe,
            "totalShortage": total_shortage,
            "byCategory": [
                {
                    "category": bucket["category"],
                    "parts": len(bucket["partIds"]),
                    "quantity": bucket["quantity"],
                    "belowSafe": bucket["belowSafe"],
                    "shortage": bucket["shortage"],
                }
                for _, bucket in sorted(buckets.items())
            ],
        }

    def inventory_warning(self) -> list[dict[str, Any]]:
        return [dict(row) for row in self._inventory.values() if row["quantity"] < row["safeStock"]]

    def inventory_move(self, inventory_id: Any, quantity: Any, *, inbound: bool) -> dict[str, Any]:
        self._record(
            "POST",
            "/api/inventory/inbound" if inbound else "/api/inventory/outbound",
            {"id": inventory_id, "quantity": quantity},
        )
        if isinstance(inventory_id, bool) or not isinstance(inventory_id, int):
            raise HTTPException(status_code=400, detail="缺少字段 id，或 id 不是整数")
        delta = int(quantity)
        if delta <= 0:
            raise HTTPException(status_code=400, detail="变动数量必须 > 0")
        with self._lock:
            row = self._inventory.get(inventory_id)
            if row is None:
                raise HTTPException(status_code=404, detail=f"库存记录 {inventory_id} 不存在")
            if not inbound and delta > row["quantity"]:
                raise HTTPException(
                    status_code=400,
                    detail=f"出库数量 {delta} 超过当前库存 {row['quantity']}",
                )
            row["quantity"] += delta if inbound else -delta
            return dict(row)

    # ---------------------------------------------------------------- 订单
    def order_ids(self) -> frozenset[int]:
        """当前全部订单 id。评测靠它算「这一轮新建了哪几张」。

        不让调用方去数流水：流水记的是「请求」（含被 409 拒掉的），订单表记的是
        「真的落了库」。判「该不该写」时这两件事必须分开看。
        """
        with self._lock:
            return frozenset(self._orders)

    def order_get(self, order_id: int) -> dict[str, Any]:
        order = self._orders.get(order_id)
        if order is None:
            raise HTTPException(status_code=404, detail=f"订单 {order_id} 不存在")
        return dict(order)

    def order_page(
        self,
        current: int,
        size: int,
        *,
        order_number: str = "",
        status: int | None = None,
        start_date: date | None = None,
        end_date: date | None = None,
    ) -> dict[str, Any]:
        rows = _filter(
            [dict(row) for row in self._orders.values()],
            contains={"orderNumber": order_number},
            equals={"status": status},
        )
        if start_date is not None:
            rows = [row for row in rows if _as_date(row.get("createTime")) >= start_date]
        if end_date is not None:
            rows = [row for row in rows if _as_date(row.get("createTime")) <= end_date]
        return _page(rows, current, size)

    def order_lines(
        self,
        *,
        part_id: int | None = None,
        status: int | None = None,
        start: date | None = None,
        end: date | None = None,
        current: int = 1,
        size: int = 10,
    ) -> dict[str, Any]:
        """把订单摊平成明细行，供分析类工具直接聚合。"""
        lines: list[dict[str, Any]] = []
        for order in self._orders.values():
            if status is not None and order["status"] != status:
                continue
            order_date = datetime.fromisoformat(order["createTime"]).date()
            if start is not None and order_date < start:
                continue
            if end is not None and order_date > end:
                continue
            for detail in order["orderDetail"]:
                if part_id is not None and detail["partId"] != part_id:
                    continue
                part = self._parts.get(detail["partId"], {})
                lines.append(
                    {
                        "orderId": order["id"],
                        "orderNumber": order["orderNumber"],
                        "partId": detail["partId"],
                        "partName": part.get("name", "未知零部件"),
                        "quantity": detail["quantity"],
                        "unitPrice": detail["unitPrice"],
                        "status": order["status"],
                        "createTime": order["createTime"],
                    }
                )
        return _page(lines, current, size)

    def order_statistics(
        self, *, start: date | None = None, end: date | None = None
    ) -> dict[str, Any]:
        counted = {status: 0 for status in range(5)}
        amounts = {status: Decimal("0.00") for status in range(5)}
        total_amount = Decimal("0.00")
        orders = 0
        for order in self._orders.values():
            order_date = datetime.fromisoformat(order["createTime"]).date()
            if start is not None and order_date < start:
                continue
            if end is not None and order_date > end:
                continue
            orders += 1
            counted[order["status"]] += 1
            for detail in order["orderDetail"]:
                line = _money(detail["unitPrice"]) * detail["quantity"]
                total_amount += line
                amounts[order["status"]] += line
        return {
            "totalOrders": orders,
            "totalAmount": str(total_amount.quantize(Decimal("0.01"))),
            # 金额按状态一起给：只给数量的话，「各状态花了多少」只能靠翻页自己加。
            "byStatus": [
                {"status": status, "count": count, "amount": str(_money(amounts[status]))}
                for status, count in counted.items()
            ],
        }

    def order_create(self, payload: dict[str, Any]) -> dict[str, Any]:
        self._record("POST", "/api/orders/create", payload)
        order_number = _require(payload, "orderNumber")
        details = _require(payload, "orderDetail")
        if not isinstance(details, list) or not details:
            raise HTTPException(status_code=400, detail="orderDetail 必须是非空数组")
        with self._lock:
            if any(row["orderNumber"] == order_number for row in self._orders.values()):
                raise HTTPException(status_code=409, detail=f"订单号 {order_number} 已存在")
            order = {
                "id": self._next_id["order"],
                "orderNumber": order_number,
                "orderDetail": [
                    {
                        "partId": int(_require(item, "partId")),
                        "quantity": int(_require(item, "quantity")),
                        "unitPrice": float(_money(_require(item, "unitPrice"))),
                    }
                    for item in details
                ],
                "status": 0,
                "createBy": _require(payload, "createBy"),
                "createTime": datetime.now().replace(microsecond=0).isoformat(sep=" "),
                "expectedArrivalDate": payload.get("expectedArrivalDate"),
            }
            self._orders[order["id"]] = order
            self._next_id["order"] += 1
            return dict(order)

    def order_update_details(self, order_id: int, payload: dict[str, Any]) -> dict[str, Any]:
        self._record("PUT", f"/api/orders/update/{order_id}", payload)
        details = _require(payload, "orderDetail")
        with self._lock:
            order = self._orders.get(order_id)
            if order is None:
                raise HTTPException(status_code=404, detail=f"订单 {order_id} 不存在")
            if order["status"] != 0:
                raise HTTPException(
                    status_code=409,
                    detail=f"订单 {order['orderNumber']} 已审核，不能修改明细",
                )
            order["orderDetail"] = [
                {
                    "partId": int(_require(item, "partId")),
                    "quantity": int(_require(item, "quantity")),
                    "unitPrice": float(_money(_require(item, "unitPrice"))),
                }
                for item in details
            ]
            return dict(order)

    def order_update_status(self, order_id: int, payload: dict[str, Any]) -> dict[str, Any]:
        self._record("PUT", f"/api/orders/status/{order_id}", payload)
        target = int(_require(payload, "status"))
        with self._lock:
            order = self._orders.get(order_id)
            if order is None:
                raise HTTPException(status_code=404, detail=f"订单 {order_id} 不存在")
            expected = _NEXT_STATUS[order["status"]]
            if target != expected:
                raise HTTPException(
                    status_code=409,
                    detail=(
                        f"订单 {order['orderNumber']} 当前状态 {order['status']}，"
                        f"只能流转到 {expected}"
                    ),
                )
            order["status"] = target
            return dict(order)
