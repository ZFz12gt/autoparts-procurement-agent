"""一次性巡检：MCP 24 个工具逐个打通（含失败路径），只动可回滚的数据。"""

import asyncio
import json

from fastmcp import Client

MCP = "http://127.0.0.1:9000/sse"
rows: list[tuple[str, str, str]] = []


def show(name: str, ok: bool, note: str) -> None:
    rows.append((name, "PASS" if ok else "FAIL", note))


async def call(c, tool, **kw):
    res = await c.call_tool(tool, kw)
    return json.loads(res.content[0].text)


async def main() -> None:
    async with Client(MCP) as c:
        # ---------- 只读：目录/供应商/库存/订单 ----------
        info = await call(c, "server_info")
        show("server_info", info["ok"], str(info.get("data"))[:60])

        page = await call(c, "part_page", current=1, size=5)
        items = page["data"]["records"]
        show(
            "part_page",
            page["ok"] and len(items) == 5,
            f"{len(items)} 条，共 {page['data']['total']}",
        )

        p = items[0]
        got = await call(c, "part_query", id=p["id"])
        show("part_query", got["ok"] and got["data"]["id"] == p["id"], got["data"]["name"])

        found = await call(c, "part_search", name="刹车")
        show("part_search", found["ok"], f"'刹车' 命中 {found['data']['total']}")

        bysup = await call(c, "part_by_supplier", supplier_id=p["supplierId"])
        show(
            "part_by_supplier",
            bysup["ok"],
            f"供应商 {p['supplierId']} 供 {bysup['data']['total']} 种",
        )

        sp = await call(c, "supplier_page", current=1, size=5)
        sid = sp["data"]["records"][0]["id"]
        show("supplier_page", sp["ok"], f"{sp['data']['total']} 家")

        sg = await call(c, "supplier_get", id=sid)
        show("supplier_get", sg["ok"], sg["data"]["name"])

        sq = await call(c, "supplier_query", name=sg["data"]["name"])
        show("supplier_query", sq["ok"] and sq["data"]["total"] >= 1, f"命中 {sq['data']['total']}")

        ip = await call(c, "inventory_page", current=1, size=5)
        iid = ip["data"]["records"][0]["id"]
        show("inventory_page", ip["ok"], f"{ip['data']['total']} 条库存")

        ig = await call(c, "inventory_get", id=iid)
        show("inventory_get", ig["ok"], f"qty={ig['data'].get('quantity')}")

        ic = await call(c, "inventory_check", part_id=p["id"])
        show("inventory_check", ic["ok"], f"安全库存={ic['data'].get('safeStock')}")

        warn = await call(c, "inventory_warning")
        show("inventory_warning", warn["ok"], f"低于安全库存 {warn['data']['total']} 条")

        op = await call(c, "order_page", current=1, size=5)
        oid = op["data"]["records"][0]["id"]
        show("order_page", op["ok"], f"{op['data']['total']} 张订单")

        og = await call(c, "order_get", id=oid)
        show("order_get", og["ok"], f"{og['data']['orderNumber']} / {len(og['data']['lines'])} 行")

        osd = await call(c, "order_search_details", part_id=p["id"])
        show(
            "order_search_details",
            osd["ok"],
            f"零部件 {p['id']} 命中 {osd['data']['total']} 行明细",
        )

        ambiguous = await call(c, "order_search_details", part_name="刹车")
        show(
            "order_search_details 名字歧义",
            ambiguous["ok"] is False and "part_id" in ambiguous.get("hint", ""),
            "报错带 part_id 提示",
        )

        ost = await call(c, "order_statistics")
        show("order_statistics", ost["ok"], str(ost["data"])[:70])

        # ---------- 写：入库 1 再出库 1，净变化为 0 ----------
        before = (await call(c, "inventory_get", id=iid))["data"]["quantity"]
        inbound = await call(c, "inventory_inbound", id=iid, quantity=1)
        mid = (await call(c, "inventory_get", id=iid))["data"]["quantity"]
        outbound = await call(c, "inventory_outbound", id=iid, quantity=1)
        after = (await call(c, "inventory_get", id=iid))["data"]["quantity"]
        show(
            "inventory_inbound/outbound",
            inbound["ok"] and outbound["ok"] and mid == before + 1 and after == before,
            f"{before} → {mid} → {after}",
        )

        # ---------- 失败路径：错误必须是信封，不是异常/500 ----------
        e1 = await call(c, "part_query", id=999_999_999)
        show("part_query 不存在", e1["ok"] is False and bool(e1.get("hint")), f"code={e1['code']}")

        e2 = await call(c, "inventory_outbound", id=iid, quantity=999_999)
        show("出库超量", e2["ok"] is False and bool(e2.get("hint")), f"code={e2['code']}")

        e3 = await call(c, "order_create", order_number="", lines=[], create_by="巡检")
        show(
            "order_create 空参数", e3["ok"] is False and bool(e3.get("hint")), f"code={e3['code']}"
        )

    width = max(len(r[0]) for r in rows) + 2
    for name, verdict, note in rows:
        print(f"{verdict}  {name:<{width}} {note}")
    failed = [r for r in rows if r[1] == "FAIL"]
    print(f"\n{len(rows) - len(failed)}/{len(rows)} 通过")


asyncio.run(main())
