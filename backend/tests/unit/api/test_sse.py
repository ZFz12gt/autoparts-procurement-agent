"""SSE 编码测试。

手拼 SSE 出错的样子是「浏览器一直等、什么都不显示」，而且没有报错。所以帧格式、
JSON 合法性、多行文本的处理都单独钉一遍。
"""

from __future__ import annotations

import json

from autoparts.api.sse import (
    PREVIEW_LIMIT,
    done_event,
    encode,
    error_event,
    phase_event,
    start_event,
    token_event,
    tool_end_event,
    tool_start_event,
)
from autoparts.shared.errors import BusinessError, ParamError


def parse(frame: str) -> tuple[str, dict[str, object]]:
    """把一帧拆回 (事件名, data)，同时验证它符合 SSE 的形状。"""
    assert frame.endswith("\n\n")
    lines = frame[:-2].split("\n")
    assert len(lines) == 2
    assert lines[0].startswith("event: ")
    assert lines[1].startswith("data: ")
    return lines[0].removeprefix("event: "), json.loads(lines[1].removeprefix("data: "))


def test_encode_produces_one_data_line_even_for_multiline_text() -> None:
    """SSE 里换行是帧分隔符：把多行文本直接塞进去会把一帧拆成两帧。"""
    frame = token_event("第一行\n第二行")

    name, data = parse(frame)
    assert name == "token"
    assert data["text"] == "第一行\n第二行"


def test_chinese_is_not_escaped() -> None:
    """curl 看到的应该是人话，不是 \\uXXXX。"""
    assert "低库存" in token_event("低库存")


def test_event_names_are_stable() -> None:
    assert parse(start_event("s1"))[0] == "start"
    assert parse(token_event("x"))[0] == "token"
    assert parse(tool_start_event("part_query", {"id": 1}))[0] == "tool_start"
    assert parse(tool_end_event("part_query", '{"ok":true}'))[0] == "tool_end"
    assert parse(done_event("s1", "答", 1))[0] == "done"
    assert parse(error_event(ParamError("坏参数")))[0] == "error"


def test_tool_end_marks_success() -> None:
    _, data = parse(tool_end_event("part_page", '{"ok":true,"data":{"total":20}}'))

    assert data["ok"] is True
    assert data["errorType"] is None


def test_tool_end_marks_failure_from_the_envelope() -> None:
    envelope = '{"ok":false,"error_type":"business","hint":"先查真实数据"}'
    _, data = parse(tool_end_event("order_update_status", envelope))

    assert data["ok"] is False
    assert data["errorType"] == "business"


def test_tool_end_tolerates_non_json_output() -> None:
    """工具返回不是信封（极端情况）也不能让整条流崩。"""
    _, data = parse(tool_end_event("weird", "纯文本结果"))

    assert data["ok"] is True
    assert data["preview"] == "纯文本结果"


def test_tool_end_truncates_long_preview() -> None:
    _, data = parse(tool_end_event("part_page", "字" * (PREVIEW_LIMIT + 50)))

    assert len(str(data["preview"])) == PREVIEW_LIMIT
    assert data["truncated"] is True


def test_done_carries_answer_and_tool_count() -> None:
    _, data = parse(done_event("s1", "一共 3 条", 2))

    assert data == {
        "sessionId": "s1",
        "answer": "一共 3 条",
        "toolCalls": 2,
        "interrupted": False,
    }


def test_done_marks_interrupted_turns() -> None:
    """停在审批上的回合也要能让前端区分「结束了」和「等你点」。"""
    _, data = parse(done_event("s1", "", 1, interrupted=True))

    assert data["interrupted"] is True


def test_error_event_exposes_code_type_and_hint() -> None:
    _, data = parse(error_event(BusinessError("订单已审核", hint="先红冲")))

    assert data["code"] == "business.rejected"
    assert data["errorType"] == "business"
    assert data["hint"] == "先红冲"


def test_encode_accepts_arbitrary_payloads() -> None:
    assert parse(encode("custom", {"a": [1, 2], "b": None}))[1] == {"a": [1, 2], "b": None}


def test_tool_end_tolerates_json_that_is_not_an_object() -> None:
    """合法 JSON 但不是对象（如数组）也算读不出状态。"""
    _, data = parse(tool_end_event("weird", "[1, 2, 3]"))

    assert data["ok"] is True
    assert data["errorType"] is None


def test_phase_event_carries_value_and_label() -> None:
    """前端按 phase 值选样式、按 label 显示文案：两个都要有。"""
    name, data = parse(phase_event("executing", "执行中"))

    assert name == "phase"
    assert data == {"phase": "executing", "label": "执行中"}
