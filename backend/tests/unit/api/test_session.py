"""会话存储测试。

内存实现的三件事都可能悄悄出错：淘汰顺序、标题生成、追加时的时间戳。它们的共同
特点是「不报错，但行为不对」——所以每条都单独断言。
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from autoparts.api.session import InMemoryConversationStore, message_to_dict
from autoparts.shared.errors import BusinessError


class FakeClock:
    def __init__(self) -> None:
        self.now = datetime(2026, 1, 1, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.now

    def tick(self, seconds: int = 1) -> None:
        self.now += timedelta(seconds=seconds)


def make_store(**kwargs: object) -> tuple[InMemoryConversationStore, FakeClock]:
    clock = FakeClock()
    return InMemoryConversationStore(clock=clock, **kwargs), clock  # type: ignore[arg-type]


def test_create_returns_a_session_with_id_and_timestamps() -> None:
    store, clock = make_store()

    session = store.create()

    assert len(session.id) == 32
    assert session.created_at == clock.now
    assert session.messages == []
    assert store.get(session.id) is session


def test_append_extends_messages_and_bumps_updated_at() -> None:
    store, clock = make_store()
    session = store.create()
    clock.tick(5)

    store.append(session.id, [HumanMessage("查一下低库存")])

    assert session.messages[0].content == "查一下低库存"
    assert session.updated_at > session.created_at


def test_first_question_becomes_the_title() -> None:
    """列表里显示 UUID 等于没有列表。"""
    store, _ = make_store()
    session = store.create()

    store.append(session.id, [HumanMessage("帮我查一下刹车片的库存")])

    assert session.title == "帮我查一下刹车片的库存"


def test_title_is_not_overwritten_by_later_turns() -> None:
    store, _ = make_store()
    session = store.create()

    store.append(session.id, [HumanMessage("第一句")])
    store.append(session.id, [HumanMessage("第二句")])

    assert session.title == "第一句"


def test_long_title_is_truncated() -> None:
    store, _ = make_store()
    session = store.create()

    store.append(session.id, [HumanMessage("零" * 100)])

    assert len(session.title) == 40


def test_turn_count_counts_only_user_messages() -> None:
    """工具消息也占条数，按消息条数显示会让「只问了一句」看起来聊了十轮。"""
    store, _ = make_store()
    session = store.create()

    store.append(
        session.id,
        [
            HumanMessage("查库存"),
            AIMessage(""),
            ToolMessage(content="{}", tool_call_id="1"),
            AIMessage("一共 3 条"),
        ],
    )

    assert session.turn_count == 1


def test_append_unknown_session_is_business_error() -> None:
    store, _ = make_store()

    with pytest.raises(BusinessError) as excinfo:
        store.append("nope", [HumanMessage("hi")])

    assert excinfo.value.hint


def test_list_is_newest_first() -> None:
    store, clock = make_store()
    first = store.create()
    clock.tick()
    second = store.create()

    ids = [summary.id for summary in store.list()]

    assert ids == [second.id, first.id]


def test_list_respects_limit() -> None:
    store, clock = make_store()
    for _ in range(3):
        store.create()
        clock.tick()

    assert len(store.list(limit=2)) == 2

    with pytest.raises(BusinessError):
        store.list(limit=0)


def test_delete_reports_whether_something_was_removed() -> None:
    store, _ = make_store()
    session = store.create()

    assert store.delete(session.id) is True
    assert store.delete(session.id) is False
    assert store.get(session.id) is None


def test_oldest_session_is_evicted_when_full() -> None:
    """有上限：被刷会话时宁可丢最久未用的，也不要把进程内存吃光。"""
    store, clock = make_store(max_sessions=2)
    first = store.create()
    clock.tick()
    store.create()
    clock.tick()
    store.create()

    assert store.get(first.id) is None
    assert len(store.list()) == 2


def test_recently_used_session_survives_eviction() -> None:
    store, clock = make_store(max_sessions=2)
    first = store.create()
    clock.tick()
    store.create()
    clock.tick()

    store.append(first.id, [HumanMessage("还在用")])  # 用过就排到最后
    store.create()

    assert store.get(first.id) is not None


def test_default_store_uses_the_wall_clock() -> None:
    """没注入时钟时用系统时间：created_at/updated_at 必须真实可用。"""
    store = InMemoryConversationStore()
    session = store.create()

    assert session.created_at.tzinfo is not None
    assert session.created_at <= datetime.now(UTC)


def test_title_stays_empty_without_a_user_text_message() -> None:
    """只有助手消息（或内容不是纯文本）时不要硬造标题。"""
    store, _ = make_store()
    session = store.create()

    store.append(session.id, [AIMessage("你好")])
    assert session.title == ""

    session.messages.clear()
    store.append(session.id, [HumanMessage(content=[{"type": "text", "text": "多模态"}])])
    assert session.title == ""


def test_invalid_capacity_is_rejected() -> None:
    with pytest.raises(BusinessError):
        InMemoryConversationStore(max_sessions=0)


def test_message_to_dict_maps_roles() -> None:
    assert message_to_dict(HumanMessage("问")) == {"role": "user", "content": "问"}
    assert message_to_dict(AIMessage("答")) == {"role": "assistant", "content": "答"}


def test_message_to_dict_stringifies_block_content() -> None:
    message = AIMessage(content=[{"type": "text", "text": "结论"}])

    assert "结论" in str(message_to_dict(message)["content"])
