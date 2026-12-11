"""长期记忆：写入、召回打分、注入。

召回的质量全靠打分规则，所以这里对「命中什么、不命中什么、同分怎么办」都有断言。
"""

from __future__ import annotations

import pytest
from langchain_core.messages import HumanMessage, SystemMessage

from autoparts.agent.harness.config import DEFAULT_CONFIG
from autoparts.agent.harness.middlewares import MemoryRecallMiddleware, build_middlewares
from autoparts.agent.memory import (
    MAX_LENGTH,
    InMemoryMemoryStore,
    bigrams,
    format_memories,
    memory_tools,
)
from autoparts.agent.request_scope import use_user
from autoparts.shared.errors import ParamError


def store_with(*texts: str) -> InMemoryMemoryStore:
    store = InMemoryMemoryStore()
    for text in texts:
        store.remember(text)
    return store


# ---------------------------------------------------------------- 打分


def test_bigrams_ignore_whitespace() -> None:
    assert bigrams("刹车 片") == bigrams("刹车片") == {"刹车", "车片"}


def test_bigrams_of_short_text() -> None:
    assert bigrams("A") == {"A"}
    assert bigrams("") == set()


# ---------------------------------------------------------------- 写入


def test_remember_and_list() -> None:
    store = store_with("下单默认现结")

    assert [record.text for record in store.all()] == ["下单默认现结"]
    assert store.all()[0].id


def test_remember_rejects_empty() -> None:
    with pytest.raises(ParamError):
        InMemoryMemoryStore().remember("   ")


def test_remember_rejects_too_long() -> None:
    with pytest.raises(ParamError) as excinfo:
        InMemoryMemoryStore().remember("长" * (MAX_LENGTH + 1))

    # 原因在 message 里（一句话），hint 给的是「怎么改」
    assert "太长" in str(excinfo.value.message)
    assert "200" in str(excinfo.value.to_dict()["hint"])


def test_remember_is_idempotent() -> None:
    """同一句话记两次没有意义——去重后只留一条，且返回同一条记录。"""
    store = InMemoryMemoryStore()
    first = store.remember("优先曼牌")
    second = store.remember("  优先曼牌  ")

    assert first.id == second.id
    assert len(store.all()) == 1


def test_oldest_record_is_evicted() -> None:
    store = InMemoryMemoryStore(max_records=2)
    store.remember("第一条")
    store.remember("第二条")
    store.remember("第三条")

    assert [record.text for record in store.all()] == ["第二条", "第三条"]


# ---------------------------------------------------------------- 召回


def test_recall_matches_shared_phrases() -> None:
    store = store_with("下单默认现结", "优先从曼牌采购", "供应商 4 号不要再用了")

    remembered = [record.text for record in store.recall("下单用哪个供应商？")]

    assert "下单默认现结" in remembered


def test_recall_returns_empty_when_nothing_matches() -> None:
    store = store_with("下单默认现结")

    assert store.recall("今天天气怎么样") == ()


def test_recall_respects_the_limit() -> None:
    store = store_with("下单默认现结", "下单用曼牌", "下单要提前三天", "下单走审批")

    assert len(store.recall("下单", limit=2)) == 2


def test_recall_prefers_the_better_match() -> None:
    """命中二元组多的排前面：否则「越相关越靠前」只是口号。"""
    store = store_with("现结", "下单默认现结优先用曼牌")

    assert store.recall("下单默认现结")[0].text == "下单默认现结优先用曼牌"


def test_recall_is_empty_for_blank_query() -> None:
    assert store_with("下单默认现结").recall("   ") == ()


def test_format_memories_renders_bullets() -> None:
    records = store_with("下单默认现结", "优先曼牌").all()

    assert format_memories(records).startswith("- 下单默认现结")


# ---------------------------------------------------------------- 工具


def test_remember_tool_writes_into_the_store() -> None:
    store = InMemoryMemoryStore()
    remember, _read = memory_tools(store)

    assert "已记住" in remember.invoke({"text": "下单默认现结"})
    assert len(store.all()) == 1


def test_remember_tool_reports_rejection_instead_of_raising() -> None:
    """工具返回一句人话，模型才知道为什么没记住——抛异常会打断整个回合。"""
    remember, _read = memory_tools(InMemoryMemoryStore())

    assert "没记住" in remember.invoke({"text": "   "})


def test_remember_tool_warns_against_storing_numbers() -> None:
    remember, _read = memory_tools(InMemoryMemoryStore())

    assert "不要记" in (remember.description or "")


# ---------------------------------------------------------------- 注入


def test_middleware_injects_recalled_memories() -> None:
    store = store_with("下单默认现结")
    middleware = MemoryRecallMiddleware(store)

    update = middleware.before_agent({"messages": [HumanMessage("下单要现结吗")]}, None)

    assert update is not None
    assert isinstance(update["messages"][0], SystemMessage)
    assert "下单默认现结" in update["messages"][0].content


def test_middleware_injects_nothing_when_nothing_matches() -> None:
    middleware = MemoryRecallMiddleware(store_with("下单默认现结"))

    assert middleware.before_agent({"messages": [HumanMessage("今天天气")]}, None) is None


def test_middleware_injects_nothing_without_a_question() -> None:
    middleware = MemoryRecallMiddleware(store_with("下单默认现结"))

    assert middleware.before_agent({"messages": []}, None) is None


def test_middleware_uses_the_latest_question() -> None:
    """多轮对话里要看「这次问什么」，不是第一条。"""
    middleware = MemoryRecallMiddleware(store_with("优先曼牌"))
    state = {
        "messages": [HumanMessage("昨天问了库存"), HumanMessage("曼牌的件还有吗")],
    }

    update = middleware.before_agent(state, None)

    assert update is not None


def test_middleware_does_not_inject_twice() -> None:
    middleware = MemoryRecallMiddleware(store_with("下单默认现结"))
    first = middleware.before_agent({"messages": [HumanMessage("下单")]}, None)
    assert first is not None

    state = {"messages": [HumanMessage("下单"), *first["messages"]]}

    assert middleware.before_agent(state, None) is None


def test_memory_middleware_is_built_only_when_a_store_is_given() -> None:
    without = [type(item).__name__ for item in build_middlewares(DEFAULT_CONFIG)]
    with_memory = [
        type(item).__name__
        for item in build_middlewares(DEFAULT_CONFIG, memory=InMemoryMemoryStore())
    ]

    assert "MemoryRecallMiddleware" not in without
    assert with_memory[1] == "MemoryRecallMiddleware"


# ---------------------------------------------------------------- read_memory 工具


def test_read_memory_lists_recent_first_when_no_query() -> None:
    """「你还记得我说过什么吗」这类提问匹配不到关键词，只能按写入顺序回。"""
    store = InMemoryMemoryStore()
    memory_tools(store)[0].invoke({"text": "下单默认现结"})
    memory_tools(store)[0].invoke({"text": "优先曼牌"})

    text = memory_tools(store)[1].invoke({"query": ""})

    assert "优先曼牌" in text
    assert text.count("\n") == 1  # 新的在前


def test_read_memory_matches_by_keyword() -> None:
    store = InMemoryMemoryStore()
    remember = memory_tools(store)[0]
    remember.invoke({"text": "优先曼牌"})
    remember.invoke({"text": "供应商 4 号不要再用了"})

    text = memory_tools(store)[1].invoke({"query": "曼牌"})

    assert "曼牌" in text
    assert "供应商 4 号" not in text


def test_read_memory_with_nothing_stored() -> None:
    assert "还没有" in memory_tools(InMemoryMemoryStore())[1].invoke({"query": "曼牌"})


def test_read_memory_rejects_a_silly_limit() -> None:
    with pytest.raises(ParamError):
        memory_tools(InMemoryMemoryStore())[1].invoke({"query": "x", "limit": 99})


# ---------------------------------------------------------------- 按用户隔离


def test_recall_never_crosses_users() -> None:
    """A 的偏好不能出现在 B 的召回里——这是记忆层的底线，不是优化。"""
    store = InMemoryMemoryStore()
    store.remember("下单默认现结", user_id="alice")
    store.remember("优先曼牌", user_id="bob")

    assert [record.text for record in store.recall("默认", user_id="alice")] == ["下单默认现结"]
    assert [record.text for record in store.recall("默认", user_id="bob")] == []
    assert store.all(user_id="carol") == ()


def test_tools_read_the_user_from_the_contextvar() -> None:
    """身份来自请求作用域，不来自工具参数：模型无法冒用别人的记忆。"""
    store = InMemoryMemoryStore()
    remember, read = memory_tools(store)

    with use_user("alice"):
        remember.invoke({"text": "下单默认现结"})
    with use_user("bob"):
        assert "还没有" in read.invoke({"query": ""})

    with use_user("alice"):
        assert "现结" in read.invoke({"query": "默认"})
