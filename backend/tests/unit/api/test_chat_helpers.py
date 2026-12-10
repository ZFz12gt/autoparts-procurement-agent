"""流式对话里两个纯函数的测试。

它们负责把「各家模型/框架的对象」变成字符串，出错的表现是前端收到一串
``ToolMessage(content=...)`` 之类的 repr，或者在多模态模型下整段文本消失。
"""

from __future__ import annotations

from typing import Any

from langchain_core.messages import AIMessageChunk, ToolMessage

from autoparts.api.routers.chat import _chunk_text, _text_of


def test_text_of_keeps_plain_string() -> None:
    assert _text_of('{"ok":true}') == '{"ok":true}'


def test_text_of_unwraps_message_content() -> None:
    """工具输出是 ToolMessage：直接 str() 会带上 content= 之类的前缀。"""
    message = ToolMessage(content='{"ok":true}', tool_call_id="1")

    assert _text_of(message) == '{"ok":true}'


def test_text_of_joins_block_content() -> None:
    payload: Any = type("M", (), {"content": [{"type": "text", "text": "一"}, "二"]})()

    assert _text_of(payload) == "一二"


def test_text_of_falls_back_to_str() -> None:
    assert _text_of(42) == "42"


def test_chunk_text_reads_plain_string_content() -> None:
    event = {"data": {"chunk": AIMessageChunk(content="低库存")}}

    assert _chunk_text(event) == "低库存"


def test_chunk_text_joins_text_blocks_only() -> None:
    """多模态内容块里只有 type=text 的部分算回答。"""
    chunk = AIMessageChunk(
        content=[
            {"type": "text", "text": "结论："},
            {"type": "image_url", "image_url": "http://x"},
            "尾注",
        ]
    )

    assert _chunk_text({"data": {"chunk": chunk}}) == "结论：尾注"


def test_chunk_text_tolerates_unexpected_content() -> None:
    assert _chunk_text({"data": {"chunk": type("C", (), {"content": 42})()}}) == ""
    assert _chunk_text({"data": {}}) == ""


# ---------------------------------------------------------------- 读取中断


class _Interrupt:
    def __init__(self, id_: str, value: Any) -> None:
        self.id = id_
        self.value = value


class _Task:
    def __init__(self, *interrupts: _Interrupt) -> None:
        self.interrupts = interrupts


class _State:
    def __init__(self, *tasks: _Task) -> None:
        self.tasks = tasks


class _Graph:
    def __init__(self, state: _State) -> None:
        self._state = state

    async def aget_state(self, config: Any) -> _State:
        return self._state


class _Context:
    def __init__(self, state: _State) -> None:
        self.agent = type("A", (), {"graph": _Graph(state)})()


async def test_pending_reads_the_approval_interrupt() -> None:
    from autoparts.api.routers.chat import _pending_of

    state = _State(
        _Task(
            _Interrupt("i1", {"kind": "approval", "tool": "order_create", "reason": "创建订单"}),
        )
    )

    pending = await _pending_of(_Context(state), "session-1")  # type: ignore[arg-type]

    assert pending is not None
    assert pending["approvalId"] == "i1"
    assert pending["tool"] == "order_create"


async def test_pending_skips_non_approval_interrupts() -> None:
    """别的用途的中断（未来可能有）不该被当成审批卡。"""
    from autoparts.api.routers.chat import _pending_of

    state = _State(_Task(_Interrupt("i1", {"kind": "question"}), _Interrupt("i2", "裸字符串")))

    assert await _pending_of(_Context(state), "s") is None  # type: ignore[arg-type]


async def test_pending_is_none_without_tasks() -> None:
    from autoparts.api.routers.chat import _pending_of

    assert await _pending_of(_Context(_State()), "s") is None  # type: ignore[arg-type]
