"""情节记忆的「新鲜度」实验：一个长期在办的会话，会不会被当成旧事？

场景：一位采购员有 N 个会话。其中 5 个是**持续在办**的（四个月前开的，今天还在动），
其余是早就结束的。测两件事，都直接对应用户能感知到的行为：

- ``live_in_brief``：正在办的会话有没有进系统提示。为 0 就是「模型接不上你正在做的事」。
- ``live_evicted``：新会话进来触发淘汰时，被删掉的是不是正在办的那些。为 1 就是
  「你天天用的记录，最先被系统扔掉，留下一堆早就干完的」。

两组指标都随数据规模变化（条数越多、淘汰越频繁），所以按 50 / 200 / 500 三个规模各跑一遍。

零模型调用，随时可跑：``python -m evals.memory.freshness``
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
from dataclasses import replace
from typing import Any

from autoparts.agent.memory import DEFAULT_MEMORY_CONFIG, InMemoryBackend, MemoryKeeper
from autoparts.agent.memory import namespaces as ns

from .run import evaluate

#: 用户正在办的会话数。等于 ``max_warm_episodes`` 默认值，所以「全部进提示」是可达的。
LIVE = 5
#: 为了触发淘汰而新开的会话数。
NEW = 5
#: 规模的默认档位。
SIZES: tuple[int, ...] = (50, 200, 500)

USER = "eval"


def _ts(now: dt.datetime, days: float) -> str:
    return (now - dt.timedelta(days=days)).isoformat(timespec="microseconds")


def _episode(
    thread_id: str, opened_days: float, touched_days: float, now: dt.datetime
) -> dict[str, Any]:
    """一条情节文档。``opened_days`` 是会话创建时间，``touched_days`` 是最后一次动它。"""
    return {
        "thread_id": thread_id,
        "goal": f"会话 {thread_id}",
        "summary": f"会话 {thread_id}",
        "task_type": "general",
        "tags": [],
        "tools": [],
        "created_at": _ts(now, opened_days),
        "updated_at": _ts(now, touched_days),
    }


def _seed(backend: InMemoryBackend, size: int, now: dt.datetime) -> None:
    """铺满 ``size`` 条历史情节：5 条持续在办 + 其余早就结束。"""
    namespace = ns.episodic_ns(USER)
    for index in range(LIVE):
        # 四个月前开的，今天刚动过 —— 这在真实使用里就是「一直在办的采购单」
        backend.put(
            namespace,
            f"ep_live{index}",
            _episode(f"live{index}", 120 + index * 2, 0, now),
        )
    for index in range(size - LIVE):
        # 早就结束：开和最后一次动是同一天
        day = 30 + (index % 60)
        backend.put(namespace, f"ep_cold{index}", _episode(f"cold{index}", day, day, now))


def _cold_count(size: int) -> int:
    return size - LIVE


def run_case(size: int, now: dt.datetime | None = None) -> dict[str, float | int]:
    """跑一个规模档位，返回该档位下的三项指标。"""
    moment = now or dt.datetime.now()
    config = replace(DEFAULT_MEMORY_CONFIG, max_episodes=size)

    # --- 1. 正在办的会话能不能被注入进系统提示 ---
    backend = InMemoryBackend()
    keeper = MemoryKeeper(backend, USER, config)
    _seed(backend, size, moment)
    brief = keeper.build_warm_brief(now=moment)
    in_brief = sum(1 for index in range(LIVE) if f"会话 live{index}" in brief)

    # --- 2. 新会话进来时，淘汰掉的是不是正在办的那些 ---
    evicting = MemoryKeeper(backend, USER, config)
    for index in range(NEW):
        # 走 add_episode 而不是直接 put：淘汰是它触发的，实验必须走真实路径
        evicting.add_episode(f"new{index}", goal=f"新会话 {index}", summary=f"新会话 {index}")
    alive = {doc["thread_id"] for doc in evicting.all_episodes(now=moment)}
    evicted_live = sum(1 for index in range(LIVE) if f"live{index}" not in alive)

    return {
        "size": size,
        "total": size + NEW,
        "live_in_brief": in_brief / LIVE,
        "live_evicted": evicted_live / LIVE,
    }


def recall(size: int = 200) -> float:
    """回归量：情节记忆堆到 ``size`` 条之后，README 那套召回还准不准。

    这条指标不直接测新鲜度，但它回答了「修新鲜度是不是拿检索换来的」。
    """
    from .run import build_keeper

    keeper = build_keeper()
    for index in range(_cold_count(size)):
        keeper.add_episode(f"filler{index}", goal=f"填充 {index}", summary=f"填充 {index}")
    return evaluate(keeper)["recall@5"]


def run(sizes: tuple[int, ...] = SIZES, now: dt.datetime | None = None) -> dict[str, Any]:
    moment = now or dt.datetime.now()
    return {
        "cases": [run_case(size, moment) for size in sizes],
        "recall@5": recall(),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="情节记忆新鲜度实验")
    parser.add_argument("--sizes", default=",".join(str(s) for s in SIZES))
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()

    sizes = tuple(int(part) for part in args.sizes.split(",") if part.strip())
    report = run(sizes)

    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return

    print(f"{'会话数':>8}{'注入命中':>12}{'淘汰误杀':>12}")
    for case in report["cases"]:
        print(f"{case['size']:>8}{case['live_in_brief']:>11.0%}{case['live_evicted']:>12.0%}")
    print(f"\n检索回归 recall@5 = {report['recall@5']:.2f}")


if __name__ == "__main__":
    main()
