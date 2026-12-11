"""记忆抽取：只记稳定的长期偏好，别把一次性的业务数据写进去。

抽取是纯规则、零模型调用，所以每条规则都可以直接断言。宁可漏记也不能瞎记：
记错一条会在之后每一轮里被引用一次。
"""

from __future__ import annotations

import pytest
from langchain_core.messages import AIMessage, HumanMessage

from autoparts.agent.memory import (
    InMemoryBackend,
    MemoryKeeper,
    MemoryUpdateMiddleware,
    extract_preferences,
    summarize_episode,
)
from autoparts.agent.request_scope import use_user


def run_turn(backend: InMemoryBackend, *texts: str) -> None:
    messages: list[object] = []
    for text in texts:
        messages.extend([HumanMessage(content=text), AIMessage(content="好的")])
    MemoryUpdateMiddleware(backend).after_agent({"messages": messages}, None)


# ---------------------------------------------------------------- 偏好


def test_extracts_a_chart_preference() -> None:
    assert (
        extract_preferences([HumanMessage(content="以后图表都用折线图")])["preferred_chart_type"]
        == "line"
    )


def test_extracts_output_currency_and_language() -> None:
    updates = extract_preferences(
        [HumanMessage(content="以后输出用表格，金额按美元结算，回复用英文")]
    )

    assert updates["preferred_output"] == "table"
    assert updates["preferred_currency"] == "USD"
    assert updates["preferred_language"] == "en"


def test_ignores_a_negated_clause() -> None:
    """「不要饼图」不是「喜欢饼图」——否定子句里的关键词不能写进记忆。"""
    updates = extract_preferences([HumanMessage(content="以后不要饼图，用柱状图")])

    assert updates["preferred_chart_type"] == "bar"


def test_a_pure_negation_writes_nothing() -> None:
    assert "preferred_chart_type" not in extract_preferences([HumanMessage(content="以后不要饼图")])


def test_ignores_a_one_off_business_query() -> None:
    """「库存还有 12 件」会过期，记下来之后每轮都在引用错的数字。"""
    updates = extract_preferences([HumanMessage(content="库存还有 12 件吗")])

    assert "preferred_chart_type" not in updates
    assert "preferred_output" not in updates


def test_collects_recent_queries_newest_first() -> None:
    updates = extract_preferences(
        [HumanMessage(content="查一下刹车片"), HumanMessage(content="再查一下滤芯")]
    )

    assert updates["recent_queries"] == ["再查一下滤芯", "查一下刹车片"]


def test_collects_suppliers_from_tool_arguments() -> None:
    """工具参数里的供应商名比正则可靠，优先用它。"""
    messages = [
        HumanMessage(content="帮我看看这几家"),
        AIMessage(
            content="",
            tool_calls=[{"name": "supplier_query", "args": {"supplier_name": "博世"}, "id": "1"}],
        ),
    ]

    assert extract_preferences(messages)["recent_suppliers"] == ["博世"]


def test_falls_back_to_a_name_pattern_without_tool_calls() -> None:
    updates = extract_preferences([HumanMessage(content="钱江摩托供应商最近怎么样")])

    assert "钱江摩托" in updates["recent_suppliers"]


# ---------------------------------------------------------------- 情节


def test_summary_keeps_the_goal_and_the_conclusion() -> None:
    digest = summarize_episode(
        [
            HumanMessage(content="华东仓的刹车片还够不够"),
            AIMessage(content="够用 20 天"),
        ]
    )

    assert digest["goal"] == "华东仓的刹车片还够不够"
    assert "够用 20 天" in digest["summary"]


def test_summary_classifies_the_task_type() -> None:
    digest = summarize_episode(
        [HumanMessage(content="查一下刹车片库存")],
        task_types={"inventory": ["库存"], "order": ["下单"]},
    )

    assert digest["task_type"] == "inventory"


def test_summary_records_the_tools_that_were_used() -> None:
    digest = summarize_episode(
        [
            HumanMessage(content="查一下库存"),
            AIMessage(
                content="",
                tool_calls=[{"name": "inventory_check", "args": {}, "id": "1"}],
            ),
        ]
    )

    assert digest["tools"] == ["inventory_check"]


# ---------------------------------------------------------------- 中间件


def test_middleware_merges_preferences_into_the_store() -> None:
    backend = InMemoryBackend()

    with use_user("u1"):
        run_turn(backend, "以后图表都用柱状图")

    prefs = MemoryKeeper(backend, "u1").load_preferences()
    assert prefs["preferred_chart_type"] == "bar"


def test_middleware_does_not_double_write_the_same_preference() -> None:
    """同一句偏好说十遍，不该变成十条。合并规则保证只有一个当前值。"""
    backend = InMemoryBackend()

    with use_user("u1"):
        run_turn(backend, "以后图表都用柱状图")
        run_turn(backend, "以后图表都用柱状图")

    prefs = MemoryKeeper(backend, "u1").load_preferences()
    assert prefs["preferred_chart_type"] == "bar"
    assert prefs["recent_queries"] == ["以后图表都用柱状图"]


def test_middleware_ignores_assistant_messages() -> None:
    """助手自己说「以后都这样」不算用户的偏好。"""
    backend = InMemoryBackend()
    middleware = MemoryUpdateMiddleware(backend)

    with use_user("u1"):
        middleware.after_agent({"messages": [AIMessage(content="以后图表都用饼图")]}, None)

    assert MemoryKeeper(backend, "u1").load_preferences() == {}


def test_middleware_archives_an_episode_when_a_thread_is_known(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """有了 thread_id 才归档：没有它就无法幂等，只会写出重复摘要。"""
    monkeypatch.setattr(
        "autoparts.agent.memory.middlewares.current_thread_id", lambda _runtime=None: "t1"
    )
    backend = InMemoryBackend()
    middleware = MemoryUpdateMiddleware(backend)
    state = {
        "messages": [
            HumanMessage(content="华东仓的刹车片还够不够"),
            AIMessage(
                content="",
                tool_calls=[{"name": "inventory_warning", "args": {}, "id": "1"}],
            ),
            AIMessage(content="够用 20 天"),
        ]
    }

    with use_user("u1"):
        middleware._consume(state, None)

    episodes = MemoryKeeper(backend, "u1").all_episodes()
    assert len(episodes) == 1
    assert episodes[0]["thread_id"] == "t1"
    assert "够用 20 天" in episodes[0]["summary"]


def test_middleware_without_a_thread_id_archives_nothing() -> None:
    backend = InMemoryBackend()
    middleware = MemoryUpdateMiddleware(backend)
    state = {"messages": [HumanMessage(content="查一下库存"), AIMessage(content="有货")]}

    with use_user("u1"):
        middleware._consume(state, None)

    assert MemoryKeeper(backend, "u1").all_episodes() == []


def test_middleware_skips_chit_chat() -> None:
    """闲聊不占情节位：只存 200 条，问候会把真正干过活的摘要挤出去。"""
    backend = InMemoryBackend()
    middleware = MemoryUpdateMiddleware(backend)
    state = {"messages": [HumanMessage(content="你好"), AIMessage(content="你好，需要什么？")]}

    with use_user("u1"):
        middleware._consume(state, None)

    assert MemoryKeeper(backend, "u1").all_episodes() == []
