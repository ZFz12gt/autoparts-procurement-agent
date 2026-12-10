"""库存工具的行为测试。

库存判断最贵的一类错是「只看一个批次就下结论」：同一零部件可能分散在多个批次，
单条记录有货不等于总量够用。所以这里连着测三件事：单条查询、跨批次汇总、预警排序。
"""

from __future__ import annotations

from typing import Any


async def test_inventory_query_returns_snapshot(mcp: Any) -> None:
    data = await mcp.ok("inventory_query", id=1)

    assert data["partName"] == "机油滤清器"
    assert data["quantity"] == 120
    assert data["safeStock"] == 50
    assert data["belowSafe"] is False
    assert data["shortage"] == 0
    assert data["warehouseLocation"] == "A-01-03"
    assert data["batchNo"] == "B20260315-01"


async def test_inventory_query_marks_shortage(mcp: Any) -> None:
    data = await mcp.ok("inventory_query", id=9)

    assert data["belowSafe"] is True
    assert data["shortage"] == 5  # 3 件 vs 安全库存 8


async def test_inventory_query_explains_the_id_confusion(mcp: Any) -> None:
    """「库存 ID」和「零部件 ID」在演示数据里恰好都是 1..20，模型极容易混。"""
    payload = await mcp.fail("inventory_query", id=999)

    assert payload["error_type"] == "param"
    assert "库存 ID 不是零部件 ID" in payload["hint"]


async def test_inventory_page_reports_total(mcp: Any) -> None:
    data = await mcp.ok("inventory_page")

    assert data["total"] == 20
    assert len(data["records"]) == 10


async def test_inventory_check_aggregates_by_part(mcp: Any) -> None:
    data = await mcp.ok("inventory_check", part_id=9)

    assert data["partName"] == "刹车总泵"
    assert data["totalQuantity"] == 3
    assert data["safeStock"] == 8
    assert data["belowSafe"] is True
    assert data["shortage"] == 5
    assert data["batchCount"] == 1
    assert data["batches"][0]["batchNo"] == "B20260215-01"


async def test_inventory_check_unknown_part_is_a_param_error(mcp: Any) -> None:
    payload = await mcp.fail("inventory_check", part_id=999)

    assert payload["error_type"] == "param"
    assert "part_search" in payload["hint"]


async def test_inventory_warning_lists_shortages_sorted(mcp: Any) -> None:
    data = await mcp.ok("inventory_warning")

    assert data["total"] == 3  # 种子数据里正好 3 条低库存
    shortages = [row["shortage"] for row in data["records"]]
    assert shortages == sorted(shortages, reverse=True)
    assert data["totalShortage"] == 12
    assert {row["partId"] for row in data["records"]} == {9, 16, 20}


async def test_inventory_inbound_increases_quantity(mcp: Any) -> None:
    updated = await mcp.ok("inventory_inbound", id=9, quantity=10)

    assert updated["quantity"] == 13
    assert updated["belowSafe"] is False  # 13 >= 8


async def test_inventory_inbound_rejects_zero(mcp: Any) -> None:
    payload = await mcp.fail("inventory_inbound", id=9, quantity=0)

    assert payload["error_type"] == "param"
    assert "入库数量" in payload["message"]


async def test_inventory_outbound_decreases_quantity(mcp: Any) -> None:
    updated = await mcp.ok("inventory_outbound", id=1, quantity=20)

    assert updated["quantity"] == 100


async def test_inventory_outbound_refuses_to_go_negative(mcp: Any) -> None:
    """负库存等于账实不符；ERP 拒绝，工具要把拒绝说清楚而不是报系统错误。"""
    payload = await mcp.fail("inventory_outbound", id=9, quantity=100)

    assert payload["error_type"] == "param"
    assert payload["hint"]


async def test_inventory_tools_are_all_registered(mcp: Any) -> None:
    names = await mcp.tool_names()

    for expected in (
        "inventory_query",
        "inventory_page",
        "inventory_check",
        "inventory_warning",
        "inventory_inbound",
        "inventory_outbound",
    ):
        assert expected in names
