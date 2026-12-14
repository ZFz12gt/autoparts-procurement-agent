"""记忆基准：一个命令，六张表，零模型调用。

单独一个文件，是因为 ``run.py``（召回）与 ``freshness.py``（新鲜度）各自只回答一个问题；
面试或复盘要的是「这套记忆值不值」的整体答卷，得把六件事放在一张纸上：

1. **写**：规则抽取的 precision / recall——该记的记没记，不该记的有没有瞎记（污染）；
2. **读**：现实现（字符二元组）vs BM25 基线——加一层检索值不值；
3. **新鲜度**：按 ``created_at`` 还是 ``updated_at`` 判新旧（ablation）；
4. **规模与延迟**：50 / 200 / 1000 / 3000 条时单次检索的 p50 / p95；
5. **上下文预算**：注入段落字数随记忆增长是否收敛（有界证明）；
6. **写入成本**：一轮抽取的耗时与模型调用次数。

全在内存后端上跑，随时可跑、不进 CI（见 ``evals/README.md``）：

    cd backend && ./.venv/Scripts/python.exe -m evals.memory.bench
    cd backend && ./.venv/Scripts/python.exe -m evals.memory.bench --json
"""

from __future__ import annotations

import argparse
import dataclasses
import datetime as dt
import json
import math
import statistics
import time
from collections import Counter
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

from autoparts.agent.memory import DEFAULT_MEMORY_CONFIG, InMemoryBackend, MemoryKeeper
from autoparts.agent.memory import keeper as keeper_module
from autoparts.agent.memory import namespaces as ns
from autoparts.agent.memory.extractor import extract_preferences
from autoparts.agent.memory.keeper import _prepare, bigrams
from autoparts.agent.memory.middlewares import MAX_BRIEF_CHARS

from .dataset import CASES, MEMORIES, TRACKED_FIELDS, WRITE_CASES, RecallCase, WriteCase

#: 用户正在办的会话数（与新鲜度场景一致）。
LIVE = 5
NEW = 5
USER = "bench"
SIZES: tuple[int, ...] = (50, 200, 500)
#: 延迟只看三个量级：线性关系一旦成立，再加两档也只是多跑几秒。
SCALE_SIZES: tuple[int, ...] = (200, 1000, 3000)
#: 预算只看两头：小库与满库，中间的收敛过程由构造保证。
BUDGET_SIZES: tuple[int, ...] = (5, 800)
#: 召回随库变大怎么变。
SCALE_RECALL_SIZES: tuple[int, ...] = (8, 50, 200, 500, 1000)
REPORT_PATH = Path(__file__).with_name("results") / "memory-baseline.json"

#: 后端工厂。默认内存；``--mongo`` 时换真 Mongo，每段一个空集合避免互相污染。
BackendFactory = Callable[[], Any]
_BACKEND: BackendFactory = InMemoryBackend


def _make_backend(mongo_uri: str) -> BackendFactory:
    """真 Mongo 后端。每个调用一个新集合：段与段之间必须真的互不可见。"""
    if not mongo_uri:
        return InMemoryBackend

    from pymongo import MongoClient

    from autoparts.agent.memory import MongoBackend

    client = MongoClient(mongo_uri, serverSelectionTimeoutMS=3000)
    client.admin.command("ping")  # 连不上就当场报，别等到测出来一个 0
    database = client["autoparts_eval"]

    def factory() -> Any:
        return MongoBackend(database[f"bench_{uuid4().hex[:10]}"])

    return factory


# ============================================================ 1. 写侧质量


def _messages(case: WriteCase) -> list[Any]:
    """把一条用例拼成 extractor 认的消息序列（不依赖 langchain）。"""
    messages: list[Any] = [SimpleNamespace(type="human", content=case.text)]
    if case.tool_args:
        messages.append(
            SimpleNamespace(
                type="ai",
                content="",
                tool_calls=[{"name": "supplier_query", "args": dict(case.tool_args)}],
            )
        )
    return messages


def _hit(expected: str, actual: Any) -> bool:
    """``recent_suppliers`` 是列表，判「包含」；其余字段判相等。"""
    if isinstance(actual, list):
        return expected in actual
    return str(actual) == expected


def write_quality(cases: Sequence[WriteCase] = WRITE_CASES) -> dict[str, Any]:
    """写侧：每个「(用例, 字段)」当作一个判定单元。

    - precision：写下去的偏好里，有多少是该写的（1 - 污染率）；
    - recall：该写下来的偏好里，规则抓到了多少（漏记成本）；
    - pollution：一条用例里出现了任何不该出现的偏好字段——用户能直接感知的那种错。
    """
    tp = fp = fn = 0
    polluted: list[str] = []
    missed: list[str] = []
    for case in cases:
        actual = extract_preferences(_messages(case))
        wrote = {f: actual[f] for f in TRACKED_FIELDS if actual.get(f)}
        for field in TRACKED_FIELDS:
            expected = case.expect.get(field)
            got = wrote.get(field)
            if expected is None and got is None:
                continue
            if expected is None and got is not None:
                fp += 1
                polluted.append(f"{case.text}→{field}={got}")
            elif expected is not None and got is None:
                fn += 1
                missed.append(f"{case.text}→{field}（{case.note or '漏记'}）")
            elif got is not None and _hit(expected, got):
                tp += 1
            else:
                fp += 1
                fn += 1
                polluted.append(f"{case.text}→{field}={got}（应为 {expected}）")
    precision = tp / (tp + fp) if tp + fp else 1.0
    recall = tp / (tp + fn) if tp + fn else 1.0
    negatives = sum(1 for case in cases if not case.expect)
    return {
        "cases": len(cases),
        "negative_cases": negatives,
        "judged": tp + fp + fn,
        "precision": round(precision, 3),
        "recall": round(recall, 3),
        "polluted_cases": len(polluted),
        "pollution_rate": round(len(polluted) / (len(cases) or 1), 3),
        "polluted": polluted,
        "missed": missed,
    }


# ============================================================ 2. 读侧与基线


def _grams_with_counts(text: str) -> Counter[str]:
    """BM25 要词频，所以这里不用 keeper 的集合版切词。"""
    lowered = (text or "").lower()
    counts: Counter[str] = Counter()
    for word in lowered.replace("，", " ").replace("。", " ").split():
        if len(word) >= 2:
            counts[word] += 1
    for chunk in lowered.split():
        cjk = "".join(ch for ch in chunk if "\u4e00" <= ch <= "\u9fff")
        for index in range(len(cjk) - 1):
            counts[cjk[index : index + 2]] += 1
    return counts


def bm25_rank(candidates: Sequence[str], query: str, k: int) -> list[str]:
    """BM25 基线（字符二元组，k1=1.5, b=0.75）。

    存在的意义是回答一个选择题：既然召回靠字面重叠，换成 BM25 是不是就够了？
    IDF 与长度归一化只能在「已经构成重叠」的候选之间重新排序，
    对「付款方式」vs「账期」这种零重叠的改写无能为力——那要换语义检索，成本另算。
    """
    # 与现实现同一套文本归一：这里只换打分（IDF + 长度归一），不换预处理。
    terms = _grams_with_counts(keeper_module._prepare(query))
    if not terms:
        return []
    docs = [_grams_with_counts(keeper_module._prepare(text)) for text in candidates]
    lengths = [sum(doc.values()) or 1 for doc in docs]
    average = statistics.fmean(lengths) if lengths else 1.0
    total = len(docs)
    df = {term: sum(1 for doc in docs if term in doc) for term in terms}
    scored: list[tuple[str, float]] = []
    for text, doc, length in zip(candidates, docs, lengths, strict=True):
        score = 0.0
        for term, weight in terms.items():
            frequency = doc.get(term, 0)
            if not frequency:
                continue
            idf = math.log(1 + (total - df[term] + 0.5) / (df[term] + 0.5))
            score += (
                weight
                * idf
                * frequency
                * 2.5
                / (frequency + 1.5 * (0.25 + 0.75 * length / average))
            )
        if score > 0:
            scored.append((text, score))
    scored.sort(key=lambda pair: pair[1], reverse=True)
    return [text for text, _ in scored[:k]]


def _candidates(keeper: MemoryKeeper) -> list[str]:
    """BM25 与现实现共用同一份候选集，否则比的不是检索而是候选。"""
    return keeper.candidates()


def _score(ranks: Sequence[int | None], empties: Sequence[bool]) -> dict[str, float]:
    """攒三个数：命中率、命中排名、以及「一条都没召回」的占比。

    ``empty_rate`` 单独数：一条都没召回和「召回了但没命中」是两种失败，
    修法也不同（前者缺字面重叠，后者排序/阈值问题）。
    """
    total = len(ranks) or 1
    return {
        "cases": len(ranks),
        "recall@5": round(sum(1 for rank in ranks if rank and rank <= 5) / total, 3),
        "mrr": round(sum(1 / rank for rank in ranks if rank) / total, 3),
        "empty_rate": round(sum(1 for flag in empties if flag) / total, 3),
    }


def _measure(
    keeper: MemoryKeeper, cases: Sequence[RecallCase], *, with_bm25: bool = True
) -> dict[str, Any]:
    """同一批用例，两种排序算法各跑一遍（同一份候选集）。"""
    candidates = _candidates(keeper) if with_bm25 else []
    bigram_ranks: list[int | None] = []
    bigram_empty: list[bool] = []
    bm25_ranks: list[int | None] = []
    bm25_empty: list[bool] = []
    for case in cases:
        hits = [text for text, _ in keeper.search(case.query, k=10)]
        bigram_empty.append(not hits)
        bigram_ranks.append(hits.index(case.expected) + 1 if case.expected in hits else None)
        if not with_bm25:
            continue
        ranked = bm25_rank(candidates, case.query, k=10)
        bm25_empty.append(not ranked)
        bm25_ranks.append(ranked.index(case.expected) + 1 if case.expected in ranked else None)
    return {
        "candidates": len(candidates),
        "bigram": _score(bigram_ranks, bigram_empty),
        "bm25": _score(bm25_ranks, bm25_empty) if with_bm25 else {},
        "bigram_misses": [
            case.query for case, rank in zip(cases, bigram_ranks, strict=True) if rank is None
        ],
        "empty_queries": [
            case.query for case, flag in zip(cases, bigram_empty, strict=True) if flag
        ],
        "bm25_misses": [
            case.query for case, rank in zip(cases, bm25_ranks, strict=with_bm25) if rank is None
        ],
    }


def retrieval_baselines(cases: Sequence[RecallCase] = CASES) -> dict[str, Any]:
    """同一份用例、同一份候选集，比较「现实现」与「BM25 基线」。"""
    keeper = MemoryKeeper(_BACKEND(), USER)
    for text in MEMORIES:
        keeper.remember(text)
    return _measure(keeper, cases)


#: 干扰项：与目标记忆**同域且共享字面**。
#: 拿无关句子当干扰项是自欺——二元组检索靠字面重叠排序，无关句子根本不会被选中。
#: 每个模板都带一个由 index 派生的唯一数字（``seq`` / ``code`` / ``limit``），
#: 否则模板参数取模之后再撞车，1000 条里只有 389 条是新的——规模测试就变成假的。
_FILLER_TEMPLATES = (
    "供应商 {seq} 号的账期是 {pay} 天，报价 {price} 元/件，交期 {lead} 天。",
    "零件 AP-{code} 上次采购 {qty} 件，单价 {price} 元，用于 {line} 号产线。",
    "与供应商约定了：单笔超过 {limit} 元要先问采购经理。",
    "{seq} 号仓的安全库存按 {days} 天用量算，低于这个数就补货。",
    "刹车片也可以从 {brand} 进货，单价比现供应商低 {price} 元，{seq} 号价比对过。",
    "采购单第 {seq} 单的创建人一般是 {name}，审批人按金额分档。",
)

_BRANDS = ("博世", "马勒", "电装", "辉门", "法雷奥")
_NAMES = ("李四", "王五", "赵六", "孙七", "周八")


def _filler(index: int) -> str:
    template = _FILLER_TEMPLATES[index % len(_FILLER_TEMPLATES)]
    return template.format(
        seq=index,
        code=1000 + index,
        limit=5000 + index * 100,
        pay=15 + (index * 7) % 45,
        price=10 + (index * 13) % 90,
        lead=3 + (index * 5) % 21,
        qty=5 + index % 40,
        line=index % 6,
        days=20 + index % 40,
        brand=_BRANDS[index % len(_BRANDS)],
        name=_NAMES[index % len(_NAMES)],
    )


def dataset_audit(
    cases: Sequence[RecallCase] = CASES, memories: Sequence[str] = MEMORIES
) -> dict[str, Any]:
    """数据集自检：用例本身对不对，是这套评测可信的前提。

    量四件事，都是「用例瞎凑」会出现的样子：
    - 死记忆：一条记忆没有任何用例去要它——那它压根没被测过；
    - 重复提问：同一条链路打两遍，等于加权；
    - 自问自答：期望答案原样出现在提问里，测的是复制不是召回；
    - 字面重叠率：与目标零重叠的才是真硬例；其余重叠率高，说明「本来就容易」。
      这个数不藏起来，读报告的人才知道 85% 里有多少是白送的。
    """
    overlaps: list[float] = []
    for case in cases:
        query_grams = bigrams(_prepare(case.query))
        shared = query_grams & bigrams(_prepare(case.expected))
        overlaps.append(len(shared) / len(query_grams) if query_grams else 0.0)
    return {
        "cases": len(cases),
        "memories": len(memories),
        "dead_memories": [text for text in memories if not any(c.expected == text for c in cases)],
        "duplicate_queries": sorted(
            query for query, count in Counter(case.query for case in cases).items() if count > 1
        ),
        "self_answering": [case.query for case in cases if case.query == case.expected],
        "zero_overlap": [
            case.query for case, value in zip(cases, overlaps, strict=True) if value == 0
        ],
        "overlap_median": round(statistics.median(overlaps), 3) if overlaps else 0.0,
        "overlaps": [
            {"query": case.query, "overlap": round(value, 3)}
            for case, value in zip(cases, overlaps, strict=True)
        ],
    }


def _seed_scale(keeper: MemoryKeeper, total: int) -> None:
    """8 条目标记忆进备注，其余进情节——就是线上的真实形状：备注小、情节长。"""
    for text in MEMORIES:
        keeper.remember(text)
    for index in range(max(0, total - len(MEMORIES))):
        text = _filler(index)
        keeper.add_episode(f"f{index:05d}", goal=text, summary=text)


#: 文本归一的消融臂。「两者」就是生产里跑的那一个。
_VARIANTS: tuple[tuple[str, Any], ...] = (
    ("baseline", lambda text: text),
    ("+同义词典", keeper_module._synonyms_only),
    ("+数字归一", keeper_module._numbers_only),
    ("两者（现）", keeper_module._prepare),
)


@contextmanager
def _prepare_as(function: Any) -> Iterator[None]:
    """临时换掉检索前的文本归一，量出每一项各自贡了多少。

    换的是模块级符号、调用点是运行时查表，所以测的是同一份 ``search`` 代码；
    复制一份 keeper 来对照的话，副本会随实现漂移，比的就不是同一套逻辑了。
    """
    original = keeper_module._prepare
    keeper_module._prepare = function
    try:
        yield
    finally:
        keeper_module._prepare = original


def retrieval_variants(
    sizes: Sequence[int] = (8, 200), cases: Sequence[RecallCase] = CASES
) -> list[dict[str, Any]]:
    """词典与数字归一各贡献了多少召回。零模型调用。"""
    rows: list[dict[str, Any]] = []
    for total in sizes:
        for name, function in _VARIANTS:
            with _prepare_as(function):
                config = dataclasses.replace(
                    DEFAULT_MEMORY_CONFIG, max_episodes=max(total, 200), max_notes=max(total, 20)
                )
                keeper = MemoryKeeper(_BACKEND(), USER, config)
                _seed_scale(keeper, total)
                measured = _measure(keeper, cases, with_bm25=False)
            rows.append(
                {
                    "memories": total,
                    "arm": name,
                    **measured["bigram"],
                    "misses": measured["bigram_misses"],
                }
            )
    return rows


def retrieval_at_scale(sizes: Sequence[int] = SCALE_RECALL_SIZES) -> list[dict[str, Any]]:
    """记忆从 8 条涨到 1000 条，召回会不会垮。

    「BM25 无收益」原本是在 8 条记忆上量的——候选只有 8 个时，怎么排都差不多。
    候选变多、干扰项共享字面时才是真正的考验，也才是 IDF 该开始起作用的地方。
    """
    rows: list[dict[str, Any]] = []
    for total in sizes:
        config = dataclasses.replace(
            DEFAULT_MEMORY_CONFIG, max_episodes=max(total, 200), max_notes=max(total, 20)
        )
        keeper = MemoryKeeper(_BACKEND(), USER, config)
        _seed_scale(keeper, total)
        measured = _measure(keeper, CASES)
        rows.append(
            {
                "memories": total,
                "candidates": measured["candidates"],
                "bigram": measured["bigram"],
                "bm25": measured["bm25"],
                "bigram_misses": measured["bigram_misses"],
            }
        )
    return rows


# ============================================================ 3. 新鲜度 ablation


def _stamp_by_created(doc: Any) -> str:
    """对照组：只看会话开的时间（修复前 keeper 的口径）。"""
    if not isinstance(doc, dict):
        return ""
    return str(doc.get("created_at") or "")


@contextmanager
def _stamp_as(function: Any) -> Iterator[None]:
    """临时换掉 keeper 的时间戳口径。

    ``_stamp`` 是模块级函数、调用点是运行时查表，所以换这一个符号就能跑出
    「如果当初按 created_at 判新旧」的结果。不复制一份 keeper 来做对照——
    复制的副本会随实现漂移，测出来的不是同一份代码。
    """
    original = keeper_module._stamp
    keeper_module._stamp = function
    try:
        yield
    finally:
        keeper_module._stamp = original


def _ts(now: dt.datetime, days: float) -> str:
    return (now - dt.timedelta(days=days)).isoformat(timespec="microseconds")


def _episode_doc(
    thread_id: str,
    opened: float,
    touched: float,
    now: dt.datetime,
    summary: str | None = None,
) -> dict[str, Any]:
    return {
        "thread_id": thread_id,
        "goal": f"会话 {thread_id}",
        "summary": summary or f"会话 {thread_id}",
        "task_type": "general",
        "tags": [],
        "tools": [],
        "created_at": _ts(now, opened),
        "updated_at": _ts(now, touched),
    }


def _freshness_case(size: int, now: dt.datetime) -> dict[str, float | int]:
    """5 个「四个月前开的、今天还在动」的会话 + 一堆早就结束的会话。"""
    config = dataclasses.replace(DEFAULT_MEMORY_CONFIG, max_episodes=size)
    backend = _BACKEND()
    namespace = ns.episodic_ns(USER)
    for index in range(LIVE):
        backend.put(
            namespace, f"ep_live{index}", _episode_doc(f"live{index}", 120 + index * 2, 0, now)
        )
    for index in range(size - LIVE):
        day = 30 + (index % 60)
        backend.put(namespace, f"ep_cold{index}", _episode_doc(f"cold{index}", day, day, now))

    brief = MemoryKeeper(backend, USER, config).build_warm_brief(now=now)
    in_brief = sum(1 for index in range(LIVE) if f"会话 live{index}" in brief)

    evicting = MemoryKeeper(backend, USER, config)
    for index in range(NEW):
        evicting.add_episode(f"new{index}", goal=f"新会话 {index}", summary=f"新会话 {index}")
    alive = {doc["thread_id"] for doc in evicting.all_episodes(now=now)}
    evicted = sum(1 for index in range(LIVE) if f"live{index}" not in alive)

    return {
        "size": size,
        "total": size + NEW,
        "live_in_brief": round(in_brief / LIVE, 3),
        "live_evicted": round(evicted / LIVE, 3),
    }


def freshness(sizes: Sequence[int] = SIZES) -> dict[str, Any]:
    now = dt.datetime.now()
    with _stamp_as(_stamp_by_created):
        before = [_freshness_case(size, now) for size in sizes]
    after = [_freshness_case(size, now) for size in sizes]
    return {"created_at": before, "updated_at": after}


# ============================================================ 4. 规模与延迟


def _seed_episodes(
    backend: InMemoryBackend, size: int, now: dt.datetime, summary: str | None = None
) -> None:
    namespace = ns.episodic_ns(USER)
    for index in range(size):
        day = 1 + (index % 400)
        backend.put(namespace, f"ep{index:05d}", _episode_doc(f"t{index}", day, day, now, summary))


def _percentile(values: Sequence[float], fraction: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    index = min(len(ordered) - 1, round(fraction * (len(ordered) - 1)))
    return ordered[index]


def scale_latency(sizes: Sequence[int] = SCALE_SIZES, repeats: int = 2) -> list[dict[str, Any]]:
    """单次检索要多久：直接决定「扫全量」能不能替代向量索引。"""
    now = dt.datetime.now()
    queries = [case.query for case in CASES]
    rows: list[dict[str, Any]] = []
    for size in sizes:
        config = dataclasses.replace(DEFAULT_MEMORY_CONFIG, max_episodes=size)
        backend = _BACKEND()
        _seed_episodes(backend, size, now)
        keeper = MemoryKeeper(backend, USER, config)
        visible = len(keeper.all_episodes(now=now))

        search_ms: list[float] = []
        for _ in range(repeats):
            for query in queries:
                started = time.perf_counter()
                keeper.search(query, k=5)
                search_ms.append((time.perf_counter() - started) * 1000)

        brief_ms: list[float] = []
        for _ in range(repeats):
            started = time.perf_counter()
            keeper.build_warm_brief(now=now)
            brief_ms.append((time.perf_counter() - started) * 1000)

        rows.append(
            {
                "episodes_written": size,
                "episodes_visible": visible,
                "searches": len(search_ms),
                "search_p50_ms": round(statistics.median(search_ms), 2),
                "search_p95_ms": round(_percentile(search_ms, 0.95), 2),
                "brief_p50_ms": round(statistics.median(brief_ms), 2),
            }
        )
    return rows


# ============================================================ 5. 注入预算


#: 真实长度的种子：备注顶到 200 字上限、情节摘要顶到 400 字上限。
#: 用「约定 1：超过 5001 元要审批」那种短句会把注入预算测成一个与线上无关的数。
_LONG_NOTE = (
    "超过五千元的报价要先问我在哪家买，并附三家供应商的报价单、交期与账期对比，"
    "最后由部门经理审批；跨月订单还要确认库存和在途数量。"
)
_LONG_EPISODE = (
    "目标：对比宁波三家供应商的密封件报价与交期。结论：报价最低的是 4 号，但账期只有 15 天；"
    "按 30 天账期折算综合成本后 7 号更便宜，建议下一单走 7 号并锁定 20 天交期。"
)


def injection_budget(sizes: Sequence[int] = BUDGET_SIZES) -> list[dict[str, Any]]:
    """注入段落随记忆增长是否收敛。用户每轮都在付这份 token。

    按**最坏情况**种：每条备注 200 字、每条情节摘要 400 字，都顶到各自上限，
    这样跑出来的才是「最多能注入多少」，而不是「我数据集刚好多短」。
    """
    now = dt.datetime.now()
    note_text = (_LONG_NOTE * 4)[: DEFAULT_MEMORY_CONFIG.max_note_chars]
    episode_text = (_LONG_EPISODE * 8)[: DEFAULT_MEMORY_CONFIG.episode_summary_chars]
    rows: list[dict[str, Any]] = []
    for size in sizes:
        config = dataclasses.replace(DEFAULT_MEMORY_CONFIG, max_episodes=max(size, 200))
        backend = _BACKEND()
        _seed_episodes(backend, size, now, episode_text)
        keeper = MemoryKeeper(backend, USER, config)
        # 四个稳定偏好全部命中，才是“每一段都写满”的真实天花板。
        keeper.merge_preferences(
            {
                "preferred_chart_type": "bar",
                "preferred_output": "markdown",
                "preferred_currency": "CNY",
                "preferred_language": "zh",
            }
        )
        for index in range(size):
            keeper.remember(f"约定 {index}：{note_text}", key=f"rule{index}")
        brief = keeper.build_warm_brief(now=now)
        rows.append(
            {
                "episodes": size,
                "notes": size,
                "brief_chars": len(brief),
                "brief_lines": len([line for line in brief.splitlines() if line.strip()]),
                "memo_chars": size * (len(note_text) + len(episode_text)),
                "cap_chars": MAX_BRIEF_CHARS,
            }
        )
    return rows


# ============================================================ 6. 写入成本


def write_cost(repeats: int = 20) -> dict[str, Any]:
    """一轮对话的抽取耗时。模型调用次数是 0，这是它顶替 LLM 抽取的全部理由。"""
    samples: list[float] = []
    messages: list[Any] = []
    for case in WRITE_CASES:
        messages.extend(_messages(case))
    for _ in range(repeats):
        started = time.perf_counter()
        extract_preferences(messages)
        samples.append((time.perf_counter() - started) * 1000)
    return {
        "turns": len(WRITE_CASES),
        "messages_per_turn": round(len(messages) / len(WRITE_CASES), 1),
        "extract_p50_ms": round(statistics.median(samples), 3),
        "extract_p95_ms": round(_percentile(samples, 0.95), 3),
        "model_calls_per_turn": 0,
    }


# ============================================================ 输出


def run() -> dict[str, Any]:
    return {
        "write": write_quality(),
        "audit": dataset_audit(),
        "retrieval": retrieval_baselines(),
        "retrieval_scale": retrieval_at_scale(),
        "retrieval_variants": retrieval_variants(),
        "freshness": freshness(),
        "scale": scale_latency(),
        "budget": injection_budget(),
        "cost": write_cost(),
    }


def _print(report: dict[str, Any]) -> None:
    write = report["write"]
    print("## 1. 写侧（规则抽取，零模型调用）")
    print(
        f"  用例 {write['cases']} 条（含 {write['negative_cases']} 条不该记）/ "
        f"判定 {write['judged']} 个字段："
        f"precision {write['precision']:.0%}，recall {write['recall']:.0%}，"
        f"污染用例 {write['polluted_cases']} 条（{write['pollution_rate']:.0%}）"
    )
    for item in write["polluted"]:
        print(f"    污染：{item}")
    for item in write["missed"]:
        print(f"    漏记：{item}")

    retrieval = report["retrieval"]
    audit = report["audit"]
    print(f"\n## 2. 读侧（候选 {retrieval['candidates']} 条）")
    print(
        f"  数据集自检：{audit['cases']} 条提问 / {audit['memories']} 条记忆；"
        f"死记忆 {len(audit['dead_memories'])}、重复提问 {len(audit['duplicate_queries'])}、"
        f"自问自答 {len(audit['self_answering'])}；"
        f"零字面重叠 {len(audit['zero_overlap'])} 条，"
        f"重叠率中位数 {audit['overlap_median']:.0%}"
    )
    print(f"  {'检索':<10}{'R@5':>7}{'MRR':>8}{'空召回':>8}")
    for name, label in (("bigram", "字符二元组"), ("bm25", "BM25")):
        row = retrieval[name]
        print(f"  {label:<10}{row['recall@5']:>7.0%}{row['mrr']:>8.3f}{row['empty_rate']:>8.0%}")
    if retrieval["empty_queries"]:
        print(f"  空召回（与任何记忆都零字面重叠）：{'、'.join(retrieval['empty_queries'])}")

    print("\n  词典与数字归一各贡献多少（同一份 search，只换预处理）：")
    print(f"  {'改进项':<12}{'8 条库 R@5':>11}{'MRR':>8}{'200 条库 R@5':>13}{'MRR':>8}")
    by_arm: dict[str, dict[int, dict[str, Any]]] = {}
    for row in report["retrieval_variants"]:
        by_arm.setdefault(row["arm"], {})[row["memories"]] = row
    for arm in (arm for arm, _ in _VARIANTS):
        cells = by_arm.get(arm, {})
        small, large = cells.get(8), cells.get(200)
        if not small or not large:
            continue
        print(
            f"  {arm:<12}{small['recall@5']:>11.0%}{small['mrr']:>8.3f}"
            f"{large['recall@5']:>13.0%}{large['mrr']:>8.3f}"
        )

    print("\n  记忆变多之后（干扰项与目标同域、共享字面）：")
    print(
        f"  {'记忆条数':>8}{'候选':>6}  {'bigram R@5':>11}{'MRR':>7}{'空召回':>7}"
        f"  {'BM25 R@5':>9}{'MRR':>7}"
    )
    for row in report["retrieval_scale"]:
        bigram, bm25 = row["bigram"], row["bm25"]
        print(
            f"  {row['memories']:>8}{row['candidates']:>6}  "
            f"{bigram['recall@5']:>11.0%}{bigram['mrr']:>7.3f}{bigram['empty_rate']:>7.0%}"
            f"  {bm25['recall@5']:>9.0%}{bm25['mrr']:>7.3f}"
        )

    print("\n## 3. 新鲜度（持续在办的会话会不会被当旧事）")
    print("    会话数  口径              注入命中    淘汰误杀")
    for arm, label in (("created_at", "created_at"), ("updated_at", "updated_at（现）")):
        for case in report["freshness"][arm]:
            print(
                f"    {case['size']:>6}  {label:<14}{case['live_in_brief']:>8.0%}"
                f"{case['live_evicted']:>12.0%}"
            )

    print("\n## 4. 规模与延迟（内存后端）")
    print(f"  {'写入':>6}{'可见':>6}{'检索p50':>10}{'检索p95':>10}{'注入p50':>10}")
    for row in report["scale"]:
        print(
            f"  {row['episodes_written']:>6}{row['episodes_visible']:>6}"
            f"{row['search_p50_ms']:>9.2f}ms{row['search_p95_ms']:>9.2f}ms"
            f"{row['brief_p50_ms']:>9.2f}ms"
        )

    print("\n## 5. 注入预算（每轮都要付的 token，按最坏情况：备注 200 字 / 情节 400 字）")
    print(f"  {'情节':>6}{'备注':>6}{'注入字数':>10}{'行数':>6}{'语料字数':>10}{'硬顶':>8}")
    for row in report["budget"]:
        print(
            f"  {row['episodes']:>6}{row['notes']:>6}{row['brief_chars']:>10}"
            f"{row['brief_lines']:>6}{row['memo_chars']:>10}{row['cap_chars']:>8}"
        )

    cost = report["cost"]
    print("\n## 6. 写侧成本")
    print(
        f"  单轮抽取 p50 {cost['extract_p50_ms']:.3f} ms / p95 {cost['extract_p95_ms']:.3f} ms，"
        f"模型调用 {cost['model_calls_per_turn']} 次"
    )


def main() -> None:
    parser = argparse.ArgumentParser(description="记忆基准（六张表）")
    parser.add_argument("--json", action="store_true", help="只输出 JSON")
    parser.add_argument("--no-save", action="store_true", help="不写 results/memory-baseline.json")
    parser.add_argument(
        "--mongo",
        default="",
        help="用真 MongoDB 跑（如 mongodb://127.0.0.1:27017），默认内存后端",
    )
    args = parser.parse_args()

    global _BACKEND  # 评测脚本：一个进程只跑一种后端
    _BACKEND = _make_backend(args.mongo)
    suffix = "" if not args.mongo else "-mongo"

    report = run()
    report["backend"] = "mongo" if args.mongo else "memory"
    if not args.no_save:
        path = REPORT_PATH.with_name(f"memory-baseline{suffix}.json")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return
    _print(report)
    if not args.no_save:
        print(f"\n已写入 {path}")


if __name__ == "__main__":
    main()
