"""trace 汇总的三个真实风险，各一条。

不测就会静默出错的地方：

- **读不了老数据**：新字段是后加的，历史 trace 里没有 ``modelCalls`` /
  ``firstTokenMs``。汇总一 KeyError，加完埋点历史数据全看不了。
- **两个口径混成一个**：时延只算 ``done``（报错/中断的耗时不是模型速度），
  token 算全部回合（中断也花了钱）。混着算，两个数都错。
- **重复调用**：这是个会被人引用的新指标，算错没人看得出来。

字段之间的加减乘除不再单独测——那是对实现做同义复述。
"""

from __future__ import annotations

from typing import Any

from evals.observability.collect import render, summarize


def _record(**overrides: Any) -> dict[str, Any]:
    record: dict[str, Any] = {
        "status": "done",
        "durationMs": 1000,
        "firstTokenMs": 200,
        "modelCalls": 2,
        "inputTokens": 1000,
        "outputTokens": 50,
        "modelMs": 800,
        "modelTimeRatio": 0.8,
        "models": [{"durationMs": 400}, {"durationMs": 400}],
        "tools": [
            {"name": "inventory_check", "ok": True},
            {"name": "inventory_check", "ok": True},
        ],
        "route": {"source": "rule", "review": "true"},
    }
    record.update(overrides)
    return record


def test_old_records_without_new_fields_still_summarize() -> None:
    """加埋点之前落库的记录：缺字段按 0 算，报告照样出得来。"""
    old = {"status": "done", "durationMs": 500, "tools": [{"name": "part_query", "ok": True}]}

    summary = summarize([old])

    assert summary["model"] == {"calls": 0, "inputTokens": 0, "outputTokens": 0}
    assert summary["firstToken"]["p50"] == 0
    assert "模型耗时占比" in render(summary)


def test_interrupted_turn_is_excluded_from_latency_but_not_from_tokens() -> None:
    """审批中断没有「跑完」的时延，但它确实花了 token——两栏口径不同。"""
    interrupted = _record(status="approval", firstTokenMs=None, modelTimeRatio=None)

    summary = summarize([interrupted])

    assert summary["duration"]["p50"] == 0
    assert summary["firstToken"]["p50"] == 0
    assert summary["model"]["inputTokens"] == 1000


def test_repeated_tool_is_counted_as_redundant() -> None:
    summary = summarize([_record()])

    assert summary["redundantToolCalls"] == 1
