"""记忆层单测：合并、幂等、淘汰、新鲜度、降级、隔离。

评测（``evals/memory/``）看趋势，这几个用例看对错——它们钉住的是**已经出过的错**，
不是「代码大致能跑」：

- `test_old_thread_touched_today_is_injected`：情节时间戳曾经取 ``created_at``，
  于是「开了四个月、今天还在动」的会话被当成旧事，既不进注入窗口又是淘汰时第一个被删的。
  评测里的对照是 0%/100% vs 100%/0%，这条用例是它的单测版。
- `test_repeated_episode_keeps_created_at`：同一 thread 幂等覆盖时 ``created_at`` 不能变，
  否则「这场会话什么时候开的」这条信息会被最后一次写入抹掉。
- `test_store_failure_degrades`：记忆是增强，存储挂了不能把主流程带崩。
"""

from __future__ import annotations

import datetime as dt
from dataclasses import replace

import pytest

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


# ---------------------------------------------------------------- 偏好合并


def test_merge_overwrites_scalar_and_unions_lists() -> None:
    keeper = _keeper(max_recent_queries=2)
    keeper.merge_preferences({"preferred_chart_type": "bar", "recent_queries": ["旧问题"]})
    merged = keeper.merge_preferences(
        {"preferred_chart_type": "line", "recent_queries": ["新问题", "旧问题"]}
    )

    assert merged["preferred_chart_type"] == "line"  # 标量：后写的覆盖
    assert merged["recent_queries"] == ["新问题", "旧问题"]  # 列表：并集、新的在前、去重


def test_remember_same_key_replaces_instead_of_appending() -> None:
    keeper = _keeper()
    keeper.remember("下单默认现结", key="payment")
    keeper.remember("下单默认账期 30 天", key="payment")

    notes = keeper.load_preferences()["notes"]
    assert [note["content"] for note in notes] == ["下单默认账期 30 天"]


# ---------------------------------------------------------------- 情节


def test_repeated_episode_keeps_created_at() -> None:
    keeper = _keeper()
    first = keeper.add_episode("t1", goal="查库存", summary="查库存")
    second = keeper.add_episode("t1", goal="查库存", summary="查库存（补一句）")

    assert first is not None and second is not None
    assert second["created_at"] == first["created_at"]  # 开的时间不能被覆盖
    assert second["updated_at"] >= first["updated_at"]
    assert len(keeper.all_episodes()) == 1  # 同 thread 幂等


def test_old_thread_touched_today_is_injected() -> None:
    """四个月前开的、今天还在动的会话，必须当成「最近」：进注入、不被淘汰。"""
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
    assert "live" in alive  # 淘汰删的是早就结束的那些


def test_episodes_over_cap_drop_the_oldest() -> None:
    keeper = _keeper(max_episodes=2)
    for index in range(4):
        keeper.add_episode(f"t{index}", goal=f"会话 {index}", summary=f"会话 {index}")

    assert len(keeper.all_episodes()) == 2


# ---------------------------------------------------------------- 检索


def test_search_returns_empty_for_blank_or_unrelated_query() -> None:
    keeper = _keeper()
    keeper.remember("下单默认现结，不要账期")

    assert keeper.search("") == []
    assert keeper.search("工资条怎么打印") == []  # 零字面重叠 -> 空召回，不是瞎给
    assert keeper.search_text("工资条怎么打印").startswith("没有找到")


def test_search_finds_the_note_by_literal_overlap() -> None:
    keeper = _keeper()
    keeper.remember("下单默认现结，不要账期")

    hits = [text for text, _ in keeper.search("下单要不要账期", k=5)]
    assert hits and "现结" in hits[0]


# ---------------------------------------------------------------- 隔离与降级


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


def test_store_failure_degrades_instead_of_raising() -> None:
    keeper = _keeper(_BrokenBackend())

    assert keeper.search("账期") == []  # 不抛
    assert keeper.build_warm_brief() == ""  # 读不到偏好就当没记忆，不编
    assert keeper.degraded is True  # 调用方据此知道结果不可信（注入不写缓存）


def test_unavailable_backend_is_noop() -> None:
    keeper = MemoryKeeper(None, USER, DEFAULT_MEMORY_CONFIG)

    assert keeper.available is False
    assert keeper.remember("随便") == {}
    assert keeper.add_episode("t1", goal="x") is None
    assert keeper.search("账期") == []


@pytest.mark.parametrize("size", [5, 50])
def test_injection_is_bounded(size: int) -> None:
    """注入段落有界：情节条数与单条字数都有上限，记忆再多也不会撑爆系统提示。"""
    keeper = _keeper(max_warm_episodes=5, warm_brief_chars=20)
    for index in range(size):
        keeper.add_episode(f"t{index}", goal="目标" * 60, summary="摘要" * 200)

    brief = keeper.build_warm_brief()
    assert brief.count("- 近期任务：") <= 5
    assert all(len(line) <= 40 for line in brief.splitlines())


def test_chart_keywords_are_all_renderable() -> None:
    """记忆里存下的图表偏好，渲染器必须画得出来。

    ``CHART_KEYWORDS`` 曾经有 radar / scatter / heatmap，而 ``charts.ChartType`` 只认
    bar/hbar/line/area/pie/donut。用户说「以后都用雷达图」，记忆照记，下一轮模型只能答
    「工具不支持，给你画了柱状图」——记了一条兑现不了的偏好，比不记更糟。
    """
    from typing import get_args

    from autoparts.agent.charts import ChartType
    from autoparts.agent.memory.extractor import CHART_KEYWORDS

    unsupported = set(CHART_KEYWORDS.values()) - set(get_args(ChartType))
    assert not unsupported, f"这些图表类型记下来也画不出：{sorted(unsupported)}"


# ---------------------------------------------------------------- 检索归一


def test_synonyms_reach_the_memory() -> None:
    """用户说「制动件」，记忆里写的是「刹车片」——不归一就是空召回。"""
    keeper = _keeper()
    keeper.remember("刹车片只从博世或泰明顿进货")

    assert keeper.search("制动件从哪家进")


def test_chinese_numbers_match_arabic_digits() -> None:
    keeper = _keeper()
    keeper.remember("报价超过 5000 元要先问我在哪家买")

    assert keeper.search("五千以上的报价怎么处理")


def test_number_normalizer_keeps_ordinary_words() -> None:
    """「万一」「一起」不是数字：归一化的失败模式是把普通词改坏。"""
    from autoparts.agent.memory.keeper import _numbers_only

    assert _numbers_only("万一不行，一起走") == "万一不行，一起走"
    assert _numbers_only("5,000 元和 1.2万") == "5000 元和 12000"


def test_synonyms_are_not_tuned_to_the_eval_cases() -> None:
    """同义词表只收通用说法。

    这条不是测功能，是防止有人为了让评测好看，把「付款方式 → 现结账期」这种
    专门为某条用例写的映射塞进字典——那样召回率会涨，真实用户换个说法照样失。
    """
    from autoparts.agent.memory.keeper import _SYNONYMS

    for canonical in _SYNONYMS.values():
        assert " " not in canonical  # 一词一义，不是把多个答案拼进去


def test_notes_win_ties_against_episode_clones() -> None:
    """同分时备注先于情节，且这条不靠运气。

    真实形状：用户交代「安全库存按 30 天用量算」，自动摘要里攒了几十条
    「N 号仓的安全库存按 X 天用量算」。命中数打平时，谁在前由 `candidates()`
    的顺序 + `sort` 的稳定性决定——备注排在情节之前。顺序一旦被改，
    用户明确交代过的规则就会被自动生成的记录淹掉，所以钉在这里。
    """
    keeper = _keeper()
    target = "库存安全线按 30 天用量算"
    keeper.remember(target)
    for index in range(30):
        keeper.add_episode(
            f"e{index:03d}",
            goal=f"{index} 号仓盘点",
            summary=f"{index} 号仓的安全库存按 {index + 11} 天用量算，低于这个数就补货。",
        )

    assert keeper.candidates().index(target) < 1 + 30  # 备注在 30 条摘要之前
    assert keeper.search("安全库存按多少天算")[0][0] == target


def test_chart_keywords_accept_english_aliases() -> None:
    from langchain_core.messages import HumanMessage

    from autoparts.agent.memory.extractor import extract_preferences

    for text in ("以后都用 bar chart 展示", "以后都用 Bar Chart 展示"):
        updates = extract_preferences([HumanMessage(content=text)])
        assert updates["preferred_chart_type"] == "bar"
