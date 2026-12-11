"""替身模型：没密钥时把整条链路跑通的工具，本身也要可信。

它只决定「这一步调哪个工具」，所以每条分支都能直接断言。
"""

from __future__ import annotations

import json

from evals.stub_llm import _chunks, _stream, answer, decide


def test_write_request_goes_through_approval() -> None:
    step = decide("给 3 号零部件下 2 件的采购单", has_tools=True, after_tool=False)

    assert step["kind"] == "tool"
    assert step["name"] == "order_create"


def test_stock_question_reads_inventory() -> None:
    step = decide("哪些零件低于库存预警", has_tools=True, after_tool=False)

    assert step["kind"] == "tool"
    assert step["name"] == "inventory_warning"


def test_workspace_write_and_run_are_reachable() -> None:
    """工作区的两条路也要能被驱动到，不然全链路验收覆盖不到它。"""
    write = decide("把这段脚本记下来", has_tools=True, after_tool=False)
    run = decide("跑一下刚才的脚本", has_tools=True, after_tool=False)

    assert (write["name"], write["args"]["name"]) == ("write_workspace_file", "steps/step1.py")
    assert (run["name"], run["args"]["name"]) == ("run_workspace_file", "steps/step1.py")


def test_small_talk_answers_directly() -> None:
    assert decide("你好", has_tools=True, after_tool=False)["kind"] == "text"


def test_after_a_tool_call_it_stops_calling_tools() -> None:
    """不然会无限循环：工具返回后又调同一个工具，测试里看不出来，真跑会烧钱。"""
    assert decide("库存预警", has_tools=True, after_tool=True)["kind"] == "text"


def test_without_tools_it_does_not_invent_a_call() -> None:
    assert decide("库存预警", has_tools=False, after_tool=False)["kind"] == "text"


def test_non_streaming_body_has_tool_calls() -> None:
    body = json.loads(
        answer({"messages": [{"role": "user", "content": "库存预警"}], "tools": [{}]})
    )

    choice = body["choices"][0]
    assert choice["finish_reason"] == "tool_calls"
    call = choice["message"]["tool_calls"][0]
    assert call["function"]["name"] == "inventory_warning"
    assert json.loads(call["function"]["arguments"]) == {}


def test_non_streaming_body_has_text() -> None:
    body = json.loads(answer({"messages": [{"role": "user", "content": "你好"}]}))

    assert body["choices"][0]["finish_reason"] == "stop"
    assert body["choices"][0]["message"]["content"]


def test_stream_frames_end_with_done() -> None:
    frames = _stream({"messages": [{"role": "user", "content": "你好"}]})

    assert frames[-1] == "data: [DONE]\n\n"
    assert all(item.startswith("data: ") for item in frames)


def test_stream_carries_the_tool_call() -> None:
    frames = _stream({"messages": [{"role": "user", "content": "库存预警"}], "tools": [{}]})

    payload = json.loads(frames[0].removeprefix("data: ").strip())
    call = payload["choices"][0]["delta"]["tool_calls"][0]
    assert call["function"]["name"] == "inventory_warning"


def test_earlier_turns_tool_result_does_not_stop_this_turn() -> None:
    """跨轮判断的坑：上一轮调过工具，这一轮就不调了 —— 真机第一次跑就撞上。"""
    payload = {
        "messages": [
            {"role": "user", "content": "库存预警"},
            {"role": "tool", "content": "{}"},
            {"role": "assistant", "content": "已整理"},
            {"role": "user", "content": "下单买两件"},
        ],
        "tools": [{}],
    }

    body = json.loads(answer(payload))

    assert body["choices"][0]["finish_reason"] == "tool_calls"


def test_only_the_last_user_message_decides() -> None:
    """上一轮说「记下来」，这一轮说「跑一下」：不能还按上一轮的动作来。"""
    payload = {
        "messages": [
            {"role": "user", "content": "把脚本记下来"},
            {"role": "assistant", "content": "记好了"},
            {"role": "user", "content": "跑一下刚才的脚本"},
        ],
        "tools": [{}],
    }

    body = json.loads(answer(payload))

    assert body["choices"][0]["message"]["tool_calls"][0]["function"]["name"] == (
        "run_workspace_file"
    )


def test_chunks_reassemble_to_the_original() -> None:
    text = "这是一段需要被切成很多块的中文回答，用来验证拼回去以后一模一样。"

    assert "".join(_chunks(text)) == text
    assert _chunks("") == [""]
