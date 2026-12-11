"""埋点出口：事件、计时、可选 Langfuse。

重点是「埋点不能变成依赖」：没配 key、没装包、初始化失败，都必须安静地退回日志，
而不是让对话起不来。
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from pydantic import SecretStr

from autoparts.agent.observability import event, langfuse_callbacks, measured, timed
from autoparts.settings import Settings


@pytest.fixture()
def captured(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, dict[str, Any]]]:
    """抓住 event() 真正吐出去的字段，而不是去解析日志文本。"""
    from autoparts.agent import observability as module

    records: list[tuple[str, dict[str, Any]]] = []

    class FakeLogger:
        def info(self, name: str, **fields: Any) -> None:
            records.append((name, fields))

        def warning(self, *_args: Any, **_kwargs: Any) -> None:  # 埋点路径里的告警
            return None

    monkeypatch.setattr(module, "logger", FakeLogger())
    return records


def test_event_keeps_business_fields(captured: list[tuple[str, dict[str, Any]]]) -> None:
    event("memory.inject", characters=12, ok=True)

    assert captured == [("memory.inject", {"characters": 12, "ok": True})]


def test_event_drops_reserved_keys(captured: list[tuple[str, dict[str, Any]]]) -> None:
    """``event`` 是保留字段：业务侧传进来会让采集侧把事件名覆盖掉。"""
    event("memory.inject", event="oops", characters=1)

    assert captured == [("memory.inject", {"characters": 1})]


def test_timed_records_duration_even_on_error(
    captured: list[tuple[str, dict[str, Any]]],
) -> None:
    with pytest.raises(RuntimeError), timed("skills.read"):
        raise RuntimeError("boom")

    name, fields = captured[-1]
    assert name == "skills.read"
    assert fields["ok"] is False
    assert "duration_ms" in fields


def test_measured_wraps_a_sync_function(captured: list[tuple[str, dict[str, Any]]]) -> None:
    @measured("skills.read")
    def double(value: int) -> int:
        return value * 2

    assert double(2) == 4
    assert captured[-1][0] == "skills.read"
    assert captured[-1][1]["ok"] is True


def test_measured_wraps_an_async_function(captured: list[tuple[str, dict[str, Any]]]) -> None:
    @measured("skills.catalog")
    async def answer() -> str:
        return "ok"

    assert asyncio.run(answer()) == "ok"
    assert captured[-1][1]["ok"] is True


def test_measured_reraises(captured: list[tuple[str, dict[str, Any]]]) -> None:
    """埋点只观察，不改变控制流：异常必须照常抛。"""

    @measured("skills.read")
    def broken() -> None:
        raise ValueError("x")

    with pytest.raises(ValueError):
        broken()
    assert captured[-1][1]["ok"] is False


def test_no_keys_means_no_callbacks() -> None:
    assert langfuse_callbacks(Settings()) == []


def test_keys_without_the_package_still_start(captured: list[tuple[str, dict[str, Any]]]) -> None:
    """配了 key 但没装包：只打一条警告，不抛异常——否则部署会因为埋点起不来。"""
    settings = Settings().model_copy(
        update={
            "langfuse_public_key": SecretStr("pk"),
            "langfuse_secret_key": SecretStr("sk"),
        }
    )

    assert langfuse_callbacks(settings) == []
