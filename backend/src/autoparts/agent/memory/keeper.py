"""记忆读写门面（MemoryKeeper）。

每位用户只有两类文档：
    preferences  稳定偏好 + 最近提问/供应商 + remember 写的备注
    episode      每条会话一条摘要

中间件、工具都只通过它读写记忆：合并规则、淘汰规则、注入内容的裁剪都在这一个文件里，
调用点不需要知道「偏好是整份覆盖、备注按 key 去重、情节按线程幂等」这些细节。

对外只依赖 ``MemoryBackend`` 的 get/put/search/delete，测试可以用内存后端。
"""

from __future__ import annotations

import re
from collections.abc import Callable
from contextlib import suppress
from datetime import datetime
from functools import lru_cache
from typing import Any

from . import namespaces as ns
from .backend import MemoryBackend, MemoryEntry, _slug
from .config import DEFAULT_MEMORY_CONFIG, MemoryConfig

__all__ = ["NOTES_KEY", "STABLE_PREFERENCE_KEYS", "MemoryKeeper", "bigrams", "now_iso"]

#: 会进偏好字典并注入 system_prompt 的稳定偏好。
STABLE_PREFERENCE_KEYS = (
    "preferred_chart_type",
    "preferred_output",
    "preferred_currency",
    "preferred_language",
)

_PREFERENCE_LABELS = {
    "preferred_chart_type": "图表类型偏好",
    "preferred_output": "输出格式偏好",
    "preferred_currency": "计价货币偏好",
    "preferred_language": "回复语言偏好",
}

NOTES_KEY = "notes"

#: 旧库里的残留标记，只过滤不写入。
_INTERNAL_FLAG = "_legacy_folded"

#: 显式扫描上限：不能依赖后端的默认值，否则淘汰机制会静默失效。
_SCAN_MARGIN = 4
_SCAN_FLOOR = 500


def now_iso() -> str:
    """微秒级时间戳：同一秒内连续写入多条时要能排序（淘汰最旧靠它）。"""
    return datetime.now().isoformat(timespec="microseconds")


def _clip(text: str, limit: int) -> str:
    text = (text or "").strip().replace("\n", " ")
    if len(text) <= limit:
        return text
    return text[: max(0, limit - 1)] + "…"


def _merge_value(old: Any, new: Any, cap: int) -> Any:
    """合并偏好字段：列表取并集（新的在前、去重、限长），标量直接覆盖。"""
    if isinstance(old, list) or isinstance(new, list):
        merged: list[Any] = []
        for value in list(new if isinstance(new, list) else [new]) + list(
            old if isinstance(old, list) else [old]
        ):
            if value and value not in merged:
                merged.append(value)
        return merged[:cap]
    return new


def _value(entry: MemoryEntry | None) -> Any:
    return entry.value if entry is not None else None


def _stamp(doc: Any) -> str:
    """这条记忆**最后一次被写**的时间。

    ``created_at`` 是「这场会话什么时候开的」，同一 thread 幂等更新时刻意保留不动，
    所以它**不代表新鲜度**。拿它判断「最近做过什么」会把一个持续用了四个月的会话
    当成四个月前的旧事：既进不了注入窗口（age > warm_episode_days 被过滤），
    也是淘汰时第一个被删的。真值在 ``updated_at``。
    """
    if not isinstance(doc, dict):
        return ""
    return str(doc.get("updated_at") or doc.get("created_at") or "")


class MemoryKeeper:
    """一位用户的记忆管家。中间件、工具都只通过它读写记忆。"""

    def __init__(
        self,
        backend: MemoryBackend | None,
        user_id: str,
        config: MemoryConfig | None = None,
    ) -> None:
        self._backend = backend
        self.user_id = user_id or "default_user"
        self.config = config or DEFAULT_MEMORY_CONFIG
        # 后端异常被吞掉了（不能打断对话），这个标记告诉调用方结果不可信。
        self.degraded = False

    @property
    def available(self) -> bool:
        return self._backend is not None

    @property
    def _store(self) -> MemoryBackend:
        """已确认可用时的后端。调用点先查 ``available``，这里只做类型收窄。"""
        assert self._backend is not None  # noqa: S101 - 内部不变量，不是用户输入校验
        return self._backend

    # ============================================================
    # 偏好字典
    # ============================================================

    def load_preferences(self) -> dict[str, Any]:
        """读偏好字典。"""
        if not self.available:
            return {}
        try:
            raw = self._store.get(ns.preferences_ns(self.user_id), ns.PREFERENCES_KEY)
        except Exception:
            self.degraded = True
            return {}
        value = _value(raw)
        prefs = dict(value) if isinstance(value, dict) else {}
        prefs.pop(_INTERNAL_FLAG, None)
        return prefs

    def save_preferences(self, preferences: dict[str, Any]) -> bool:
        if not self.available:
            return False
        payload = {
            key: value for key, value in dict(preferences or {}).items() if key != _INTERNAL_FLAG
        }
        try:
            self._store.put(ns.preferences_ns(self.user_id), ns.PREFERENCES_KEY, payload)
        except Exception:
            return False
        return True

    def merge_preferences(self, updates: dict[str, Any]) -> dict[str, Any]:
        """合并偏好增量：先读、再合并、最后整体写回（不能拿增量直接覆盖）。"""
        if not self.available or not updates:
            return self.load_preferences()

        merged = self.load_preferences()
        for field, value in updates.items():
            if field == NOTES_KEY:
                continue
            if field == "recent_suppliers":
                cap = self.config.max_recent_suppliers
            elif field == "recent_queries":
                cap = self.config.max_recent_queries
            else:
                cap = 20
            merged[field] = _merge_value(merged.get(field), value, cap)
        self.save_preferences(merged)
        return merged

    # ============================================================
    # 显式写入（remember 工具）
    # ============================================================

    def remember(self, content: str, key: str = "", kind: str = "semantic") -> dict[str, Any]:
        """把一条内容写进偏好字典的 ``notes``；同一 ``key`` 覆盖旧值。"""
        content = (content or "").strip()
        if not self.available or not content:
            return {}

        key = (key or "").strip() or _slug(content)
        prefs = self.load_preferences()
        notes = [note for note in (prefs.get(NOTES_KEY) or []) if isinstance(note, dict)]
        notes = [note for note in notes if note.get("key") != key]
        notes.insert(
            0,
            {
                "key": key,
                "content": content,
                "kind": kind or "semantic",
                "created_at": now_iso(),
            },
        )
        prefs[NOTES_KEY] = notes[: self.config.max_notes]
        # 稳定偏好 key 同时落到顶层字段，注入时不依赖 notes
        if key in STABLE_PREFERENCE_KEYS:
            prefs[key] = content
        if not self.save_preferences(prefs):
            return {}
        return {"key": key, "content": content}

    # ============================================================
    # 情节摘要
    # ============================================================

    def add_episode(
        self,
        thread_id: str,
        *,
        goal: str = "",
        summary: str = "",
        task_type: str = "general",
        tags: list[str] | tuple[str, ...] | None = None,
        tools: list[str] | tuple[str, ...] | None = None,
    ) -> dict[str, Any] | None:
        """同一 thread 幂等写入一条情节摘要；条数超过上限时淘汰最旧的。"""
        if not self.available or not thread_id:
            return None

        doc = {
            "thread_id": thread_id,
            "goal": _clip(goal, 200),
            "summary": _clip(summary or goal or "（无摘要）", self.config.episode_summary_chars),
            "task_type": task_type or "general",
            "tags": sorted({str(tag) for tag in (tags or []) if tag}),
            "tools": [str(tool) for tool in (tools or [])][:20],
            "updated_at": now_iso(),
            "created_at": now_iso(),
        }
        key = f"{ns.EPISODIC_KEY_PREFIX}{thread_id}"
        try:
            existing = _value(self._store.get(ns.episodic_ns(self.user_id), key))
            if isinstance(existing, dict) and existing.get("created_at"):
                doc["created_at"] = existing["created_at"]
            self._store.put(ns.episodic_ns(self.user_id), key, doc)
        except Exception:
            return None

        self._trim_episodes()
        return doc

    def recent_episodes(
        self, days: int | None = None, now: datetime | None = None
    ) -> list[dict[str, Any]]:
        """按时间倒序返回最近的情节摘要（默认只看注入窗口内的）。"""
        limit_days = self.config.warm_episode_days if days is None else days
        return self._episodes(self._episodic_entries(), limit_days, now)

    def all_episodes(self, now: datetime | None = None) -> list[dict[str, Any]]:
        """全部情节摘要（不按天数过滤），供 read_memory 检索用。"""
        return self._episodes(self._episodic_entries(), None, now)

    def _episodes(
        self,
        entries: list[MemoryEntry],
        limit_days: int | None,
        now: datetime | None,
    ) -> list[dict[str, Any]]:
        now_dt = now or datetime.now()
        episodes: list[dict[str, Any]] = []
        for entry in entries:
            doc = entry.value
            if not isinstance(doc, dict) or not doc.get("summary"):
                continue
            age = _age_days(_stamp(doc), now_dt)
            if limit_days is not None and age is not None and age > limit_days:
                continue
            episodes.append(doc)
        episodes.sort(key=_stamp, reverse=True)
        return episodes

    def _episodic_entries(self) -> list[MemoryEntry]:
        limit = max(self.config.max_episodes * _SCAN_MARGIN, _SCAN_FLOOR)
        try:
            return list(self._store.search(ns.episodic_ns(self.user_id), limit=limit))
        except Exception:
            self.degraded = True
            return []

    def _trim_episodes(self) -> None:
        """超过 max_episodes 时删最旧的（替代原来的遗忘扫描）。"""
        entries = self._episodic_entries()
        if len(entries) <= self.config.max_episodes:
            return
        dated = [(_stamp(entry.value), entry) for entry in entries]
        dated.sort(key=lambda pair: pair[0], reverse=True)
        for _, entry in dated[self.config.max_episodes :]:
            with suppress(Exception):  # 删不掉只是多留一条，下次还会再试
                self._store.delete(ns.episodic_ns(self.user_id), entry.key)

    # ============================================================
    # 注入（system_prompt 段落）
    # ============================================================

    def build_warm_brief(self, now: datetime | None = None) -> str:
        """生成注入系统提示的记忆段落（只放高信号内容，体积有界）。"""
        if not self.available:
            return ""
        prefs = self.load_preferences()
        lines: list[str] = []

        for key in STABLE_PREFERENCE_KEYS:
            value = prefs.get(key)
            if value:
                lines.append(f"- {_PREFERENCE_LABELS.get(key, key)}：{value}")

        note_count = 0
        for note in prefs.get(NOTES_KEY) or []:
            if note_count >= 3:
                break
            if not isinstance(note, dict) or not note.get("content"):
                continue
            if note.get("key") in STABLE_PREFERENCE_KEYS:
                continue  # 已经作为稳定偏好注入过了，不重复
            note_count += 1
            lines.append(
                f"- 记住的{note.get('key') or '备注'}："
                f"{_clip(str(note['content']), self.config.warm_brief_chars)}"
            )

        for episode in self.recent_episodes(now=now)[: self.config.max_warm_episodes]:
            summary = _clip(str(episode.get("summary", "")), self.config.warm_brief_chars)
            lines.append(f"- 近期任务：{summary}")
        return "\n".join(lines)

    # ============================================================
    # 按需检索（read_memory 工具）
    # ============================================================

    def candidates(self) -> list[str]:
        """检索候选集：偏好、备注、情节拍平成文本。

        单独一个方法，是为了让评测能拿**同一份候选集**去比别的排序算法——
        候选不同的话，比的就不是检索算法了。
        """
        return [text for text, _ in self.ranked_candidates()]

    def ranked_candidates(self) -> list[tuple[str, int]]:
        """``(文本, 层级)``。层级只在**得分相同**时决定先后。

        偏好/备注是用户显式交代的规则（层级 0），情节摘要是系统自动生成的记录
        （层级 1）。同分时先给前者：用户说「安全库存按 30 天用量算」，
        自动摘要里那几十条「N 号仓安全库存按 X 天算」不该把它压下去。
        """
        tiers: list[tuple[str, int]] = []
        prefs = self.load_preferences()
        for key in STABLE_PREFERENCE_KEYS:
            if prefs.get(key):
                tiers.append((f"{_PREFERENCE_LABELS.get(key, key)}：{prefs[key]}", 0))
        for field in ("recent_queries", "recent_suppliers"):
            for value in prefs.get(field) or []:
                tiers.append((str(value), 0))
        for note in prefs.get(NOTES_KEY) or []:
            if isinstance(note, dict) and note.get("content"):
                tiers.append((str(note["content"]), 0))
        for episode in self.all_episodes():
            tiers.append((str(episode.get("summary") or ""), 1))

        seen: set[str] = set()
        unique: list[tuple[str, int]] = []
        for text, tier in tiers:
            if text and text not in seen:  # 同一内容可能在偏好和备注里各存一份
                seen.add(text)
                unique.append((text, tier))
        return unique

    def search(self, query: str, k: int | None = None) -> list[tuple[str, float]]:
        """二元组命中计数 + 词典/数字归一；不是 BM25。

        归一化（``_prepare``）做在两边上：查询和候选都先换成规范说法，
        这样「制动件」与「刹车片」、「五千」与「5000」才算同一个词。
        """
        if not self.available or not query:
            return []
        grams = bigrams(_prepare(query))
        if not grams:
            return []

        scored: list[tuple[str, float, int]] = []
        for text, tier in self.ranked_candidates():
            prepared = _prepare(text)
            hits = sum(1 for gram in grams if gram in prepared)
            if hits:
                scored.append((text, hits / len(grams), tier))
        # 同分时层级小的先（-tier 配上 reverse 就是层级升序）。
        scored.sort(key=lambda row: (row[1], -row[2]), reverse=True)
        return [(text, score) for text, score, _ in scored[: (k or self.config.retrieval_k)]]

    def search_text(
        self,
        query: str,
        k: int | None = None,
        *,
        on_result: Callable[[list[tuple[str, float]]], None] | None = None,
    ) -> str:
        """检索结果的文本形式。

        ``on_result`` 是给调用方埋点的钩子（要记「命中了几条/是不是空召回」）。
        不在这里直接调埋点：keeper 只依赖标准库，这是它能在没 langchain /
        pymongo 的环境里单独跑的前提。
        """
        hits = self.search(query, k=k)
        if on_result is not None:
            on_result(hits)
        if not hits:
            return "没有找到相关的历史记忆。"
        lines = [f"{index}. {_clip(text, 200)}" for index, (text, _) in enumerate(hits, 1)]
        return "检索到的历史记忆：\n" + "\n".join(lines)


# ---------------------------------------------------------------- 检索归一

#: 领域同义词 → 规范词。只收**通用说法**，不为评测用例定制：
#: 把「付款方式→现结/账期」这种专门为某条用例写的映射放进字典，
#: 召回率会好看，但那是把答案写进字典，真实用户换个说法照样失。
_SYNONYMS: dict[str, str] = {
    "制动件": "刹车片",
    "制动片": "刹车片",
    "刹车件": "刹车片",
    "供货商": "供应商",
    "供应商家": "供应商",
    "厂商": "供应商",
    "厂家": "供应商",
    "交货期": "交期",
    "货期": "交期",
    "单价": "价格",
    "报价": "价格",
    "存货": "库存",
    "库存安全线": "安全库存",
    "在库": "库存",
    "备货": "补货",
    "采买": "采购",
}

_CN_DIGITS = {"零": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4,
              "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}
_CN_UNITS = {"十": 10, "百": 100, "千": 1000}
#: 包含数字或单位的连续字符。只处理带单位、且不以「万」开头的段：
#: 否则「万一」「一起」这类普通词会被改成数字。
_CN_RUN = re.compile("[零一二三四五六七八九十百千万两]{2,}")
_WAN = re.compile(r"(\d+(?:\.\d+)?)万")
_THOUSANDS = re.compile(r"(?<=\d),(?=\d{3})")


def _cn_number(text: str) -> int | None:
    """「五千」「三十」「一百二十」→ 整数。解析失败返回 None。"""
    total = section = number = 0
    saw_unit = False
    for char in text:
        if char in _CN_DIGITS:
            number = _CN_DIGITS[char]
        elif char in _CN_UNITS:
            saw_unit = True
            section += (number or 1) * _CN_UNITS[char]
            number = 0
        elif char == "万":
            saw_unit = True
            total += (section + number) * 10000
            section = number = 0
        else:
            return None
    if not saw_unit:
        return None
    return total + section + number


def _numbers_only(text: str) -> str:
    """把数字写成同一个形状：`5,000` / `五千` / `1.2万` 都变成 `5000`/`12000`。"""
    if not text:
        return ""
    lowered = _THOUSANDS.sub("", text)
    lowered = _WAN.sub(lambda match: str(int(float(match.group(1)) * 10000)), lowered)

    def replace(match: re.Match[str]) -> str:
        run = match.group(0)
        if run.startswith("万"):
            return run  # 「万一」这种普通词
        value = _cn_number(run)
        return str(value) if value is not None else run

    return _CN_RUN.sub(replace, lowered)


def _synonyms_only(text: str) -> str:
    """同义词归一（长的优先，避免「制动件」被「制动」先吃掉）。"""
    if not text:
        return ""
    lowered = text.lower()
    for word in sorted(_SYNONYMS, key=len, reverse=True):
        if word in lowered:
            lowered = lowered.replace(word, _SYNONYMS[word])
    return lowered


@lru_cache(maxsize=4096)
def _prepare(text: str) -> str:
    """检索前的文本归一。词典 + 数字，两个都做。

    评测里的消融就是换掉这一个函数（``bench.py`` 临时替换成 ``_synonyms_only`` /
    ``_numbers_only`` / 恒等函数），所以这里不要做任何与文本无关的事。

    缓存是因为它**对每个候选每条查询各跑一次**：3000 条候选时这是检索的主要成本
    （实测 p50 5.2ms → 14.8ms）。纯函数、结果只依赖入参，按文本缓存即可；
    上限 4096 条，正好覆盖「一个用户几千条记忆」的量级。
    """
    return _numbers_only(_synonyms_only(text))


# ---------------------------------------------------------------- 工具函数


def bigrams(text: str) -> set[str]:
    """中英文混排的粗粒度切词：英文按单词、中文按二元组。

    不用分词器、不用向量：中文没有空格，二元组已经能覆盖大部分口语变体
    （「供应商」「应商名」共享同一个二元组），而记忆总量有上限，扫描成本可以忽略。
    """
    lowered = (text or "").lower()
    words = set(re.findall(r"[a-z0-9]{2,}", lowered))
    cjk = "".join(re.findall(r"[\u4e00-\u9fff]", lowered))
    return words | {cjk[index : index + 2] for index in range(len(cjk) - 1)}


def _age_days(stamp: Any, now: datetime) -> float | None:
    try:
        return max(0.0, (now - datetime.fromisoformat(str(stamp))).total_seconds() / 86400.0)
    except (TypeError, ValueError):
        return None
