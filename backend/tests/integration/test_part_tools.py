"""零部件工具的行为测试（走真实链路，只替换网络与存储）。

每个用例都对应模型会用错的一种方式：猜 ID、拿 name 当 ID、想一次拿完、往不存在
的供应商上挂新件。工具的价值不是「能查到」，而是**查不到时把模型带回正确路径**。
"""

from __future__ import annotations

from typing import Any

import pytest


async def test_part_query_returns_full_view(mcp: Any) -> None:
    data = await mcp.ok("part_query", id=1)

    assert data["partCode"] == "AP-1001"
    assert data["name"] == "机油滤清器"
    # 金额是两位小数字符串：float 在采购单里会掉分
    assert data["purchasePrice"] == "25.50"
    # 派生值直接给模型算好的结论，别让它自己做除法
    assert data["grossMarginRate"] == "56.0"
    assert data["applicableModels"]

async def test_part_query_unknown_id_teaches_the_next_step(mcp: Any) -> None:
    payload = await mcp.fail("part_query", id=9999)

    assert payload["error_type"] == "param"
    assert "part_search" in payload["hint"]

@pytest.mark.parametrize("bad_id", [0, -1])
async def test_part_query_rejects_bad_id(mcp: Any, bad_id: int) -> None:
    payload = await mcp.fail("part_query", id=bad_id)

    assert payload["error_type"] == "param"
    assert "id" in payload["message"]


# 说明：``id=true`` 到不了这一层——MCP 的参数 schema 是 integer，协议层已经把它
# 归一成 1 了。领域侧的布尔拦截靠单元测试覆盖（直接构造 Part/PageQuery）。

async def test_part_search_matches_by_keyword(mcp: Any) -> None:
    data = await mcp.ok("part_search", name="滤清器")

    names = [row["name"] for row in data["records"]]
    assert "机油滤清器" in names
    assert data["total"] == len(data["records"])

async def test_part_search_with_empty_keyword_is_a_param_error(mcp: Any) -> None:
    assert (await mcp.fail("part_search", name="   "))["error_type"] == "param"

async def test_part_page_reports_total_for_paging(mcp: Any) -> None:
    data = await mcp.ok("part_page")

    assert len(data["records"]) == 10
    assert data["total"] == 20
    assert data["pages"] == 2
    assert data["current"] == 1

async def test_part_page_second_page_has_no_overlap(mcp: Any) -> None:
    first = await mcp.ok("part_page", current=1, size=10)
    second = await mcp.ok("part_page", current=2, size=10)

    first_ids = {row["id"] for row in first["records"]}
    second_ids = {row["id"] for row in second["records"]}
    assert first_ids & second_ids == set()
    assert len(first_ids | second_ids) == 20

async def test_part_page_refuses_oversized_page(mcp: Any) -> None:
    payload = await mcp.fail("part_page", size=100)

    assert payload["error_type"] == "param"
    assert "50" in payload["message"]

async def test_part_by_supplier_lists_only_that_supplier(mcp: Any) -> None:
    data = await mcp.ok("part_by_supplier", supplier_id=2)

    assert data["total"] >= 1
    assert {row["supplierId"] for row in data["records"]} == {2}

async def test_part_by_supplier_rejects_unknown_supplier(mcp: Any) -> None:
    """ERP 对「供应商不存在」和「没有关联件」都返回空数组，工具必须替模型区分开。"""
    payload = await mcp.fail("part_by_supplier", supplier_id=9999)

    assert payload["error_type"] == "param"
    assert "supplier_search" in payload["hint"]

async def test_part_create_round_trip(mcp: Any) -> None:
    created = await mcp.ok(
        "part_create",
        part_code="AP-9001",
        oem_number="8W0698151D",
        name="前刹车盘",
        brand="布雷博",
        model="09.A417.11",
        applicable_models=["奥迪A4L 2.0T 2017-2022"],
        specification="通风盘/前轮",
        unit="套",
        purchase_price=420.5,
        suggested_retail_price=760.0,
        stock_warning_value=10,
        supplier_id=4,
        category="制动系统",
        warranty_period="12个月/2万公里",
    )

    assert created["id"] > 20  # ERP 分配的新 ID
    assert created["purchasePrice"] == "420.50"
    assert created["category"] == "制动系统"

    fetched = await mcp.ok("part_query", id=created["id"])
    assert fetched["partCode"] == "AP-9001"

async def test_part_create_rejects_invalid_fields_with_hint(mcp: Any) -> None:
    payload = await mcp.fail(
        "part_create",
        part_code="AP-9002",
        oem_number="8W0698151D",
        name="前刹车盘",
        brand="布雷博",
        model="09.A417.11",
        applicable_models=["奥迪A4L 2.0T"],
        specification="通风盘/前轮",
        unit="套",
        purchase_price=0,  # 采购价不能为 0
        suggested_retail_price=760.0,
        stock_warning_value=10,
        supplier_id=4,
        category="制动系统",
        warranty_period="12个月/2万公里",
    )

    assert payload["error_type"] == "param"
    assert "采购价" in payload["message"]

async def test_part_create_requires_applicable_models(mcp: Any) -> None:
    """漏车型是最常见的录入错误：采购无法确认装车范围，必须当场拒。"""
    payload = await mcp.fail(
        "part_create",
        part_code="AP-9003",
        oem_number="8W0698151D",
        name="前刹车盘",
        brand="布雷博",
        model="09.A417.11",
        applicable_models=[],
        specification="通风盘/前轮",
        unit="套",
        purchase_price=420.5,
        suggested_retail_price=760.0,
        stock_warning_value=10,
        supplier_id=4,
        category="制动系统",
        warranty_period="12个月/2万公里",
    )

    assert "适用车型" in payload["message"]

async def test_part_tools_are_all_registered(mcp: Any) -> None:
    names = await mcp.tool_names()

    for expected in (
        "part_query",
        "part_search",
        "part_page",
        "part_by_supplier",
        "part_create",
    ):
        assert expected in names
