"""trace 里的模型侧：usage 怎么读、首 token 什么时候是 None。

只留两条，都对应「不测就会静默出错」：

- usage 读不出来时**不报错、直接归零**。换个模型或网关就可能一直是 0，报表看着
  一切正常，直到有人问「为什么 token 一直是 0」。三种输出形状各钉一次。
- 首 token 用 ``None`` 而不是 ``0`` 表示「没吐过字」。写成 0 会把审批中断的回合
  算进平均值，把真实的首字时延拉低一半。

其余行为（上限、累加、模型耗时占比）是显而易见的算术，再看就是对代码做同义复述。
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest
from langchain_core.messages import AIMessage

from autoparts.agent.tracing import TraceRecorder


def _message() -> AIMessage:
    return AIMessage(
        content="你好",
        usage_metadata={"input_tokens": 100, "output_tokens": 20, "total_tokens": 120},
        response_metadata={"model_name": "deepseek-chat"},
    )


@pytest.mark.parametrize(
    ("output", "expect_in", "expect_out", "expect_model"),
    [
        # 流式：字段在 message 顶层
        (_message(), 100, 20, "deepseek-chat"),
        # 非流式：宇在 generations[0][0].message
        (
            SimpleNamespace(generations=[[SimpleNamespace(message=_message())]]),
            100,
            20,
            "deepseek-chat",
        ),
        # 网关没回 usage：调用照记，token 记 0，不能凭空编一个数
        (None, 0, 0, ""),
    ],
    ids=["message_chunk", "llm_result", "no_usage"],
)
def test_usage_is_read_when_present_and_zero_when_not(
    output: Any, expect_in: int, expect_out: int, expect_model: str
) -> None:
    recorder = TraceRecorder(session_id="s-1", question="库存够吗")
    recorder.model_started("r1", "ChatDeepSeek")
    recorder.model_finished("r1", "ChatDeepSeek", output)

    payload = recorder.finish(status="done")

    assert payload["modelCalls"] == 1
    assert payload["inputTokens"] == expect_in
    assert payload["outputTokens"] == expect_out
    assert payload["models"][0]["model"] == expect_model


def test_no_token_means_no_first_token() -> None:
    """审批中断/纯报错一个 token 都没吐：必须是 None，不是 0。"""
    recorder = TraceRecorder(session_id="s-1", question="库存够吗")

    assert recorder.finish(status="approval")["firstTokenMs"] is None
