"""审批白名单与决定的单测。

审批是安全边界，所以测试的重点是「该拦的一定拦」和「认不出的一律拒绝」，
而不是拦截之后执行得对不对（那是集成测试）。
"""

from __future__ import annotations

from typing import Any

import pytest

from autoparts.agent.harness.approval import (
    APPROVAL_TOOLS,
    ApprovalDecision,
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
