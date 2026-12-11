"""沙箱运行指标：只记事实，不下结论。

为什么单独一个模块而不是塞进 ``tracing``：trace 是**按回合**的（一次对话一个），
而沙箱指标是**按进程**的——「冷启动花了多久」这个问题跨回合，塞进 trace 就得每次重新
求和，而且进程启动那几次预热根本不在任何 trace 里。

为什么是全局可变状态：进程级指标的定义就是「这个进程跑了多少次」。做成依赖注入只是
给每个调用点多传一个参数，测出来的还是同一份东西。

这里刻意只放计数器，不放 gauge：「当前有几个容器」这种值随时在变，读的时候一定是旧的，
要看得去问 docker。
"""

from __future__ import annotations

import time
from collections import deque
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any

__all__ = ["STATS", "SandboxStats", "record"]

#: 算分位数保留多少个样本。200 够看出「p95 有没有退化」，再多也说明不了更细的事。
_WINDOW = 200


@dataclass
class SandboxStats:
    """计数器。所有字段都是「自进程启动以来的累计」。"""

    runs: int = 0
    failures: int = 0
    timeouts: int = 0
    #: 复用已有容器（预热池命中）
    reused: int = 0
    #: 新起容器。一次性容器每次都是冷启动，这是它的主要成本，要能看见
    cold_starts: int = 0
    collects: int = 0
    _durations: deque[float] = field(default_factory=lambda: deque(maxlen=_WINDOW))

    def as_dict(self) -> dict[str, Any]:
        samples = sorted(self._durations)
        return {
            "runs": self.runs,
            "failures": self.failures,
            "timeouts": self.timeouts,
            "reused": self.reused,
            "coldStarts": self.cold_starts,
            "collects": self.collects,
            "avgMs": round(sum(samples) / len(samples) * 1000) if samples else None,
            "p95Ms": round(samples[int(len(samples) * 0.95) - 1] * 1000) if samples else None,
            "maxMs": round(samples[-1] * 1000) if samples else None,
            "samples": len(samples),
        }


STATS = SandboxStats()


@contextmanager
def record(*, reused: bool, collect: bool) -> Iterator[SandboxStats]:
    """包住一次执行。失败/超时由调用方在 except 里补记——这里猜不出是什么错。"""
    STATS.runs += 1
    if reused:
        STATS.reused += 1
    else:
        STATS.cold_starts += 1
    if collect:
        STATS.collects += 1
    started = time.perf_counter()
    try:
        yield STATS
    finally:
        STATS._durations.append(time.perf_counter() - started)
