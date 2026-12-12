"""假 ERP 的库存筛选要读真字段名。

真实事故：过滤读 ``row["partDetail"]["name"]``，而库存行里的字段叫 ``partName``，
`inventory_page(part_name="机油滤清器")` 永远返回 0 条；模型据此回答「仓库里没有」，
而种子数据里有 120 件。
"""

from __future__ import annotations

from autoparts.infrastructure.mock_erp.store import MockErpStore


def test_inventory_page_filters_by_part_name() -> None:
    store = MockErpStore()

    page = store.inventory_page(1, 10, part_name="机油滤清器")

    records = page["records"]
    assert records, "按名称查询不该返回空"
    assert all("机油滤清器" in row["partName"] for row in records)
    assert sum(row["quantity"] for row in records) == 120


def test_inventory_page_keeps_other_filters() -> None:
    store = MockErpStore()

    page = store.inventory_page(1, 10, warehouse_location="A-01")

    assert page["records"]
    assert all(row["warehouseLocation"].startswith("A-01") for row in page["records"])
