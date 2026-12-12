"""长期记忆：写入、合并、检索、注入。

记忆最容易出的两类事故都在这测：**记错**（一次性数据被当成长期偏好）和**串号**
（A 看到了 B 的记忆）。召回打分则对「命中什么、不命中什么」逐条断言。
"""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta

import pytest
from langchain.agents.middleware import AgentMiddleware
from langchain_core.messages import AIMessage, SystemMessage

from autoparts.agent.harness.config import DEFAULT_CONFIG
from autoparts.agent.harness.middlewares import build_middlewares
from autoparts.agent.memory import (
    DEFAULT_MEMORY_CONFIG,
    InMemoryBackend,
    MemoryInjectionMiddleware,
    MemoryKeeper,
    MemoryUpdateMiddleware,
    MongoBackend,
    bigrams,
    episodic_ns,
    memory_tools,
    migrate_legacy_memories,
    preferences_ns,
)
from autoparts.agent.memory.middlewares import (
    DEFAULT_BRIEF,
    MAX_BRIEF_CHARS,
    WARM_MEMORY_SLOT,
    invalidate,
)
from autoparts.agent.request_scope import use_user
from autoparts.shared.errors import ParamError


@pytest.fixture(autouse=True)
def _clean_brief_cache() -> object:
    """注入缓存是模块级的：不清理的话，前一个用例的记忆会漏到下一个。"""
    from autoparts.agent.memory.middlewares import _BRIEF_CACHE

    _BRIEF_CACHE.clear()
    yield
    _BRIEF_CACHE.clear()


def keeper(
    backend: InMemoryBackend | None = None, user_id: str = "u1", **overrides: object
) -> MemoryKeeper:
    config = replace(DEFAULT_MEMORY_CONFIG, **overrides)  # type: ignore[arg-type]
    return MemoryKeeper(backend or InMemoryBackend(), user_id, config)


def keeper_with(
    *texts: str, user_id: str = "u1", backend: InMemoryBackend | None = None
) -> MemoryKeeper:
    store = keeper(backend, user_id=user_id)
    for text in texts:
        store.remember(text)
    return store


def tool(name: str, backend: InMemoryBackend, **overrides: object):
    """工具自己按 ContextVar 找用户，所以测试只给它存储和配置。"""
    config = replace(DEFAULT_MEMORY_CONFIG, **overrides)  # type: ignore[arg-type]
    return next(item for item in memory_tools(backend, config) if item.name == name)


# ---------------------------------------------------------------- 切词


def test_bigrams_ignore_whitespace() -> None:
    assert bigrams("刹车 片") == bigrams("刹车片") == {"刹车", "车片"}


def test_bigrams_of_short_text() -> None:
    assert bigrams("a") == set()
    assert bigrams("ab") == {"ab"}
    assert bigrams("") == set()


# ---------------------------------------------------------------- 写入与合并


def test_remember_stores_a_note_under_the_user_namespace() -> None:
    store = keeper()

    written = store.remember("下单默认现结")

    assert written["content"] == "下单默认现结"
    notes = store.load_preferences()["notes"]
    assert [note["content"] for note in notes] == ["下单默认现结"]
    assert notes[0]["kind"] == "semantic"


def test_remember_uses_the_key_as_the_merge_unit() -> None:
    """同一 key 再写一次是覆盖，不是追加：偏好只应该有一个当前值。"""
    store = keeper()

    store.remember("柱状图", key="preferred_chart_type")
    store.remember("折线图", key="preferred_chart_type")

    prefs = store.load_preferences()
    assert prefs["preferred_chart_type"] == "折线图"
    assert [note["content"] for note in prefs["notes"]] == ["折线图"]


def test_notes_are_capped() -> None:
    store = keeper(max_notes=2)

    store.remember("第一条")
    store.remember("第二条")
    store.remember("第三条")

    assert [note["content"] for note in store.load_preferences()["notes"]] == [
        "第三条",
        "第二条",
    ]


def test_merge_preferences_unions_lists_and_overwrites_scalars() -> None:
    store = keeper()

    store.merge_preferences({"recent_suppliers": ["博世"], "preferred_output": "table"})
    merged = store.merge_preferences({"recent_suppliers": ["曼牌"], "preferred_output": "json"})

    assert merged["recent_suppliers"] == ["曼牌", "博世"]
    assert merged["preferred_output"] == "json"


def test_preferences_never_cross_users() -> None:
    """同一份存储里，A 的记忆对 B 完全不可见（隔离靠命名空间，不靠过滤）。"""
    backend = InMemoryBackend()
    keeper_with("下单默认现结", user_id="alice", backend=backend)

    assert keeper_with(user_id="alice", backend=backend).search("下单") != []
    assert keeper_with(user_id="bob", backend=backend).search("下单") == []


# ---------------------------------------------------------------- 检索


def test_search_matches_shared_phrases() -> None:
    store = keeper_with("下单默认现结，不要账期", "刹车片只从博世进货")

    assert store.search("下单要不要账期")[0][0] == "下单默认现结，不要账期"


def test_search_is_empty_for_blank_query() -> None:
    assert keeper_with("下单默认现结").search("   ") == []


def test_search_respects_k() -> None:
    store = keeper_with("下单默认现结", "下单走审批", "下单找张三")

    assert len(store.search("下单", k=2)) == 2


def test_search_prefers_the_better_match() -> None:
    store = keeper_with("现结", "下单默认现结不要账期")

    assert store.search("下单默认现结")[0][0] == "下单默认现结不要账期"


def test_search_text_says_so_when_nothing_matches() -> None:
    assert "没有找到" in keeper_with("现结").search_text("飞机票")


# ---------------------------------------------------------------- 情节摘要


def test_episode_is_idempotent_per_thread() -> None:
    store = keeper()

    store.add_episode("thread-1", goal="查库存", summary="库存充足")
    store.add_episode("thread-1", goal="查库存", summary="库存不足")

    assert [doc["summary"] for doc in store.all_episodes()] == ["库存不足"]


def test_old_episodes_are_trimmed() -> None:
    store = keeper(max_episodes=2, warm_episode_days=3650)

    for index in range(4):
        store.add_episode(f"t{index}", goal=f"目标{index}", summary=f"结论{index}")

    assert len(store.all_episodes()) == 2


def seed_episode(
    store: MemoryKeeper,
    backend: InMemoryBackend,
    thread_id: str,
    *,
    opened: float,
    touched: float,
) -> None:
    """直接写一条情节，只为了把 created_at / updated_at 摆到指定天数之前。"""
    moment = datetime.now()
    backend.put(
        episodic_ns(store.user_id),
        f"ep_{thread_id}",
        {
            "thread_id": thread_id,
            "summary": thread_id,
            "created_at": (moment - timedelta(days=opened)).isoformat(timespec="microseconds"),
            "updated_at": (moment - timedelta(days=touched)).isoformat(timespec="microseconds"),
        },
    )


def test_a_long_running_thread_stays_in_the_brief() -> None:
    """四个月前开的会话，今天还在动：warm brief 必须看得到它。

    同一 thread 是幂等覆盖的，``created_at`` 会一直停在开会话那天。用它算新鲜度，
    一个天天在用的任务就永远进不了注入窗口——模型的表现是「接不上你正在做的事」。
    """
    backend = InMemoryBackend()
    store = keeper(backend)
    seed_episode(store, backend, "old-but-live", opened=120, touched=0)
    seed_episode(store, backend, "done-long-ago", opened=40, touched=40)

    brief = store.build_warm_brief()

    assert "old-but-live" in brief
    assert "done-long-ago" not in brief


def test_trimming_evicts_the_stalest_thread_not_the_oldest() -> None:
    """淘汰看的是「多久没动」，不是「什么时候开的」。

    否则天天在用的会话第一个被删，留下来的全是早就干完的。
    """
    backend = InMemoryBackend()
    store = keeper(backend, max_episodes=3, warm_episode_days=3650)
    seed_episode(store, backend, "live", opened=120, touched=0)
    for index in range(3):
        seed_episode(store, backend, f"cold{index}", opened=60, touched=60)

    store.add_episode("new", goal="新任务", summary="新任务")

    alive = {doc["thread_id"] for doc in store.all_episodes()}
    assert "live" in alive
    assert "new" in alive
    assert len(alive) == 3


# ---------------------------------------------------------------- 注入


def test_warm_brief_carries_stable_preferences_and_recent_tasks() -> None:
    store = keeper()
    store.remember("bar", key="preferred_chart_type")
    store.add_episode("t1", goal="查库存", summary="华东仓缺 3 个型号")

    brief = store.build_warm_brief()

    assert "图表类型偏好：bar" in brief
    assert "华东仓缺 3 个型号" in brief


def test_warm_brief_does_not_repeat_stable_preferences_as_notes() -> None:
    store = keeper()
    store.remember("bar", key="preferred_chart_type")

    assert store.build_warm_brief().count("bar") == 1


class FakeRequest:
    """够用的 ModelRequest 替身：只需要 system_message 和 override。"""

    def __init__(self, system_message: SystemMessage | None = None) -> None:
        self.system_message = system_message

    def override(self, *, system_message: SystemMessage | None = None) -> FakeRequest:
        return FakeRequest(system_message)


def inject(middleware: MemoryInjectionMiddleware, system: str = "你是采购助手") -> str:
    """跑一次 wrap_model_call，返回模型实际看到的系统提示。"""
    seen: dict[str, FakeRequest] = {}

    def handler(request: FakeRequest) -> str:
        seen["request"] = request
        return "answer"

    middleware.wrap_model_call(FakeRequest(SystemMessage(content=system)), handler)
    message = seen["request"].system_message
    assert message is not None
    assert isinstance(message.content, str)
    return message.content


def test_injection_goes_into_the_system_prompt() -> None:
    backend = InMemoryBackend()
    keeper(backend).remember("下单默认现结")

    with use_user("u1"):
        content = inject(MemoryInjectionMiddleware(backend))

    assert content.startswith("你是采购助手")
    assert "下单默认现结" in content


def test_injection_does_not_write_into_state() -> None:
    """注入内容不该进对话历史：进历史就会随轮次累积，且覆盖后旧文本仍在。"""
    backend = InMemoryBackend()
    keeper(backend).remember("下单默认现结")
    middleware = MemoryInjectionMiddleware(backend)

    with use_user("u1"):
        inject(middleware)

    # 只实现了 wrap_model_call/awrap_model_call：没有往 state 写消息的入口
    assert type(middleware).before_agent is AgentMiddleware.before_agent


def test_injection_uses_the_slot_when_the_prompt_has_one() -> None:
    backend = InMemoryBackend()
    keeper(backend).remember("下单默认现结")

    with use_user("u1"):
        content = inject(
            MemoryInjectionMiddleware(backend), system=f"固定提示{WARM_MEMORY_SLOT}结尾"
        )

    assert WARM_MEMORY_SLOT not in content
    assert content.startswith("固定提示")
    assert "下单默认现结" in content
    assert content.endswith("结尾")


def test_injection_shows_a_placeholder_for_empty_memory() -> None:
    """空记忆也给一句占位：什么都不给，模型会去调 read_memory 撞一次空。"""
    with use_user("u1"):
        content = inject(MemoryInjectionMiddleware(InMemoryBackend()))

    assert DEFAULT_BRIEF in content


def test_injection_without_a_backend_does_nothing() -> None:
    assert inject(MemoryInjectionMiddleware(None)) == "你是采购助手"


def test_injection_truncates_a_huge_brief() -> None:
    """逐条已截断，这里防的是「条数配置被调大」把系统提示撑爆。"""
    backend = InMemoryBackend()
    store = keeper(backend)
    for index in range(60):
        store.remember("长" * 190 + f"-{index}", key=f"note{index}")

    with use_user("u1"):
        content = inject(MemoryInjectionMiddleware(backend))

    assert len(content) <= 100 + MAX_BRIEF_CHARS + 60


def test_injection_cache_is_invalidated_on_write() -> None:
    """写完记忆还必须让注入缓存失效，否则新记忆要等 TTL 到期才出现。"""
    backend = InMemoryBackend()
    store = keeper(backend)
    store.remember("优先曼牌")
    middleware = MemoryInjectionMiddleware(backend)

    with use_user("u1"):
        first = inject(middleware)
        store.remember("下单默认现结")
        cached = inject(middleware)
        invalidate("u1")
        refreshed = inject(middleware)

    assert cached == first  # 命中缓存
    assert "下单默认现结" in refreshed


async def test_async_injection_also_rewrites_the_prompt() -> None:
    backend = InMemoryBackend()
    keeper(backend).remember("下单默认现结")
    middleware = MemoryInjectionMiddleware(backend)
    seen: dict[str, FakeRequest] = {}

    async def handler(request: FakeRequest) -> str:
        seen["request"] = request
        return "answer"

    with use_user("u1"):
        await middleware.awrap_model_call(FakeRequest(SystemMessage(content="你是助手")), handler)

    message = seen["request"].system_message
    assert message is not None
    assert "下单默认现结" in str(message.content)


# ---------------------------------------------------------------- 工具


def test_remember_tool_rejects_empty() -> None:
    remember = tool("remember", InMemoryBackend())

    with pytest.raises(ParamError):
        remember.invoke({"content": "   "})


def test_remember_tool_rejects_too_long() -> None:
    remember = tool("remember", InMemoryBackend(), max_note_chars=20)

    with pytest.raises(ParamError) as excinfo:
        remember.invoke({"content": "长" * 21})

    assert "太长" in str(excinfo.value)


def test_remember_tool_rejects_unknown_memory_type() -> None:
    remember = tool("remember", InMemoryBackend())

    with pytest.raises(ParamError) as excinfo:
        remember.invoke({"content": "下单默认现结", "memory_type": "episodic"})

    assert "semantic" in excinfo.value.hint


def test_remember_tool_writes_for_the_contextvar_user() -> None:
    backend = InMemoryBackend()
    remember = tool("remember", backend)

    with use_user("u1"):
        assert "已记住" in remember.invoke({"content": "下单默认现结"})

    assert keeper_with(user_id="u1", backend=backend).load_preferences() != {}
    assert keeper_with(user_id="u2", backend=backend).load_preferences() == {}


def test_read_memory_tool_returns_hits() -> None:
    backend = InMemoryBackend()
    keeper_with("下单默认现结，不要账期", backend=backend)
    read_memory = tool("read_memory", backend)

    with use_user("u1"):
        assert "下单默认现结" in read_memory.invoke({"query": "要不要账期"})
        assert "没有找到" in read_memory.invoke({"query": "飞机票"})


def test_read_memory_tool_clamps_a_silly_limit() -> None:
    backend = InMemoryBackend()
    keeper_with("下单默认现结", backend=backend)
    read_memory = tool("read_memory", backend)

    with use_user("u1"):
        assert "下单默认现结" in read_memory.invoke({"query": "下单", "limit": 9999})


# ---------------------------------------------------------------- 装配


def test_memory_middlewares_are_built_only_when_a_backend_is_given() -> None:
    without = build_middlewares(DEFAULT_CONFIG)
    with_memory = build_middlewares(DEFAULT_CONFIG, memory=InMemoryBackend())

    assert not any(isinstance(item, MemoryInjectionMiddleware) for item in without)
    assert not any(isinstance(item, MemoryUpdateMiddleware) for item in without)
    assert any(isinstance(item, MemoryInjectionMiddleware) for item in with_memory)
    assert isinstance(with_memory[-1], MemoryUpdateMiddleware)


def test_summarization_middleware_is_installed_only_with_a_model() -> None:
    """长会话不压缩就会撑爆上下文；没给模型时不装（否则装配处要先有 LLM 密钥）。"""
    from langchain.agents.middleware import SummarizationMiddleware

    from fakes import ScriptedChatModel

    model = ScriptedChatModel(responses=[AIMessage(content="ok")])

    without = build_middlewares(DEFAULT_CONFIG)
    with_summary = build_middlewares(DEFAULT_CONFIG, summarize_model=model)

    assert not any(isinstance(item, SummarizationMiddleware) for item in without)
    # 紧跟补洞中间件：摘要调用本身也要看到修好的历史
    assert isinstance(with_summary[1], SummarizationMiddleware)


# ---------------------------------------------------------------- 存储后端


def _matches(doc: dict[str, object], query: dict[str, object]) -> bool:
    """够用的查询匹配：等式 + ``$exists``（迁移过滤器用的是后者）。"""
    for key, value in query.items():
        if isinstance(value, dict) and "$exists" in value:
            if (key in doc) != bool(value["$exists"]):
                return False
        elif doc.get(key) != value:
            return False
    return True


class FakeCursor:
    """pymongo 的 find() 返回游标（有 limit/迭代），假实现必须同形。"""

    def __init__(self, docs: list[dict[str, object]]) -> None:
        self._docs = docs

    def limit(self, count: int) -> FakeCursor:
        self._docs = self._docs[:count]
        return self

    def __iter__(self):
        return iter(self._docs)


class FakeCollection:
    """够用的 pymongo 集合假实现：只覆盖记忆层用到的那几个方法。"""

    def __init__(self) -> None:
        self.docs: dict[str, dict[str, object]] = {}

    def find_one(self, query: dict[str, object]) -> dict[str, object] | None:
        if "_id" in query:
            return self.docs.get(str(query["_id"]))
        for doc in self.docs.values():
            if _matches(doc, query):
                return doc
        return None

    def update_one(
        self, query: dict[str, object], update: dict[str, object], upsert: bool = False
    ) -> None:
        doc = self.docs.setdefault(str(query["_id"]), {"_id": str(query["_id"])})
        doc.update(dict(update["$set"]))  # type: ignore[arg-type]

    def find(self, query: dict[str, object]) -> FakeCursor:
        return FakeCursor([doc for doc in self.docs.values() if _matches(doc, query)])

    def delete_one(self, query: dict[str, object]) -> None:
        self.docs.pop(str(query["_id"]), None)


def test_mongo_backend_round_trip() -> None:
    backend = MongoBackend(FakeCollection())

    backend.put(("user-preferences", "u1"), "preferences", {"preferred_output": "json"})

    entry = backend.get(("user-preferences", "u1"), "preferences")
    assert entry is not None
    assert entry.value == {"preferred_output": "json"}
    assert [item.key for item in backend.search(("user-preferences", "u1"))] == ["preferences"]

    backend.delete(("user-preferences", "u1"), "preferences")
    assert backend.get(("user-preferences", "u1"), "preferences") is None


def test_legacy_memories_are_folded_into_notes() -> None:
    """旧结构是「一条偏好一行」。直接换结构会让用户静默丢掉记过的东西。"""
    collection = FakeCollection()
    collection.docs["old-1"] = {"_id": "old-1", "user_id": "u1", "text": "下单默认现结"}

    assert migrate_legacy_memories(collection) == 1

    stored = collection.find_one({"_id": "/".join(preferences_ns("u1")) + "|preferences"})
    assert stored is not None
    assert [note["content"] for note in stored["value"]["notes"]] == ["下单默认现结"]  # type: ignore[index]
    assert "old-1" not in collection.docs


def test_legacy_migration_is_idempotent() -> None:
    collection = FakeCollection()
    collection.docs["old-1"] = {"_id": "old-1", "user_id": "u1", "text": "下单默认现结"}
    migrate_legacy_memories(collection)
    collection.docs["old-2"] = {"_id": "old-2", "user_id": "u1", "text": "下单默认现结"}

    assert migrate_legacy_memories(collection) == 0
    stored = collection.find_one({"_id": "/".join(preferences_ns("u1")) + "|preferences"})
    assert len(stored["value"]["notes"]) == 1  # type: ignore[index]
