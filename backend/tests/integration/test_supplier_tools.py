"""供应商工具的行为测试。

重点不是「字段搬对了」，而是风险判断能不能原样传到模型手里：
信用 C 级、已停用、交期 45 天，这三种情况模型必须一眼看出来。
"""

from __future__ import annotations

from typing import Any


async def test_supplier_query_of_healthy_supplier(mcp: Any) -> None:
    data = await mcp.ok("supplier_query", id=1)

    assert data["name"] == "博世汽车部件"
    assert data["status"] == "合作中"
    assert data["creditRating"] == "A"
    assert data["isHighRisk"] is False
    assert data["needsConfirmation"] is False


async def test_supplier_query_marks_low_credit_as_risky(mcp: Any) -> None:
    """信用 C 级：能供得上，但下单前必须人工确认。"""
    data = await mcp.ok("supplier_query", id=4)

    assert data["creditRating"] == "C"
    assert data["isHighRisk"] is True
    assert data["needsConfirmation"] is True


async def test_supplier_query_marks_inactive_and_slow(mcp: Any) -> None:
    data = await mcp.ok("supplier_query", id=6)

    assert data["status"] == "已停用"
    assert data["statusCode"] == 0
    assert data["needsConfirmation"] is True
    assert data["isSlow"] is True  # 交期 45 天


async def test_supplier_query_unknown_id_teaches_the_next_step(mcp: Any) -> None:
    payload = await mcp.fail("supplier_query", id=9999)

    assert payload["error_type"] == "param"
    assert "supplier_search" in payload["hint"]


async def test_supplier_search_matches_by_keyword(mcp: Any) -> None:
    data = await mcp.ok("supplier_search", name="制动")

    assert data["total"] == 1
    assert data["records"][0]["name"] == "泰明顿制动"


async def test_supplier_search_empty_keyword_is_rejected(mcp: Any) -> None:
    assert (await mcp.fail("supplier_search", name=""))["error_type"] == "param"


async def test_supplier_page_reports_total(mcp: Any) -> None:
    data = await mcp.ok("supplier_page")

    assert data["total"] == 6
    assert len(data["records"]) == 6


async def test_supplier_create_returns_the_new_record(mcp: Any) -> None:
    created = await mcp.ok(
        "supplier_create",
        name="宁国中鼎密封",
        contact_person="周涛",
        phone="13900000007",
        supply_capacity="月供 6000 件",
        credit_rating="B",
        brand_level="品牌件",
        lead_time_days=10,
    )

    assert created["id"] > 6  # ERP 5206914d768465b0 ID
    assert created["status"] == "合作中"  # 新建默认合作中
    assert created["brandLevel"] == "品牌件"

    fetched = await mcp.ok("supplier_query", id=created["id"])
    assert fetched["name"] == "宁国中鼎密封"


async def test_supplier_create_rejects_bad_phone(mcp: Any) -> None:
    payload = await mcp.fail(
        "supplier_create",
        name="测试供应商",
        contact_person="周涛",
        phone="abc",  # 不是电话
        supply_capacity="月供 100 件",
        credit_rating="B",
        brand_level="品牌件",
        lead_time_days=10,
    )

    assert payload["error_type"] == "param"
    assert "联系电话" in payload["message"]


async def test_supplier_create_rejects_unknown_credit_rating(mcp: Any) -> None:
    payload = await mcp.fail(
        "supplier_create",
        name="测试供应商",
        contact_person="周涛",
        phone="13900000007",
        supply_capacity="月供 100 件",
        credit_rating="A+",  # 只有 A/B/C/D
        brand_level="品牌件",
        lead_time_days=10,
    )

    assert "信用评级" in payload["message"]


async def test_supplier_set_status_accepts_chinese_label(mcp: Any) -> None:
    """模型嘴里是「停用」，ERP 里是 0——这层翻译不该让模型自己猜。"""
    updated = await mcp.ok("supplier_set_status", id=1, status="已停用")

    assert updated["status"] == "已停用"
    assert updated["statusCode"] == 0
    assert updated["needsConfirmation"] is True


async def test_supplier_set_status_rejects_unknown_label(mcp: Any) -> None:
    payload = await mcp.fail("supplier_set_status", id=1, status="暂停一下")

    assert payload["error_type"] == "param"
    assert "已停用" in payload["message"]


async def test_supplier_tools_are_all_registered(mcp: Any) -> None:
    names = await mcp.tool_names()

    for expected in (
        "supplier_query",
        "supplier_search",
        "supplier_page",
        "supplier_create",
        "supplier_set_status",
    ):
        assert expected in names
