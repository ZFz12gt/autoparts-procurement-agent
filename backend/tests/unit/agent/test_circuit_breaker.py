"""沙箱熔断：连续失败就停一会儿，别让用户等三次超时。"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from typing import Any, cast

import pytest

from autoparts.agent.harness.circuit_breaker import CircuitBreakerMiddleware, CircuitState


def request(name: str = "run_python") -> Any:
    return cast(Any, SimpleNamespace(tool_call={"id": "c1", "name": name, "args": {}}))


async def boom(_request: Any) -> str:
    raise TimeoutError("容器卡住了")


async def ok(_request: Any) -> str:
    return "fine"


def breaker(**kwargs: object) -> CircuitBreakerMiddleware:
    clock = {"now": 100.0}
    subject = CircuitBreakerMiddleware(clock=lambda: clock["now"], **kwargs)  # type: ignore[arg-type]
    subject.clock = clock  # type: ignore[attr-defined]
    return subject


async def test_opens_after_the_threshold() -> None:
    subject = breaker(threshold=2, cooldown=60.0)

    for _ in range(2):
        with pytest.raises(TimeoutError):
            await subject.awrap_tool_call(request(), boom)

    assert subject.state_of("run_python") == CircuitState.OPEN


async def test_open_circuit_short_circuits_without_calling_the_tool() -> None:
    subject = breaker(threshold=1, cooldown=60.0)
    with pytest.raises(TimeoutError):
        await subject.awrap_tool_call(request(), boom)

    called = False

    async def handler(_request: Any) -> str:
        nonlocal called
        called = True
        return "不应该跑到这里"

    result = await subject.awrap_tool_call(request(), handler)

    assert called is False
    payload = json.loads(str(result.content))
    assert payload["ok"] is False
    assert "熔断" in payload["message"]
    assert payload["hint"]


async def test_half_open_lets_one_probe_through() -> None:
    subject = breaker(threshold=1, cooldown=60.0)
    with pytest.raises(TimeoutError):
        await subject.awrap_tool_call(request(), boom)

    subject.clock["now"] += 61  # type: ignore[attr-defined]
    assert subject.state_of("run_python") == CircuitState.HALF_OPEN

    assert await subject.awrap_tool_call(request(), ok) == "fine"
    assert subject.state_of("run_python") == CircuitState.CLOSED


async def test_failed_probe_reopens() -> None:
    subject = breaker(threshold=1, cooldown=60.0)
    with pytest.raises(TimeoutError):
        await subject.awrap_tool_call(request(), boom)
    subject.clock["now"] += 61  # type: ignore[attr-defined]

    with pytest.raises(TimeoutError):
        await subject.awrap_tool_call(request(), boom)

    assert subject.state_of("run_python") == CircuitState.OPEN


async def test_other_tools_are_not_protected() -> None:
    subject = breaker(threshold=1)

    # 非受保护工具直接透传，失败也不计数
    with pytest.raises(TimeoutError):
        await subject.awrap_tool_call(request("order_get"), boom)
    assert subject.state_of("order_get") == CircuitState.CLOSED


async def test_concurrent_failures_do_not_double_count() -> None:
    """熔断器是跨请求共享的：计数必须在锁里做，否则并发下永远开不起来。"""
    subject = breaker(threshold=3, cooldown=60.0)

    async def slow_boom(_request: Any) -> str:
        await asyncio.sleep(0.01)
        raise TimeoutError("x")

    results = await asyncio.gather(
        *(subject.awrap_tool_call(request(), slow_boom) for _ in range(3)),
        return_exceptions=True,
    )

    assert all(isinstance(item, TimeoutError) for item in results)
    assert subject.state_of("run_python") == CircuitState.OPEN
