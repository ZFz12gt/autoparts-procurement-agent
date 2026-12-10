"""结构化日志测试。

这里的断言都建立在「日志是给人排障、给机器解析的数据」这个前提下：
字段缺一个，采集侧就断一条链路；格式变一次，看板就全空。
"""

from __future__ import annotations

import json
import logging
from collections.abc import Iterator
from typing import Any

import pytest
import structlog

from autoparts.shared.errors import ConfigError
from autoparts.shared.log import (
    bind_context,
    clear_context,
    configure_logging,
    get_logger,
    new_request_id,
    request_context,
)


@pytest.fixture(autouse=True)
def _clean_logging_state() -> Iterator[None]:
    yield
    clear_context()
    structlog.reset_defaults()
    logging.getLogger().handlers.clear()


def read_lines(capsys: pytest.CaptureFixture[str]) -> list[dict[str, Any]]:
    out = capsys.readouterr().out
    return [json.loads(line) for line in out.splitlines() if line.strip()]


# ---------------------------------------------------------------- 格式


def test_log_line_is_parseable_json_with_required_fields(
    capsys: pytest.CaptureFixture[str],
) -> None:
    configure_logging("INFO")
    get_logger("autoparts.test").info("订单已创建", order_number="PO20260101001")

    lines = read_lines(capsys)
    assert len(lines) == 1
    record = lines[0]
    assert record["event"] == "订单已创建"
    assert record["order_number"] == "PO20260101001"
    assert record["level"] == "info"
    assert record["logger"] == "autoparts.test"
    assert record["timestamp"].endswith("Z")


def test_third_party_logger_uses_the_same_format(capsys: pytest.CaptureFixture[str]) -> None:
    """httpx / uvicorn 的日志也必须能进同一套解析，否则排障要读两种格式。"""
    configure_logging("INFO")
    logging.getLogger("httpx").warning("connection retried")

    record = read_lines(capsys)[0]
    assert record["event"] == "connection retried"
    assert record["logger"] == "httpx"
    assert record["level"] == "warning"


def test_exception_is_serialized_not_swallowed(capsys: pytest.CaptureFixture[str]) -> None:
    configure_logging("INFO")
    try:
        raise ValueError("bad payload")
    except ValueError:
        get_logger("autoparts.test").exception("处理失败")

    record = read_lines(capsys)[0]
    assert "ValueError: bad payload" in record["exception"]


def test_level_filtering(capsys: pytest.CaptureFixture[str]) -> None:
    configure_logging("WARNING")
    logger = get_logger("autoparts.test")
    logger.debug("不该出现")
    logger.warning("该出现")

    events = [record["event"] for record in read_lines(capsys)]
    assert events == ["该出现"]


def test_invalid_level_is_a_config_error() -> None:
    with pytest.raises(ConfigError):
        configure_logging("VERBOSE")


def test_configure_is_idempotent(capsys: pytest.CaptureFixture[str]) -> None:
    configure_logging("INFO")
    configure_logging("INFO")
    get_logger("autoparts.test").info("只该出现一次")

    assert len(read_lines(capsys)) == 1
    assert len(logging.getLogger().handlers) == 1


# ---------------------------------------------------------------- 上下文


def test_request_id_is_generated_and_unique() -> None:
    first, second = new_request_id(), new_request_id()
    assert first.startswith("req_")
    assert len(first) == len("req_") + 16
    assert first != second


def test_request_context_binds_request_id(capsys: pytest.CaptureFixture[str]) -> None:
    configure_logging("INFO")
    with request_context(request_id="req_fixed") as rid:
        assert rid == "req_fixed"
        get_logger("autoparts.test").info("处理中")

    record = read_lines(capsys)[0]
    assert record["request_id"] == "req_fixed"


def test_request_context_unbinds_after_exit(capsys: pytest.CaptureFixture[str]) -> None:
    configure_logging("INFO")
    with request_context(request_id="req_fixed"):
        pass
    get_logger("autoparts.test").info("上下文外")

    assert "request_id" not in read_lines(capsys)[0]


def test_bind_context_propagates_to_child_loggers(capsys: pytest.CaptureFixture[str]) -> None:
    configure_logging("INFO")
    bind_context(thread_id="thr_1", user_id="u_1")
    get_logger("autoparts.api.chat").info("子 logger")

    record = read_lines(capsys)[0]
    assert record["thread_id"] == "thr_1"
    assert record["user_id"] == "u_1"


def test_nested_request_context_restores_outer_binding(
    capsys: pytest.CaptureFixture[str],
) -> None:
    configure_logging("INFO")
    with request_context(request_id="req_outer", user_id="u_outer"):
        with request_context(request_id="req_inner"):
            get_logger("autoparts.test").info("内层")
        get_logger("autoparts.test").info("回到外层")

    inner, outer = read_lines(capsys)
    assert inner["request_id"] == "req_inner"
    assert outer["request_id"] == "req_outer"
    assert outer["user_id"] == "u_outer"


def test_reserved_fields_cannot_be_bound_manually() -> None:
    """request_id 由日志层生成；允许手动绑定就等于允许伪造追踪链路。"""
    with pytest.raises(ValueError, match="request_id"):
        bind_context(request_id="hand-made")
