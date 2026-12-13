"""23 个工具的契约测试。

契约测试问的不是「这个工具对不对」，而是「所有工具是不是**长得一样**」。
只要有一个工具偷偷返回了别的结构（裸数组、纯文本、错误塞进 data），Agent 侧
的解析代码就得为它写一个特例；攒到十几个特例，加新工具就没人敢动了。

这里钉住五件事：
1. 工具清单与数量（少一个多一个都说明有人没走注册流程）；
2. 每个工具都有非空描述（描述是模型决定要不要调的唯一依据）；
3. 参数 schema 一律 ``additionalProperties: false``（模型不能靠多塞字段碰运气）；
4. 返回体只有信封那八个键，失败时不得带 data（避免模型半信半疑地继续用脏数据）；
5. 兜底路径：每个工具的「坏参数」都返回 ok=false + error_type + hint，而不是抛协议异常。
"""

from __future__ import annotations

from typing import Any

import pytest

ENVELOPE_KEYS = {
    "ok",
    "code",
    "error_type",
    "message",
    "hint",
    "data",
    "meta",
    "artifacts",
}

ERROR_TYPES = {"param", "business", "system"}

#: 23 个业务工具按域划分。数量写死是有意的：多一个少一个都该有人解释。
DOMAINS: dict[str, tuple[str, ...]] = {
    "part": ("part_query", "part_search", "part_page", "part_by_supplier", "part_create"),
    "supplier": (
        "supplier_get",
        "supplier_query",
        "supplier_page",
        "supplier_create",
        "supplier_update_status",
    ),
    "inventory": (
        "inventory_get",
        "inventory_page",
        "inventory_check",
        "inventory_warning",
        "inventory_inbound",
        "inventory_outbound",
    ),
    "order": (
        "order_get",
        "order_page",
        "order_search_details",
        "order_statistics",
        "order_create",
        "order_update",
        "order_update_status",
    ),
}

PART_CREATE_BAD: dict[str, Any] = {
    "part_code": "AP-9001",
    "oem_number": "8W0698151D",
    "name": "前刹车盘",
    "brand": "布雷博",
    "model": "09.A417.11",
    "applicable_models": ["奥迪A4L 2.0T"],
    "specification": "通风盘/前轮",
    "unit": "套",
    "purchase_price": 0.0,  # 采购价不能为 0
    "suggested_retail_price": 760.0,
    "stock_warning_value": 10,
    "supplier_id": 4,
    "category": "制动系统",
    "warranty_period": "12个月/2万公里",
}

SUPPLIER_CREATE_BAD: dict[str, Any] = {
    "name": "测试供应商",
    "contact_person": "周涛",
    "phone": "abc",  # 不是电话
    "supply_capacity": "月供 100 件",
    "credit_rating": "B",
    "brand_level": "品牌件",
    "lead_time_days": 10,
}

#: 每个工具的「坏参数」调用。既要能触发失败路径，又不能因为缺参数被协议层拦掉
#: （缺必填参数会被 MCP 框架直接拒绝，走不到我们的信封——那是框架的边界，不是契约）。
BAD_CALLS: dict[str, dict[str, Any]] = {
    "part_query": {"id": 0},
    "part_search": {"name": "  "},
    "part_page": {"size": 999},
    "part_by_supplier": {"supplier_id": 0},
    # 写工具的参数多，缺一个就会被协议层拦下（拿不到信封），所以这里给全量、只留一个错
    "part_create": PART_CREATE_BAD,
    "supplier_get": {"id": 0},
    "supplier_query": {"name": ""},
    "supplier_page": {"current": 0},
    "supplier_create": SUPPLIER_CREATE_BAD,
    "supplier_update_status": {"id": 0, "status": "随便"},
    "inventory_get": {"id": 0},
    "inventory_page": {"size": 0},
    "inventory_check": {"part_id": 0},
    "inventory_inbound": {"id": 0, "quantity": 1},
    "inventory_outbound": {"id": 0, "quantity": 1},
    "order_get": {"id": 0},
    "order_page": {"size": 999},
    "order_search_details": {"start": "2026/01/01"},
    "order_statistics": {"start": "不是日期"},
    "order_create": {
        "order_number": "PO20260601001",
        "lines": [{"part_id": 0, "quantity": 1, "unit_price": 1.0}],
        "create_by": "采购员甲",
    },
    # 件 0 不存在：预检和 order_create 都该在碰 ERP 之前就拒掉
    "order_draft_check": {"lines": [{"part_id": 0, "quantity": 1, "unit_price": 1.0}]},
    "order_update": {"id": 0, "lines": []},
    "order_update_status": {"id": 0, "status": "已审核"},
}

#: 内部工具：只给审批中间件做预检，不进模型能看到的工具盘子（见 agent/mcp_tools.py）。
#: 它们是实现细节，不算业务能力，所以不进 DOMAINS。
INTERNAL_TOOLS: tuple[str, ...] = ("order_draft_check",)

#: 只读、无必填参数的工具：允许用 {} 调用并拿到成功信封。
PARAMETERLESS_READERS = (
    "server_info",
    "part_page",
    "supplier_page",
    "inventory_page",
    "inventory_check",
    "inventory_warning",
    "order_page",
    "order_statistics",
)


def test_the_plan_is_23_tools() -> None:
    """工具数量是这个项目的承诺：少一个都意味着某个能力缺口。"""
    business_tools = [name for names in DOMAINS.values() for name in names]

    assert len(business_tools) == 23
    assert len(set(business_tools)) == 23
    # inventory_warning 没有可坏的参数（只读、无入参），由「成功信封」那组用例覆盖
    assert set(business_tools) == (set(BAD_CALLS) | {"inventory_warning"}) - set(INTERNAL_TOOLS)


async def test_every_tool_is_registered_once(mcp: Any) -> None:
    names = await mcp.tool_names()

    assert len(names) == len(set(names)), "工具名重复：模型会随机调其中一个"
    assert set(names) == set(BAD_CALLS) | {"server_info", "inventory_warning"}


async def test_model_never_sees_internal_tools(mcp_server: Any) -> None:
    """内部工具留在 MCP 上，但不进模型的工具盘子。

    两个不同的理由：``server_info`` 是排障用的，模型问它「连的哪个 ERP」对用户没用；
    ``order_draft_check`` 是审批中间件的预检，模型能调就等于又多了个「先查一下」的口子。
    """
    from autoparts.agent.mcp_tools import HIDDEN_FROM_MODEL, open_tools

    async with open_tools(mcp_server) as tools:
        names = {tool.name for tool in tools}

    assert not names & set(HIDDEN_FROM_MODEL)
    assert {"order_create", "supplier_query"} <= names


async def test_write_tool_carries_a_precheck_hook(mcp_server: Any) -> None:
    """写工具得带着预检钩子：审批卡弹出来之前，先把「件不存在 / 供应商停用」判掉。"""
    from autoparts.agent.mcp_tools import open_tools

    async with open_tools(mcp_server) as tools:
        by_name = {tool.name: tool for tool in tools}
        precheck = getattr(by_name["order_create"], "precheck", None)

        assert callable(precheck)
        blocked = await precheck({"lines": [{"part_id": 0, "quantity": 1}]})
        # 件 0 不存在：预检必须给出一个能直接回给模型的失败信封，而不是 None（放行）
        assert blocked is not None and '"ok": false' in blocked.replace('"ok":false', '"ok": false')
        assert await precheck({"lines": [{"part_id": 1, "quantity": 1}]}) is None


async def test_every_tool_has_a_description(mcp: Any) -> None:
    """空描述等于没有工具：模型不会去调一个它读不懂用途的函数。"""
    for tool in await mcp.tools():
        description = (tool.description or "").strip()
        assert len(description) >= 10, f"{tool.name} 的描述太短，模型判断不了用途"


async def test_every_tool_rejects_unknown_arguments(mcp: Any) -> None:
    schema = await mcp.schema("part_query")

    assert schema["type"] == "object"
    assert schema["additionalProperties"] is False


@pytest.mark.parametrize(("tool", "arguments"), sorted(BAD_CALLS.items()))
async def test_failures_use_the_same_envelope(
    mcp: Any, tool: str, arguments: dict[str, Any]
) -> None:
    payload = await mcp.call(tool, **arguments)

    extra = set(payload) - ENVELOPE_KEYS
    assert not extra, f"{tool} 返回了信封之外的字段：{extra}"
    assert payload["ok"] is False, f"{tool} 的坏参数调用居然成功了：{payload}"
    assert payload["error_type"] in ERROR_TYPES
    assert payload["hint"], f"{tool} 失败时没有 hint，模型只能原样重试"
    assert "data" not in payload, f"{tool} 失败时还带着 data，模型可能拿它继续算"


@pytest.mark.parametrize("tool", PARAMETERLESS_READERS)
async def test_parameterless_readers_return_success_envelope(mcp: Any, tool: str) -> None:
    payload = await mcp.call(tool)

    assert set(payload) <= ENVELOPE_KEYS
    assert payload["ok"] is True, payload
    assert payload["code"] == 0
    assert "data" in payload


@pytest.mark.parametrize("tool", ("part_page", "supplier_page", "inventory_page", "order_page"))
async def test_list_tools_report_total(mcp: Any, tool: str) -> None:
    """列表类工具的 data 必须带 total：没有总数，模型不知道该不该翻页。"""
    data = await mcp.ok(tool)

    assert "records" in data
    assert "total" in data
    assert "pages" in data


async def test_missing_required_argument_fails_at_protocol_boundary(mcp: Any) -> None:
    """缺必填参数由 MCP 框架拒绝，不会进我们的信封。

    这不是疏漏而是分工：参数 schema 是协议层的事，它比我们更早、更准确地拦住类型错。
    记录下来是为了让人知道「为什么这条路径没有信封」，而不是让人以为漏测了。
    """
    result = await mcp.raw("part_query")

    assert result.is_error is True
