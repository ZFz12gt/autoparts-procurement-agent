"""两个「语义对齐」工具的集成测试。

跟契约测试分工不同：契约测试问「所有工具是不是长得一样」，这里问
「这两个工具在两种调用模式下给出的**数字**对不对」。走的是完整链路
（MCP → 工具 → 仓储 → 假 ERP），因为这两处修改都涉及「上游支不支持」的事实。
"""

from __future__ import annotations

from typing import Any

import pytest


@pytest.mark.parametrize(
    ("arguments", "case"),
    [
        ({}, "total"),
        ({"part_id": 1}, "single"),
    ],
)
async def test_inventory_check_has_two_modes(mcp: Any, arguments: dict, case: str) -> None:
    """无参 = 全库盘点总览；传 part_id = 单个零部件跨批次汇总。"""
    data = await mcp.ok("inventory_check", **arguments)

    if case == "total":
        assert data["total"] == len(data["records"]) == 20
        # 种子数据里 3 个批次低于安全库存，缺口 5 + 3 + 4
        assert data["belowSafe"] == 3
        assert data["totalShortage"] == 12
        assert all({"partId", "totalQuantity", "shortage"} <= set(row) for row in data["records"])
    else:
        assert data["partId"] == 1
        assert data["totalQuantity"] == 120
        assert data["safeStock"] == 50
        assert data["belowSafe"] is False
        assert data["shortage"] == 0


async def test_inventory_check_rejects_bad_part_id(mcp: Any) -> None:
    payload = await mcp.fail("inventory_check", part_id=0)

    assert payload["error_type"] == "param"


async def test_order_search_details_accepts_part_name(mcp: Any) -> None:
    """上游明细接口只认 partId，所以工具必须先把唯一命中的名称换成 ID。"""
    data = await mcp.ok("order_search_details", part_name="机油滤清器")

    assert data["total"] == 1
    assert data["records"][0]["partId"] == 1
    assert data["records"][0]["orderNumber"] == "PO20260101001"


async def test_order_search_details_refuses_ambiguous_part_name(mcp: Any) -> None:
    """命中多个件时不能随手挑一个：那会把「几个件的采购量」当成一个件的结论。"""
    payload = await mcp.fail("order_search_details", part_name="滤清器")

    assert payload["error_type"] == "param"
    assert "part_id" in payload["hint"]
    # 候选要带上真实 ID，模型才能改口
    assert "1=机油滤清器" in payload["hint"]


async def test_order_search_details_reports_unknown_part_name(mcp: Any) -> None:
    payload = await mcp.fail("order_search_details", part_name="不存在的零部件")

    assert payload["error_type"] == "business"
    assert "part_search" in payload["hint"]


async def test_order_search_details_rejects_both_part_id_and_name(mcp: Any) -> None:
    payload = await mcp.fail("order_search_details", part_id=1, part_name="机油滤清器")

    assert payload["error_type"] == "param"
    assert "只能给一个" in payload["message"]
    assert "part_id" in payload["hint"]
