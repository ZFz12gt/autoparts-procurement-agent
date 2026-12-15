"""trace 里的模型侧：usage 读不出来时归零、首 token 用 None 表示没吐过字。"""

from __future__ import annotations

from types import SimpleNamespace

from langchain_core.messages import AIMessage

from autoparts.agent.tracing import TraceRecorder


def _message() -> AIMessage:
    return AIMessage(
        content="你好",
        usage_metadata={"input_tokens": 100, "output_tokens": 20, "total_tokens": 120},
        response_metadata={"model_name": "deepseek-chat"},
    )


def test_usage_is_read_from_all_shapes_and_zero_when_missing() -> None:
    cases = [
        (_message(), 100, 20, "deepseek-chat"),
        (
            SimpleNamespace(generations=[[SimpleNamespace(message=_message())]]),
            100,
            20,
            "deepseek-chat",
        ),
        (None, 0, 0, ""),
    ]
    for output, expect_in, expect_out, expect_model in cases:
        recorder = TraceRecorder(session_id="s-1", question="库存够吗")
        recorder.model_started("r1", "ChatDeepSeek")
        recorder.model_finished("r1", "ChatDeepSeek", output)

        payload = recorder.finish(status="done")

        assert payload["modelCalls"] == 1
        assert payload["inputTokens"] == expect_in
        assert payload["outputTokens"] == expect_out
        assert payload["models"][0]["model"] == expect_model


def test_no_token_means_no_first_token() -> None:
    recorder = TraceRecorder(session_id="s-1", question="库存够吗")

    assert recorder.finish(status="approval")["firstTokenMs"] is None
