"""记忆层单测：合并、幂等、淘汰、新鲜度、降级、隔离。

评测看趋势，这里只钉住已经出过错的几条：时间戳取 updated_at、
同 thread 覆盖不抹 created_at、存储挂了不把主流程带崩、备注不被自动摘要淹掉。
"""

from __future__ import annotations

import datetime as dt
from dataclasses import replace

from autoparts.agent.memory import (
    DEFAULT_MEMORY_CONFIG,
    InMemoryBackend,
    MemoryKeeper,
    episodic_ns,
    preferences_ns,
)

USER = "u1"


def _keeper(backend: InMemoryBackend | None = None, **config: int) -> MemoryKeeper:
    return MemoryKeeper(
        backend if backend is not None else InMemoryBackend(),
        USER,
        replace(DEFAULT_MEMORY_CONFIG, **config),
    )


def _episode(thread_id: str, opened_days: float, touched_days: float) -> dict[str, object]:
    now = dt.datetime.now()
    stamp = lambda days: (now - dt.timedelta(days=days)).isoformat(timespec="microseconds")  # noqa: E731
    return {
        "thread_id": thread_id,
        "goal": f"会话 {thread_id}",
        "summary": f"会话 {thread_id}",
        "task_type": "general",
        "tags": [],
        "tools": [],
        "created_at": stamp(opened_days),
        "updated_at": stamp(touched_days),
    }


def test_preference_merge_and_remember_replace() -> None:
    keeper = _keeper(max_recent_queries=2)
    keeper.merge_preferences({"preferred_chart_type": "bar", "recent_queries": ["旧问题"]})
    merged = keeper.merge_preferences(
        {"preferred_chart_type": "line", "recent_queries": ["新问题", "旧问题"]}
    )
    assert merged["preferred_chart_type"] == "line"
    assert merged["recent_queries"] == ["新问题", "旧问题"]

    keeper.remember("下单默认现结", key="payment")
    keeper.remember("下单默认账期 30 天", key="payment")
    notes = keeper.load_preferences()["notes"]
    assert [note["content"] for note in notes] == ["下单默认账期 30 天"]


def test_episode_is_idempotent_and_capped() -> None:
    keeper = _keeper()
    first = keeper.add_episode("t1", goal="查库存", summary="查库存")
    second = keeper.add_episode("t1", goal="查库存", summary="查库存（补一句）")

    assert first is not None and second is not None
    assert second["created_at"] == first["created_at"]
    assert second["updated_at"] >= first["updated_at"]
    assert len(keeper.all_episodes()) == 1

    capped = _keeper(max_episodes=2)
    for index in range(4):
        capped.add_episode(f"t{index}", goal=f"会话 {index}", summary=f"会话 {index}")
    assert len(capped.all_episodes()) == 2


def test_old_thread_touched_today_is_injected() -> None:
    backend = InMemoryBackend()
    backend.put(episodic_ns(USER), "ep_live", _episode("live", opened_days=120, touched_days=0))
    for index in range(5):
        backend.put(
            episodic_ns(USER),
            f"ep_cold{index}",
            _episode(f"cold{index}", opened_days=40 + index, touched_days=40 + index),
        )

    keeper = _keeper(backend, warm_episode_days=7, max_episodes=3, max_warm_episodes=5)
    assert "会话 live" in keeper.build_warm_brief()

    keeper.add_episode("new", goal="新会话", summary="新会话")
    alive = {doc["thread_id"] for doc in keeper.all_episodes()}
    assert "live" in alive


def test_search_empty_for_unrelated_and_finds_literal_overlap() -> None:
    keeper = _keeper()
    keeper.remember("下单默认现结，不要账期")

    assert keeper.search("") == []
    assert keeper.search("工资条怎么打印") == []
    assert keeper.search_text("工资条怎么打印").startswith("没有找到")

    hits = [text for text, _ in keeper.search("下单要不要账期", k=5)]
    assert hits and "现结" in hits[0]


def test_two_users_do_not_see_each_other() -> None:
    backend = InMemoryBackend()
    MemoryKeeper(backend, "alice", DEFAULT_MEMORY_CONFIG).remember("alice 的约定")
    bob = MemoryKeeper(backend, "bob", DEFAULT_MEMORY_CONFIG)

    assert bob.load_preferences() == {}
    assert backend.get(preferences_ns("alice"), "preferences") is not None


class _BrokenBackend(InMemoryBackend):
    def search(self, namespace, *, limit: int = 100):
        raise RuntimeError("mongo down")

    def get(self, namespace, key):
        raise RuntimeError("mongo down")


def test_storage_failures_and_missing_backend_degrade_instead_of_raising() -> None:
    keeper = _keeper(_BrokenBackend())
    assert keeper.search("账期") == []
    assert keeper.build_warm_brief() == ""
    assert keeper.degraded is True

    unavailable = MemoryKeeper(None, USER, DEFAULT_MEMORY_CONFIG)
    assert unavailable.available is False
    assert unavailable.remember("随便") == {}
    assert unavailable.add_episode("t1", goal="x") is None
    assert unavailable.search("账期") == []


def test_injection_is_bounded() -> None:
    for size in (5, 50):
        keeper = _keeper(max_warm_episodes=5, warm_brief_chars=20)
        for index in range(size):
            keeper.add_episode(f"t{index}", goal="目标" * 60, summary="摘要" * 200)

        brief = keeper.build_warm_brief()
        assert brief.count("- 近期任务：") <= 5
        assert all(len(line) <= 40 for line in brief.splitlines())


def test_chart_keywords_are_all_renderable() -> None:
    from typing import get_args

    from langchain_core.messages import HumanMessage

    from autoparts.agent.charts import ChartType
    from autoparts.agent.memory.extractor import CHART_KEYWORDS, extract_preferences

    assert not (set(CHART_KEYWORDS.values()) - set(get_args(ChartType)))

    for text in ("以后都用 bar chart 展示", "以后都用 Bar Chart 展示"):
        updates = extract_preferences([HumanMessage(content=text)])
        assert updates["preferred_chart_type"] == "bar"


def test_synonyms_and_chinese_numbers_reach_the_memory() -> None:
    from autoparts.agent.memory.keeper import _SYNONYMS, _numbers_only

    for canonical in _SYNONYMS.values():
        assert " " not in canonical

    keeper = _keeper()
    keeper.remember("刹车片只从博世或泰明顿进货")
    assert keeper.search("制动件从哪家进")

    keeper.remember("报价超过 5000 元要先问我在哪家买")
    assert keeper.search("五千以上的报价怎么处理")

    assert _numbers_only("万一不行，一起走") == "万一不行，一起走"
    assert _numbers_only("5,000 元和 1.2万") == "5000 元和 12000"


def test_notes_win_ties_against_episode_clones() -> None:
    keeper = _keeper()
    target = "库存安全线按 30 天用量算"
    keeper.remember(target)
    for index in range(30):
        keeper.add_episode(
            f"e{index:03d}",
            goal=f"{index} 号仓盘点",
            summary=f"{index} 号仓的安全库存按 {index + 11} 天用量算，低于这个数就补货。",
        )

    assert keeper.candidates().index(target) < 1 + 30
    assert keeper.search("安全库存按多少天算")[0][0] == target
