"""评审升级与调用上限。

旧项目的 test_hybrid_review.py 覆盖「什么时候必须回头看」；这里补同一条思路的两半：
执行后按工具记录升级评审、以及卡住时的止损。
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any, cast

from autoparts.agent.harness.limits import (
    CallLimitMiddleware,
    CallLimits,
    EscalationPolicy,
    escalate,
)

# ---------------------------------------------------------------- 升级


def test_write_tool_escalates() -> None:
    result = escalate(["inventory_warning", "order_create"])

    assert result.needed is True
    assert "写操作" in result.reason


def test_tool_error_escalates() -> None:
    result = escalate(["part_query"], errors=1)

    assert result.needed is True
    assert "工具失败" in result.reason


def test_delegation_escalates() -> None:
    result = escalate(["analyze_with_subagent"])

    assert result.needed is True
    assert "子 Agent" in result.reason


def test_multi_source_escalates() -> None:
    result = escalate(["part_query", "inventory_check", "supplier_query"])

    assert result.needed is True
    assert "数据源" in result.reason


def test_simple_read_does_not_escalate() -> None:
    """单点读查询不升级：否则「要不要评审」就退化成「永远评审」。"""
    assert escalate(["inventory_warning"]).needed is False
    assert escalate([]).needed is False


def test_policy_can_turn_rules_off() -> None:
    policy = EscalationPolicy(on_write=False, on_tool_error=False, on_multi_source=False)

    assert escalate(["order_create"], errors=3, policy=policy).needed is False


# ---------------------------------------------------------------- 上限


def tool_call_request(ids: list[str]) -> Any:
    messages = [
        SimpleNamespace(tool_calls=[{"id": item, "name": "x", "args": {}}] * 1) for item in ids
    ]
    request = SimpleNamespace(tool_call={"id": "new", "name": "x"}, state={"messages": messages})
    return cast(Any, request)


async def test_tool_call_under_limit_runs() -> None:
    middleware = CallLimitMiddleware(CallLimits(tool_calls=3))

    async def handler(_request: Any) -> str:
        return "ok"

    assert await middleware.awrap_tool_call(tool_call_request(["a"]), handler) == "ok"


async def test_tool_call_over_limit_returns_envelope() -> None:
    """到了上限要给一条能读懂的失败信封，而不是抛异常打断整轮。"""
    middleware = CallLimitMiddleware(CallLimits(tool_calls=2))

    async def handler(_request: Any) -> str:
        return "不该执行"

    result = await middleware.awrap_tool_call(tool_call_request(["a", "b"]), handler)

    payload = json.loads(str(result.content))
    assert result.status == "error"
    assert payload["ok"] is False
    assert "上限" in payload["message"]
    assert payload["hint"]


def test_sync_path_counts_too() -> None:
    middleware = CallLimitMiddleware(CallLimits(tool_calls=1))

    def handler(_request: Any) -> str:
        return "ok"

    result = middleware.wrap_tool_call(tool_call_request(["a"]), handler)

    assert result.status == "error"
