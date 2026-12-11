"""trace 汇总：把一批回合压成一页能看的东西。

不进模型的纯计算，所以可以对着固定样本断言——这是「评测的评测」。
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from evals.observability.collect import main, percentile, render, summarize


def record(
    *, status: str = "done", ms: int = 100, tools: list[tuple[str, bool]] = (), route: str = "rule",
    review: bool = True,
) -> dict[str, object]:
    return {
        "status": status,
        "durationMs": ms,
        "route": {"source": route, "review": str(review).lower()},
        "tools": [{"name": name, "ok": ok} for name, ok in tools],
    }


def test_percentile_uses_nearest_rank() -> None:
    values = [100, 200, 300, 400, 500]

    assert percentile(values, 0.5) == 300
    assert percentile(values, 0.95) == 500
    assert percentile([], 0.95) == 0


def test_summarize_counts_status_tools_and_routes() -> None:
    summary = summarize(
        [
            record(ms=1000, tools=[("inventory_warning", True)]),
            record(ms=2000, tools=[("order_create", True)], route="model"),
            record(status="error", ms=5000, tools=[("run_python", False)], route="fallback"),
        ]
    )

    assert summary["turns"] == 3
    assert summary["status"] == {"done": 2, "error": 1}
    assert summary["tools"] == {"inventory_warning": 1, "order_create": 1, "run_python": 1}
    assert summary["routes"] == {"rule": 1, "model": 1, "fallback": 1}


def test_durations_ignore_non_done_turns() -> None:
    """审批中断和报错回合的耗时不代表模型速度，混进去会让 p95 失真。"""
    summary = summarize([record(ms=1000), record(status="error", ms=9000)])

    assert summary["duration"]["max"] == 1000


def test_tool_failure_rate() -> None:
    summary = summarize([record(tools=[("a", True), ("b", False)])])

    assert summary["toolFailureRate"] == 0.5
    assert summary["toolFailures"] == {"b": 1}


def test_empty_summary_does_not_crash() -> None:
    summary = summarize([])

    assert summary["turns"] == 0
    assert "没有记录" in render(summary)


def test_render_contains_the_sections() -> None:
    text = render(summarize([record(tools=[("part_query", True)])]))

    assert "回合数" in text
    assert "| 工具 | 次数 |" in text
    assert "路由来源" in text


def test_cli_reads_a_traces_file(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    path = tmp_path / "traces.json"
    path.write_text(json.dumps({"records": [record()]}), encoding="utf-8")

    assert main(["--file", str(path)]) == 0

    assert "回合 trace 汇总" in capsys.readouterr().out


def test_cli_requires_a_source(capsys: pytest.CaptureFixture[str]) -> None:
    assert main([]) == 2
    assert "给一个 --file 或 --url" in capsys.readouterr().err


def test_cli_can_fetch_from_a_url() -> None:
    calls: list[str] = []

    def fake_fetch(url: str) -> list:
        calls.append(url)
        return [record()]

    assert main(["--url", "http://api.test"], fetch=fake_fetch) == 0
    assert calls == ["http://api.test"]
