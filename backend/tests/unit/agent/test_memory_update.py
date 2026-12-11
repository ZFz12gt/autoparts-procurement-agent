"""回合后自动记记忆：只记明确的长期偏好，别把一次性的业务数据写进去。"""

from __future__ import annotations

from langchain_core.messages import AIMessage, HumanMessage

from autoparts.agent.harness.memory_update import MemoryUpdateMiddleware, extract_preference
from autoparts.agent.memory import InMemoryMemoryStore


def run_turn(store: InMemoryMemoryStore, *texts: str) -> None:
    messages: list[object] = []
    for text in texts:
        messages.extend([HumanMessage(content=text), AIMessage(content="好的")])
    MemoryUpdateMiddleware(store).after_agent({"messages": messages}, None)


def test_extracts_a_sentence_with_a_long_term_cue() -> None:
    assert extract_preference("以后下单都默认现结，别问") == "以后下单都默认现结，别问"


def test_ignores_one_off_business_data() -> None:
    """「库存还有 12 件」是会过期的数据，记下来之后每轮都在引用错的数字。"""
    assert extract_preference("库存还有 12 件") is None
    assert extract_preference("帮我查下供应商 4 号的交期") is None


def test_ignores_short_phrases() -> None:
    assert extract_preference("以后再说") is None


def test_picks_the_cue_sentence_out_of_a_long_message() -> None:
    text = "我们最近在扩产。另外，以后优先曼牌。"

    assert extract_preference(text) == "另外，以后优先曼牌"


def test_middleware_writes_into_the_store() -> None:
    store = InMemoryMemoryStore()

    run_turn(store, "以后下单默认现结")

    assert [record.text for record in store.all()] == ["以后下单默认现结"]


def test_same_preference_is_not_stored_twice() -> None:
    """同一句话在十轮里出现十次，不该变成十条记忆。"""
    store = InMemoryMemoryStore()

    run_turn(store, "以后下单默认现结")
    run_turn(store, "以后下单默认现结")

    assert len(store.all()) == 1


def test_middleware_only_reads_user_messages() -> None:
    """助手自己说「以后都这样」不算用户的偏好。"""
    store = InMemoryMemoryStore()

    MemoryUpdateMiddleware(store).after_agent(
        {"messages": [AIMessage(content="以后我都这么查")]}, None
    )

    assert store.all() == ()
