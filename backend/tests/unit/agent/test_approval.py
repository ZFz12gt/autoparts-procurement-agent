"""审批白名单与决定的单测。

审批是安全边界，所以测试的重点是「该拦的一定拦」和「认不出的一律拒绝」，
而不是拦截之后执行得对不对（那是集成测试）。
"""

from __future__ import annotations

from typing import Any

import pytest

from autoparts.agent.harness.approval import (
    APPROVAL_TOOLS,
    DEFAULT_DECISIONS,
    ApprovalDecision,
    ApprovalMiddleware,
    ApprovalRequest,
    approval_request,
    is_write_tool,
    parse_decision,
)

READ_TOOLS = [
    "part_query",
    "part_search",
    "part_page",
    "part_by_supplier",
    "supplier_get",
    "supplier_query",
    "supplier_page",
    "inventory_get",
    "inventory_page",
    "inventory_check",
    "inventory_warning",
    "order_get",
    "order_page",
    "order_search_details",
    "order_statistics",
    "server_info",
]


def call(name: str, **args: Any) -> dict[str, Any]:
    return {"name": name, "args": args, "id": "call-1", "type": "tool_call"}


@pytest.mark.parametrize("name", sorted(APPROVAL_TOOLS))
def test_every_write_tool_needs_approval(name: str) -> None:
    pending = approval_request(call(name, id=1))

    assert pending is not None
    assert pending.tool == name
    assert pending.reason  # 审批人要看到人话，不是字段名


@pytest.mark.parametrize("name", READ_TOOLS)
def test_read_tools_are_never_interrupted(name: str) -> None:
    """只读工具一次都不该拦：每拦一次就是一次无意义的等待。"""
    assert is_write_tool(name) is False
    assert approval_request(call(name)) is None


def test_unknown_tool_is_not_treated_as_write() -> None:
    """没见过的工具名不拦（MCP 新增只读工具时不用改这里）。"""
    assert approval_request(call("brand_new_query")) is None


def test_write_tool_list_is_a_fixed_allowlist() -> None:
    """硬编码的安全边界：8 个写工具，多一个少一个都要有人 review。"""
    assert {
        "part_create",
        "supplier_create",
        "supplier_update_status",
        "inventory_inbound",
        "inventory_outbound",
        "order_create",
        "order_update",
        "order_update_status",
    } == APPROVAL_TOOLS


def test_payload_is_frontend_ready() -> None:
    pending = approval_request(call("order_create", part_id=3, quantity=20))
    assert pending is not None

    payload = pending.payload()

    assert payload["kind"] == "approval"
    assert payload["tool"] == "order_create"
    assert payload["arguments"] == {"part_id": 3, "quantity": 20}
    assert "应付金额" in payload["reason"]


def test_missing_arguments_become_empty_mapping() -> None:
    pending = approval_request({"name": "order_create", "id": "c"})

    assert pending is not None
    assert pending.arguments == {}


def test_non_mapping_arguments_are_wrapped_not_dropped() -> None:
    """模型偶尔给出 args 是字符串的畸形调用：不要丢，保留下来让人看见。"""
    pending = approval_request({"name": "order_create", "args": "下单 20 个", "id": "c"})

    assert pending is not None
    assert pending.arguments == {"value": "下单 20 个"}


@pytest.mark.parametrize("value", ["approve", "APPROVED", "yes", "ok", "同意", "批准", "确认"])
def test_approval_words(value: str) -> None:
    assert parse_decision(value) is ApprovalDecision.APPROVE


@pytest.mark.parametrize("value", [True, {"decision": "approve"}, {"approved": True}])
def test_approval_shapes(value: Any) -> None:
    assert parse_decision(value) is ApprovalDecision.APPROVE


@pytest.mark.parametrize(
    "value", ["reject", "", "maybe", "aprove", 0, False, None, {"decision": "reject"}, []]
)
def test_everything_else_is_a_rejection(value: Any) -> None:
    """fail-closed：拼错、为空、认不出的值一律当拒绝。"""
    assert parse_decision(value) is ApprovalDecision.REJECT


def test_request_payload_preserves_argument_types() -> None:
    pending = ApprovalRequest(tool="order_create", arguments={"quantity": 20}, reason="创建订单")

    assert pending.payload()["arguments"] == {"quantity": 20}


# ---------------------------------------------------------------- 决策白名单


class FakeRequest:
    """够用的 ToolCallRequest 替身：判断只需要 tool_call 与 override。"""

    def __init__(self, name: str = "order_create", **args: Any) -> None:
        self.tool_call = call(name, **args)
        self.executed: dict[str, Any] | None = None

    def override(self, *, tool_call: dict[str, Any]) -> FakeRequest:
        clone = FakeRequest(str(tool_call.get("name", "")))
        clone.tool_call = tool_call
        return clone


async def run(decision: Any, *, decisions: dict[str, tuple[str, ...]] | None = None) -> Any:
    """跑一次审批钩子，用假的 interrupt 直接给出决定。"""
    middleware = ApprovalMiddleware(decisions)
    request = FakeRequest(quantity=5)

    async def handler(_request: Any) -> str:
        return "executed"

    from autoparts.agent.harness import approval as module

    original = module.interrupt
    module.interrupt = lambda payload: decision  # 跳过真实图上下文
    try:
        return await middleware.awrap_tool_call(request, handler)
    finally:
        module.interrupt = original


def test_policy_narrows_the_buttons_shown_to_the_human() -> None:
    middleware = ApprovalMiddleware({"order_create": ("approve", "reject")})

    assert middleware.allowed_for("order_create") == ("approve", "reject")
    # 没声明的工具保持全集：收窄是显式行为，不该被别的工具继承
    assert middleware.allowed_for("part_create") == DEFAULT_DECISIONS


def test_policy_is_echoed_in_the_interrupt_payload() -> None:
    pending = ApprovalRequest(tool="order_create", arguments={}, reason="创建订单")

    assert pending.payload(("approve", "reject"))["decisions"] == ["approve", "reject"]
    # 不传时保持老形状：前端按旧字段读也不会坏
    assert "decisions" not in pending.payload()


def test_unknown_decision_in_the_policy_is_dropped() -> None:
    """认不出的值丢掉并报 ERROR：静默保留会让「配了没生效」藏到出事那天。"""
    middleware = ApprovalMiddleware({"order_create": ("approve", "delete_everything")})

    assert middleware.allowed_for("order_create") == ("approve",)


def test_a_policy_with_no_valid_decision_falls_back_to_all() -> None:
    middleware = ApprovalMiddleware({"order_create": ("nope",)})

    assert middleware.allowed_for("order_create") == DEFAULT_DECISIONS


async def test_a_declared_out_decision_is_refused() -> None:
    """声明了只准 approve/reject，前端多传一个 edit 不能改参数执行。"""
    result = await run(
        {"decision": "edit", "arguments": {"quantity": 999}},
        decisions={"order_create": ("approve", "reject")},
    )

    assert result != "executed"
    assert "只接受 approve/reject" in str(result.content)
    assert result.status == "error"


async def test_an_allowed_decision_still_works() -> None:
    assert await run({"decision": "approve"}) == "executed"


async def test_edit_still_works_without_a_policy() -> None:
    """默认全给：没有声明时 edit 必须还能用（前端「改一下再下」的入口）。"""
    result = await run({"decision": "edit", "arguments": {"quantity": 8}})

    assert result == "executed"
