"""沙箱指标：只验计数对不对，不验时间准不准（那是 perf_counter 的事）。

这里真正在守的是一条判断依据：``reused`` 一直为 0 而 ``coldStarts`` 在涨，
就说明预热池没起作用——这正是之前那个 bug（warm 灌匿名桶、run 按用户取）的样子。
"""

from __future__ import annotations

from autoparts.agent.sandbox_stats import SandboxStats, record


def test_reuse_and_cold_start_are_counted_separately() -> None:
    """混成一个数就看不出预热池有没有起作用。"""
    from autoparts.agent import sandbox_stats

    before = sandbox_stats.STATS.as_dict()

    with sandbox_stats.record(reused=True, collect=False):
        pass
    with sandbox_stats.record(reused=False, collect=True):
        pass

    after = sandbox_stats.STATS.as_dict()
    assert after["reused"] == before["reused"] + 1  # type: ignore[operator]
    assert after["coldStarts"] == before["coldStarts"] + 1  # type: ignore[operator]
    assert after["collects"] == before["collects"] + 1  # type: ignore[operator]


def test_failure_is_recorded_by_the_caller_not_guessed() -> None:
    """record 看不到返回值，所以失败要调用方标——这里确认标了之后能读到。"""
    with record(reused=False, collect=False) as stats:
        stats.failures += 1

    assert stats.failures >= 1


def test_percentiles_are_none_until_there_are_samples() -> None:
    empty = SandboxStats().as_dict()

    assert empty["avgMs"] is None
    assert empty["p95Ms"] is None
    assert empty["samples"] == 0
