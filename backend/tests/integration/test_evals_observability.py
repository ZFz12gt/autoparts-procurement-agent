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


# ---------------------------------------------------------------- 客户端侧驱动


def sse(*events: tuple[str, dict]) -> list[str]:
    lines: list[str] = []
    for name, data in events:
        lines.append(f"event: {name}")
        lines.append(f"data: {json.dumps(data, ensure_ascii=False)}")
        lines.append("")
    return lines


def test_client_run_records_first_token_and_status() -> None:
    from evals.observability.drive_cases import run_case

    def post(_question: str, _session: str) -> list[str]:
        return sse(
            ("start", {"sessionId": "s"}),
            ("token", {"text": "你好"}),
            ("done", {"sessionId": "s", "answer": "你好，我能查库存", "toolCalls": 0}),
        )

    run = run_case("你好", session_id="s", post=post)

    assert run.status == "done"
    assert run.events["token"] == 1
    assert run.answer_chars == 8
    # 假流是瞬时的：`or 1` 保证「量到了」这件事本身可断言（真流里就是真实毫秒）
    assert run.first_token_ms == 1
    assert run.total_ms >= 0


def test_approval_counts_as_a_status_not_a_failure() -> None:
    from evals.observability.drive_cases import run_case

    def post(_question: str, _session: str) -> list[str]:
        return sse(("start", {}), ("approval", {"approvalId": "a"}))

    run = run_case("下单", session_id="s", post=post)

    assert run.status == "approval"
    # 审批回合没有 token：取时延必须用总耗时兜底，否则平均值会被一堆 0 拉低
    assert run.first_token_ms == 0
    assert run.first_token_or_total == run.total_ms


def test_client_errors_do_not_kill_the_run() -> None:
    from evals.observability.drive_cases import run_case

    def post(_question: str, _session: str) -> list[str]:
        raise OSError("connection refused")

    run = run_case("你好", session_id="s", post=post)

    assert run.status == "client-error"
    assert "connection refused" in run.error


def test_driven_uses_one_session_per_case() -> None:
    """复用会话会带上历史，量到的不再是同一件事。"""
    from evals.observability.drive_cases import driven

    created: list[str] = []

    def new_session() -> str:
        session = f"s{len(created) + 1}"
        created.append(session)
        return session

    runs = driven(
        lambda _q, _s: sse(("done", {"answer": "x", "toolCalls": 0})),
        cases=("a", "b", "c"),
        new_session=new_session,
    )

    assert [run.session_id for run in runs] == ["s1", "s2", "s3"]


def test_reconcile_reports_the_three_kinds_of_mismatch() -> None:
    from evals.observability.drive_cases import CaseRun, reconcile

    ok = CaseRun(question="q1", session_id="s1", status="done", tool_calls=2)
    missing = CaseRun(question="q2", session_id="s2", status="done")
    wrong_status = CaseRun(question="q3", session_id="s3", status="error", tool_calls=1)
    wrong_tools = CaseRun(question="q4", session_id="s4", status="done", tool_calls=3)

    traces = [
        {"sessionId": "s1", "status": "done", "toolCount": 2},
        {"sessionId": "s3", "status": "done", "toolCount": 1},
        {"sessionId": "s4", "status": "done", "toolCount": 1},
    ]

    problems = reconcile([ok, missing, wrong_status, wrong_tools], traces)

    assert [item["issue"] for item in problems] == [
        "服务端没有这条 trace",
        "状态不一致",
        "工具数不一致",
    ]


def test_reconcile_is_quiet_when_everything_lines_up() -> None:
    from evals.observability.drive_cases import CaseRun, reconcile

    runs = [CaseRun(question="q", session_id="s", status="done", tool_calls=1)]

    assert reconcile(runs, [{"sessionId": "s", "status": "done", "toolCount": 1}]) == []


def test_report_summarises_percentiles() -> None:
    from evals.observability.drive_cases import CaseRun, render, report

    runs = [
        CaseRun(question="a", session_id="1", status="done", first_token_ms=100, total_ms=200),
        CaseRun(question="b", session_id="2", status="approval", total_ms=400),
    ]

    summary = report(runs)

    # 审批回合用 total 兜底 → 样本是 [100, 400]，最近秩法的 p50 取低端
    assert summary["firstToken"]["p50"] == 100
    assert summary["total"]["p95"] == 400
    assert "客户端侧驱动结果" in render(summary, [])


def test_cli_dry_run_lists_cases(capsys: pytest.CaptureFixture[str]) -> None:
    from evals.observability.drive_cases import main as drive_main

    assert drive_main(["--dry-run"]) == 0

    out = capsys.readouterr().out
    assert "安全库存" in out
