"""驱动几条真实对话，量**客户端侧**看到的时延与事件序列。

和 `collect.py` 的分工：
- `collect.py` 看服务端写下的 trace（工具、阶段、状态）；
- 这里看用户实际经历的东西（首 token 多久、整轮多久、都收到了哪些事件）。

两个都要，因为**服务端快不等于用户快**：模型在吐字之前的那段时间、SSE 的缓冲、
评审多跑一轮，这些都只体现在客户端侧。对不上就说明有一边在骗自己，所以这里还做
「同一 sessionId 的 trace ↔ 客户端记录」对账。

输出 `results/last_cases.json`（默认）。

跑法（需要服务在跑）：

```bash
cd backend
uv run python -m evals.observability.drive_cases --url http://127.0.0.1:8000
uv run python -m evals.observability.drive_cases --url http://127.0.0.1:8000 --reconcile
```
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

__all__ = ["CASES", "CaseRun", "driven", "reconcile", "report", "run_case"]

RESULTS = Path(__file__).with_name("results")

#: 四条覆盖四种形状：寒暄（不调工具）、单工具取数、多工具分析、写操作（会被审批打断）。
CASES: tuple[str, ...] = (
    "你好，用一句话说你能做什么",
    "哪些零部件低于安全库存",
    "按状态汇总一下采购金额，并说明统计口径",
    "给 3 号零部件下 2 件的采购单，创建人张三",
)


@dataclass(slots=True)
class CaseRun:
    """一次客户端视角的记录。时间单位一律毫秒。"""

    question: str
    session_id: str = ""
    status: str = "unknown"
    first_token_ms: int = 0
    total_ms: int = 0
    events: dict[str, int] = field(default_factory=dict)
    answer_chars: int = 0
    error: str = ""
    tool_calls: int = 0

    @property
    def first_token_or_total(self) -> int:
        """没等到 token 的回合（审批打断）用总耗时，避免平均值被 0 拉低。"""
        return self.first_token_ms or self.total_ms

    def as_dict(self) -> dict[str, Any]:
        return {
            "question": self.question,
            "sessionId": self.session_id,
            "status": self.status,
            "firstTokenMs": self.first_token_ms,
            "totalMs": self.total_ms,
            "events": self.events,
            "answerChars": self.answer_chars,
            "toolCalls": self.tool_calls,
            "error": self.error,
        }


def _handle(
    run: CaseRun, counts: dict[str, int], name: str, data: dict[str, Any], first_token_ms: int
) -> None:
    """一行 SSE 的后果。计数在调用方做，这里只翻译语义。"""
    if name == "token" and not run.first_token_ms:
        # 首个 token 的时延就是**用户第一次看到字**的时刻，必须在流里量，
        # 不能等整轮读完再补——那样它永远等于总耗时，这个指标就没意义了。
        run.first_token_ms = first_token_ms
    elif name == "done":
        run.status = "done"
        run.answer_chars = len(str(data.get("answer", "")))
        run.tool_calls = int(data.get("toolCalls", 0) or 0)
    elif name == "approval":
        run.status = "approval"
    elif name == "error":
        run.status = "error"
        run.error = str(data.get("message", ""))[:200]


def run_case(
    question: str,
    *,
    session_id: str,
    post: Callable[[str, str], Iterable[str]],
) -> CaseRun:
    """跑一条。``post(问题, 会话)`` 只负责「把 SSE 行懒洋洋地吐出来」。

    必须**边收边记时间戳**：先收完再算的话，首 token 等于总耗时，这一栏就白量了。
    """
    run = CaseRun(question=question, session_id=session_id)
    started = time.perf_counter()
    counts: dict[str, int] = {}
    current: str | None = None
    try:
        for line in post(question, session_id):
            if line.startswith("event:"):
                current = line.split(":", 1)[1].strip()
                counts[current] = counts.get(current, 0) + 1
                if current == "token" and not run.first_token_ms:
                    run.first_token_ms = round((time.perf_counter() - started) * 1000) or 1
            elif line.startswith("data:") and current:
                try:
                    data = json.loads(line.split(":", 1)[1].strip())
                except json.JSONDecodeError:
                    data = {}
                _handle(run, counts, current, data, run.first_token_ms)
    except Exception as exc:
        run.status = "client-error"
        run.error = str(exc)[:200]
    finally:
        run.total_ms = round((time.perf_counter() - started) * 1000)
        run.events = counts
    return run


def driven(
    post: Callable[[str, str], Iterable[str]],
    *,
    cases: Sequence[str] = CASES,
    new_session: Callable[[], str],
) -> list[CaseRun]:
    """按用例顺序跑一遍。``new_session`` 每条一个会话：复用会话会带上历史，量到的不再是同一件事。"""
    return [run_case(case, session_id=new_session(), post=post) for case in cases]


def percentile(values: Sequence[int], fraction: float) -> int:
    if not values:
        return 0
    ordered = sorted(values)
    return ordered[max(0, min(len(ordered) - 1, round(fraction * (len(ordered) - 1))))]


def report(runs: Sequence[CaseRun]) -> dict[str, Any]:
    tokens = [run.first_token_or_total for run in runs if run.status != "client-error"]
    totals = [run.total_ms for run in runs]
    status: dict[str, int] = {}
    for run in runs:
        status[run.status] = status.get(run.status, 0) + 1
    return {
        "cases": len(runs),
        "status": status,
        "firstToken": {
            "avg": round(sum(tokens) / len(tokens)) if tokens else 0,
            "p50": percentile(tokens, 0.5),
            "p95": percentile(tokens, 0.95),
        },
        "total": {
            "avg": round(sum(totals) / len(totals)) if totals else 0,
            "p50": percentile(totals, 0.5),
            "p95": percentile(totals, 0.95),
        },
        "runs": [run.as_dict() for run in runs],
    }


def reconcile(runs: Sequence[CaseRun], traces: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """把客户端记录和服务端 trace 按 sessionId 对上，只报**对不上**的。

    对不上的三种情况各有含义：客户端没有 trace（服务端没落库）、trace 状态不一致
    （两套状态机不一致）、工具数不一致（一边漏记）。全都对得上时返回空列表。
    """
    by_session = {str(trace.get("sessionId", "")): trace for trace in traces}
    problems: list[dict[str, Any]] = []
    for run in runs:
        trace = by_session.get(run.session_id)
        if trace is None:
            problems.append(
                {"question": run.question, "issue": "服务端没有这条 trace", "client": run.status}
            )
            continue
        server_status = str(trace.get("status", ""))
        if (
            server_status
            and server_status != run.status
            and not {server_status, run.status}
            <= {
                "done",
                "approval",
            }
        ):
            problems.append(
                {
                    "question": run.question,
                    "issue": "状态不一致",
                    "client": run.status,
                    "server": server_status,
                }
            )
        if int(trace.get("toolCount", 0) or 0) != run.tool_calls:
            problems.append(
                {
                    "question": run.question,
                    "issue": "工具数不一致",
                    "client": run.tool_calls,
                    "server": trace.get("toolCount"),
                }
            )
    return problems


def _line(label: str, stats: dict[str, int]) -> str:
    return f"- {label}：平均 {stats['avg']} ms / p50 {stats['p50']} ms / p95 {stats['p95']} ms"


def render(summary: dict[str, Any], problems: Sequence[dict[str, Any]]) -> str:
    lines = [
        "# 客户端侧驱动结果",
        "",
        f"- 条数：{summary['cases']}（状态：{summary['status']}）",
        _line("首 token", summary["firstToken"]),
        _line("整轮", summary["total"]),
        "",
        "| 提问 | 状态 | 首 token | 整轮 | 事件 |",
        "| --- | --- | --- | --- | --- |",
    ]
    for item in summary["runs"]:
        events = " ".join(f"{name}×{count}" for name, count in item["events"].items())
        lines.append(
            f"| {item['question'][:18]} | {item['status']} | {item['firstTokenMs']} ms"
            f" | {item['totalMs']} ms | {events} |"
        )
    if problems:
        lines.extend(["", "## 客户端与服务端对不上", ""])
        for item in problems:
            lines.append(f"- 「{item['question'][:18]}」{item['issue']}：{item}")
    return "\n".join(lines) + "\n"


def _http_post(base: str, timeout: float) -> Callable[[str, str], Iterable[str]]:
    import httpx

    def post(question: str, session_id: str) -> Iterable[str]:
        payload = {"session_id": session_id, "message": question}
        with (
            httpx.Client(timeout=timeout) as client,
            client.stream("POST", f"{base.rstrip('/')}/api/chat", json=payload) as response,
        ):
            response.raise_for_status()
            yield from response.iter_lines()

    return post


def _http_session(base: str, timeout: float) -> Callable[[], str]:
    import httpx

    def create() -> str:
        response = httpx.post(f"{base.rstrip('/')}/api/sessions", json={}, timeout=timeout)
        response.raise_for_status()
        return str(response.json()["id"])

    return create


def _fetch_traces(base: str, timeout: float) -> list[dict[str, Any]]:
    import httpx

    response = httpx.get(f"{base.rstrip('/')}/api/traces", params={"limit": 100}, timeout=timeout)
    response.raise_for_status()
    return list(response.json().get("records", []))


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="驱动真实对话，记录客户端侧时延")
    parser.add_argument("--url", default="http://127.0.0.1:8000")
    parser.add_argument("--timeout", type=float, default=120.0)
    parser.add_argument(
        "--rounds",
        type=int,
        default=1,
        help="同样的问题跑几轮。n=1 时 p95 就是最大值，多跑几轮分位数才有意义",
    )
    parser.add_argument("--out", type=Path, default=RESULTS / "last_cases.json")
    parser.add_argument("--reconcile", action="store_true", help="顺便和服务端 trace 对账")
    parser.add_argument("--dry-run", action="store_true", help="不真发请求，只打印会用到的用例")
    args = parser.parse_args(argv)

    if args.dry_run:
        print("\n".join(f"- {case}" for case in CASES))
        return 0

    runs: list[CaseRun] = []
    for _ in range(max(1, args.rounds)):
        runs.extend(
            driven(
                _http_post(args.url, args.timeout),
                new_session=_http_session(args.url, args.timeout),
            )
        )
    summary = report(runs)
    problems = reconcile(runs, _fetch_traces(args.url, args.timeout)) if args.reconcile else []
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(
        json.dumps({"summary": summary, "problems": problems}, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    print(render(summary, problems))
    print(f"写入 {args.out}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
