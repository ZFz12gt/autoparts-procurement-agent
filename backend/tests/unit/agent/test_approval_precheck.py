"""审批之前的预检：该拒的别弹给人，预检自己坏了必须放行到审批。"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

from autoparts.agent.harness.approval import _precheck

BLOCKED = '{"ok": false, "error_type": "param", "message": "零部件 9999 不存在"}'


def _request(precheck: Any, args: dict[str, Any] | None = None) -> Any:
    tool = SimpleNamespace(name="order_create")
    if precheck is not None:
        object.__setattr__(tool, "precheck", precheck)
    return SimpleNamespace(
        tool=tool,
        tool_call={"id": "call-1", "name": "order_create", "args": args or {"lines": []}},
    )


async def test_blocking_precheck_becomes_a_tool_message_with_the_call_id() -> None:
    seen: dict[str, Any] = {}

    async def hook(args: dict[str, Any]) -> str:
        seen.update(args)
        return BLOCKED

    payload = {"lines": [{"part_id": 7, "quantity": 2}]}
    message = await _precheck(_request(hook, payload))

    assert message is not None
    assert message.tool_call_id == "call-1"
    assert message.status == "error"
    assert "9999" in str(message.content)
    assert seen == payload


async def test_missing_or_passing_precheck_means_plain_approval() -> None:
    async def passing(_args: dict[str, Any]) -> None:
        return None

    assert await _precheck(_request(None)) is None
    assert await _precheck(_request(passing)) is None


async def test_crash_or_broken_arguments_fall_through_to_approval() -> None:
    async def crashing(_args: dict[str, Any]) -> str:
        raise RuntimeError("mcp connection reset")

    async def echoing(payload: dict[str, Any]) -> None:
        assert payload == {}
        return None

    assert await _precheck(_request(crashing)) is None
    for args in (None, "not-a-mapping"):
        request = _request(echoing)
        request.tool_call["args"] = args
        assert await _precheck(request) is None
