"""订单工具的行为测试。

订单是唯一带写的核心对象，测的重点是「拦住错误的写」：非法流转、已审核后改明细、
同一单里重复的件、到货日早于下单日。这些不是靠叮嘱模型，而是靠工具让它做不到。
"""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any


def iso(days_from_today: int) -> str:
    return (date.today() + timedelta(days=days_from_today)).isoformat()


async def test_order_query_returns_lines_and_next_statuses(mcp: Any) -> None:
    data = await mcp.ok("order_query", id=1)

    assert data["orderNumber"] == "PO20260101001"
    assert data["status"] == "已审核"
    assert data["totalAmount"] == "255.00"
    assert data["lines"][0]["unitPrice"] == "25.50"
    assert data["lines"][0]["amount"] == "255.00"
    # 状态机能往哪走由工具给出，模型不该自己背流转表
    assert data["allowedNextStatuses"] == [{"statusCode": 2, "status": "已发货"}]


async def test_order_query_unknown_id_is_param_error(mcp: Any) -> None:
    payload = await mcp.fail("order_query", id=999)

    assert payload["error_type"] == "param"
    assert "order_page" in payload["hint"]


async def test_order_page_lists_all_orders(mcp: Any) -> None:
    data = await mcp.ok("order_page")

    assert data["total"] == 3
    assert {row["orderNumber"] for row in data["records"]} == {
        "PO20260101001",
        "PO20260101002",
        "PO20260101003",
    }


async def test_order_details_filters_by_part(mcp: Any) -> None:
    data = await mcp.ok("order_details", part_id=6)

    assert data["total"] == 1
    row = data["records"][0]
    assert row["partName"] == "前刹车片"
    assert row["quantity"] == 4
    assert row["amount"] == "672.00"


async def test_order_details_filters_by_status_label(mcp: Any) -> None:
    """模型说的是「待审核」，ERP 里是 0。"""
    data = await mcp.ok("order_details", status="待审核")

    assert data["total"] == 1
    assert data["records"][0]["orderNumber"] == "PO20260101003"


async def test_order_details_filters_by_date_range(mcp: Any) -> None:
    data = await mcp.ok("order_details", start="2026-01-06", end="2026-01-31")

    assert {row["orderNumber"] for row in data["records"]} == {"PO20260101003"}


async def test_order_details_rejects_bad_status_and_date(mcp: Any) -> None:
    assert (await mcp.fail("order_details", status="随便"))["error_type"] == "param"
    bad_date = await mcp.fail("order_details", start="2026/01/06")
    assert "YYYY-MM-DD" in bad_date["message"]


async def test_order_statistics_matches_seed(mcp: Any) -> None:
    data = await mcp.ok("order_statistics")

    assert data["totalOrders"] == 3
    assert data["totalAmount"] == "2119.00"
    assert data["averageAmount"] == "706.33"
    counts = {row["status"]: row["count"] for row in data["byStatus"]}
    assert counts == {"待审核": 1, "已审核": 1, "已发货": 0, "已收货": 1, "已完成": 0}


async def test_order_create_returns_pending_order(mcp: Any) -> None:
    created = await mcp.ok(
        "order_create",
        order_number="PO20260601001",
        lines=[
            {"part_id": 1, "quantity": 20, "unit_price": 25.5},
            {"part_id": 2, "quantity": 10, "unit_price": 38.0},
        ],
        create_by="采购员甲",
        expected_arrival_date=iso(7),
    )

    assert created["id"] > 3
    assert created["status"] == "待审核"
    assert created["itemCount"] == 2
    assert created["totalQuantity"] == 30
    # 总金额由明细推导，入参里根本没有 totalAmount 这个字段
    assert created["totalAmount"] == "890.00"
    assert created["allowedNextStatuses"] == [{"statusCode": 1, "status": "已审核"}]


async def test_order_create_rejects_duplicate_part_lines(mcp: Any) -> None:
    payload = await mcp.fail(
        "order_create",
        order_number="PO20260601002",
        lines=[
            {"part_id": 1, "quantity": 10, "unit_price": 25.5},
            {"part_id": 1, "quantity": 5, "unit_price": 26.0},
        ],
        create_by="采购员甲",
    )

    assert payload["error_type"] == "param"
    assert "partId=1" in payload["message"]


async def test_order_create_rejects_empty_lines(mcp: Any) -> None:
    payload = await mcp.fail(
        "order_create", order_number="PO20260601003", lines=[], create_by="采购员甲"
    )

    assert payload["error_type"] == "param"
    assert "明细" in payload["message"]


async def test_order_create_rejects_arrival_before_today(mcp: Any) -> None:
    """到货日早于下单日是典型的录入错误，领域不变量当场拦下。"""
    payload = await mcp.fail(
        "order_create",
        order_number="PO20260601004",
        lines=[{"part_id": 1, "quantity": 1, "unit_price": 25.5}],
        create_by="采购员甲",
        expected_arrival_date=iso(-1),
    )

    assert payload["error_type"] == "param"
    assert "早于下单日期" in payload["message"]


async def test_order_create_rejects_bad_order_number(mcp: Any) -> None:
    payload = await mcp.fail(
        "order_create",
        order_number="2026-06-01",
        lines=[{"part_id": 1, "quantity": 1, "unit_price": 25.5}],
        create_by="采购员甲",
    )

    assert "订单号" in payload["message"]


async def test_order_update_replaces_details_of_pending_order(mcp: Any) -> None:
    updated = await mcp.ok(
        "order_update", id=3, lines=[{"part_id": 11, "quantity": 25, "unit_price": 32.0}]
    )

    assert updated["totalQuantity"] == 25
    assert updated["totalAmount"] == "800.00"


async def test_order_update_refuses_approved_order(mcp: Any) -> None:
    """已审核后改数量，等于让审批结论失效——ERP 与领域都拒绝。"""
    payload = await mcp.fail(
        "order_update", id=1, lines=[{"part_id": 1, "quantity": 99, "unit_price": 25.5}]
    )

    assert payload["error_type"] == "business"


async def test_order_status_advances_one_step(mcp: Any) -> None:
    updated = await mcp.ok("order_set_status", id=3, status="已审核")

    assert updated["status"] == "已审核"
    assert updated["allowedNextStatuses"] == [{"statusCode": 2, "status": "已发货"}]


async def test_order_status_refuses_to_skip_steps(mcp: Any) -> None:
    """待审核直接到已完成：模型经常这么干，工具必须拒绝并给出允许的下一步。"""
    payload = await mcp.fail("order_set_status", id=3, status="已完成")

    assert payload["error_type"] == "business"
    assert "已审核" in payload["hint"]


async def test_order_status_rejects_unknown_order(mcp: Any) -> None:
    assert (await mcp.fail("order_set_status", id=999, status="已审核"))["error_type"] == "param"


async def test_order_tools_are_all_registered(mcp: Any) -> None:
    names = await mcp.tool_names()

    for expected in (
        "order_query",
        "order_page",
        "order_details",
        "order_statistics",
        "order_create",
        "order_update",
        "order_set_status",
    ):
        assert expected in names
