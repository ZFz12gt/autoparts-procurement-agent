"""把 trace 汇总成一份可读的报告：``python -m evals.observability.collect``。

为什么要有这一层：单条 trace 只能复盘「刚才那一次」，而**趋势**才回答「这版改完是不是
更慢了 / 失败变多了」。这里不做采集（采集是服务的活），只做汇总——纯函数，
所以能对着固定样本跑，也能在测试里断言。

数据来源两种：
- ``--file traces.json``：把 ``GET /api/traces`` 的返回存成文件再看；
- ``--url http://127.0.0.1:8000``：直接拉（要服务在跑）。
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from collections import Counter
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

__all__ = ["percentile", "render", "summarize"]

#: 只对「跑完了」的回合算时延：审批中断和报错回合的耗时不代表模型速度。
_DONE = "done"


def percentile(values: Sequence[int], fraction: float) -> int:
    """最近秩法取分位。样本少的时候它比插值更诚实（不会给出一个没人经历过的数）。"""
    if not values:
        return 0
    ordered = sorted(values)
    index = max(0, min(len(ordered) - 1, round(fraction * (len(ordered) - 1))))
    return ordered[index]


def _median(values: Sequence[float]) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    return ordered[len(ordered) // 2]


def _model_spans(records: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """把每条记录的 ``models`` 展开。老记录没有这个字段，返回空列表。"""
    spans: list[dict[str, Any]] = []
    for record in records:
        for span in record.get("models") or []:
            if isinstance(span, dict):
                spans.append(span)
    return spans


def _redundant(records: Sequence[dict[str, Any]]) -> int:
    """同一条里同一个工具被调多次的次数（旧项目叫 tool_calls_redundant）。

    这个数比「总调用数」有用：总调用数跟着轮次涨，重复数只跟着坏习惯涨。
    """
    redundant = 0
    for record in records:
        counts = Counter(
            str(span.get("name", "")) for span in record.get("tools") or [] if span.get("name")
        )
        redundant += sum(count - 1 for count in counts.values() if count > 1)
    return redundant


def summarize(records: Sequence[dict[str, Any]]) -> dict[str, Any]:
    status = Counter(record.get("status", "unknown") for record in records)
    tools: Counter[str] = Counter()
    failures: Counter[str] = Counter()
    routes: Counter[str] = Counter()
    durations = [
        int(record.get("durationMs", 0)) for record in records if record.get("status") == _DONE
    ]

    for record in records:
        for span in record.get("tools", []):
            name = str(span.get("name", ""))
            if not name:
                continue
            tools[name] += 1
            if span.get("ok") is False:
                failures[name] += 1
        source = (record.get("route") or {}).get("source")
        if source:
            routes[str(source)] += 1

    total = len(records)
    spans = _model_spans(records)
    model_ms = [int(span.get("durationMs") or 0) for span in spans]
    # 首 token 只在「真的吐过字」的回合里有值：审批中断与报错回合没有这个数。
    first_tokens = [
        int(record["firstTokenMs"]) for record in records if record.get("firstTokenMs") is not None
    ]
    ratios = [
        float(record["modelTimeRatio"])
        for record in records
        if record.get("modelTimeRatio") is not None
    ]
    return {
        "turns": total,
        "status": dict(status),
        "duration": {
            "avg": round(sum(durations) / len(durations)) if durations else 0,
            "p50": percentile(durations, 0.5),
            "p95": percentile(durations, 0.95),
            "max": max(durations) if durations else 0,
        },
        "tools": dict(tools.most_common(10)),
        "toolFailures": dict(failures),
        "toolFailureRate": (
            round(sum(failures.values()) / sum(tools.values()), 4) if tools else 0.0
        ),
        "redundantToolCalls": _redundant(records),
        # ---- 模型侧：慢在哪、贵在哪。少了这一块，时延会全部记到工具头上。
        "model": {
            "calls": sum(int(record.get("modelCalls") or 0) for record in records),
            "inputTokens": sum(int(record.get("inputTokens") or 0) for record in records),
            "outputTokens": sum(int(record.get("outputTokens") or 0) for record in records),
        },
        "modelDuration": {
            "p50": percentile(model_ms, 0.5),
            "p95": percentile(model_ms, 0.95),
            "max": max(model_ms) if model_ms else 0,
        },
        "firstToken": {
            "p50": percentile(first_tokens, 0.5),
            "p95": percentile(first_tokens, 0.95),
            "max": max(first_tokens) if first_tokens else 0,
        },
        "modelTimeRatio": {"p50": round(_median(ratios), 3)},
        "routes": dict(routes),
        "reviewRate": (
            round(
                sum(1 for r in records if (r.get("route") or {}).get("review") == "true") / total,
                4,
            )
            if total
            else 0.0
        ),
    }


def render(summary: dict[str, Any]) -> str:
    if not summary["turns"]:
        return "# 回合 trace 汇总\n\n没有记录。\n"
    status = "、".join(f"{name} {count}" for name, count in summary["status"].items())
    duration = summary["duration"]
    tools = summary["tools"] or {}
    routes = summary["routes"] or {}
    lines = [
        "# 回合 trace 汇总",
        "",
        f"- 回合数：{summary['turns']}（{status}）",
        f"- 时延（仅 done）：平均 {duration['avg']} ms / p50 {duration['p50']} ms"
        f" / p95 {duration['p95']} ms / 最大 {duration['max']} ms",
        f"- 首 token：p50 {summary['firstToken']['p50']} ms"
        f" / p95 {summary['firstToken']['p95']} ms / 最大 {summary['firstToken']['max']} ms",
        f"- 模型耗时占比（p50）：{summary['modelTimeRatio']['p50']:.0%}"
        "——这一栏高说明慢在模型，不在工具",
        f"- 模型调用：{summary['model']['calls']} 次；"
        f"input {summary['model']['inputTokens']:,}"
        f" / output {summary['model']['outputTokens']:,} tokens",
        f"- 单次模型耗时：p50 {summary['modelDuration']['p50']} ms"
        f" / p95 {summary['modelDuration']['p95']} ms",
        f"- 工具失败率：{summary['toolFailureRate']:.1%}；"
        f"重复调用 {summary['redundantToolCalls']} 次",
        f"- 进入评审的比例：{summary['reviewRate']:.1%}",
        "",
        "## 工具调用",
        "",
        "| 工具 | 次数 |",
        "| --- | --- |",
        *[f"| {name} | {count} |" for name, count in tools.items()],
        "",
        "## 路由来源",
        "",
        *[f"- {name}：{count}" for name, count in routes.items()],
    ]
    if summary["toolFailures"]:
        lines.extend(["", "## 失败最多的工具", ""])
        for name, count in summary["toolFailures"].items():
            lines.append(f"- {name}：{count} 次")
    return "\n".join(lines) + "\n"


def load_file(path: Path) -> list[dict[str, Any]]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(payload, dict):
        return list(payload.get("records", []))
    return list(payload)


def load_url(base: str, *, limit: int = 200) -> list[dict[str, Any]]:
    import httpx  # 只在真正拉数据时才需要

    response = httpx.get(f"{base.rstrip('/')}/api/traces", params={"limit": limit}, timeout=10)
    response.raise_for_status()
    return list(response.json().get("records", []))


def main(argv: Sequence[str] | None = None, fetch: Callable[..., list] | None = None) -> int:
    parser = argparse.ArgumentParser(description="汇总回合 trace")
    parser.add_argument("--file", type=Path, help="GET /api/traces 的返回")
    parser.add_argument("--url", help="直接从运行中的服务拉")
    parser.add_argument(
        "--out", type=Path, help="顺便存一份 JSON（summary + records），方便下次不重跑就能重算"
    )
    parser.add_argument("--limit", type=int, default=200)
    parser.add_argument(
        "--note",
        help="写进 JSON 的一句话：这批数据是什么环境下采的（拿替身模型跑的必须写）",
    )
    args = parser.parse_args(argv)

    if args.file:
        records = load_file(args.file)
    elif args.url:
        records = (fetch or load_url)(args.url, limit=args.limit)
    else:
        print("给一个 --file 或 --url", file=sys.stderr)
        return 2

    summary = summarize(records)
    print(render(summary))
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        payload: dict[str, Any] = {
            "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "summary": summary,
            "records": records,
        }
        if args.note:
            payload["note"] = args.note
        args.out.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        print(f"写入 {args.out}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
