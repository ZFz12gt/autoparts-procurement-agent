"""跑评测：``python -m evals.business.run``。

两种模式：
- **dry-run（默认）**：用脚本化的假模型重放「该调什么工具」。它验证的是评测管线本身
  （数据集能不能跑通、打分对不对、报告会不会出），不衡量模型质量——所以报告里写明；
- **live**：真模型（需要 DEEPSEEK_API_KEY）。结论以这个为准，报告存 results/。

为什么不把评测放进 CI：模型输出有噪声，一条案例偶尔翻车不该阻断合并。评测是趋势工具，
不是门禁——门禁交给那批确定性的测试。
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import time
from collections.abc import Sequence
from contextlib import AsyncExitStack
from dataclasses import asdict, replace
from pathlib import Path
from typing import Any

import httpx

from autoparts.infrastructure.erp.client import ErpClient
from autoparts.infrastructure.mock_erp.app import create_app as create_mock_erp
from autoparts.mcp.deps import build_dependencies
from autoparts.mcp.server import create_server

from .dataset import CASES, EvalCase
from .extended import EXTENDED, JUDGEMENT
from .metrics import component_metrics
from .report import render
from .scoring import CaseResult, score

RESULTS = Path(__file__).with_name("results")


def cases_for(extended: bool = False) -> tuple[EvalCase, ...]:
    """正式集 / 全量集。扩展集要真模型才有意义，dry-run 跑它只是多一倍时间。"""
    return (*CASES, *EXTENDED, *JUDGEMENT) if extended else CASES


async def _tools_and_checkpointer(stack: AsyncExitStack, server: object) -> tuple[list[Any], Any]:
    """评测用的工具集：MCP 的 24 个 + 本进程自带的交互工具。

    交互工具（表单 / 订单补字段 / 图表）不走 MCP，在 ``api/app.py`` 里作为 extras 注册。
    漏了它们就会得出“模型不用表单工具”的结论——它手里根本没有这个工具，
    只能用文字问用户要字段。真人真事：第一版 live 评测就这么误判了 4 条。
    """
    from langgraph.checkpoint.memory import InMemorySaver

    from autoparts.agent.harness.forms import interaction_tools
    from autoparts.agent.mcp_tools import open_tools_or_empty

    tools = await open_tools_or_empty(stack, server)  # type: ignore[arg-type]
    # request_order_info 会 interrupt，必须挂在有 checkpointer 的图上
    return [*tools, *interaction_tools()], InMemorySaver()


async def run(cases: Sequence[EvalCase] = CASES) -> list[CaseResult]:
    """逐个案例跑一遍。每个案例一个新的会话，避免上下文互相污染。"""
    from langchain_core.messages import HumanMessage

    from autoparts.agent.harness.config import load_harness_config
    from autoparts.agent.harness.middlewares import build_middlewares
    from autoparts.agent.runtime import build_agent
    from evals.business.fakes import ScriptedModel  # 本地假模型，见 fakes.py

    transport = httpx.ASGITransport(app=create_mock_erp())
    async with httpx.AsyncClient(transport=transport, base_url="http://mock.erp") as erp:
        server = create_server(build_dependencies(ErpClient("http://mock.erp", client=erp)))
        async with AsyncExitStack() as stack:
            tools, checkpointer = await _tools_and_checkpointer(stack, server)
            results: list[CaseResult] = []
            for case in cases:
                model = ScriptedModel.for_case(case)
                runtime = build_agent(
                    tools,
                    model=model,
                    prompt="你是汽车零部件采购助手。",
                    middlewares=build_middlewares(load_harness_config()),
                    checkpointer=checkpointer,
                )
                started = time.perf_counter()
                try:
                    state = await runtime.graph.ainvoke(
                        {"messages": [HumanMessage(case.question)]},
                        config={"configurable": {"thread_id": case.id}},
                    )
                    answer = _final_text(state["messages"])
                    error = None
                    interrupted = bool(state.get("__interrupt__"))
                except Exception as exc:  # 评测是边界：一条案例崩了不能中断整轮
                    answer, error, interrupted = "", f"{type(exc).__name__}: {exc}", False
                elapsed = int((time.perf_counter() - started) * 1000)
                results.append(
                    score(
                        case,
                        tools=model.called_tools,
                        answer=answer,
                        duration_ms=elapsed,
                        error=error,
                        interrupted=interrupted,
                    )
                )
            return results


def _final_text(messages: Sequence[object]) -> str:
    for message in reversed(messages):
        if isinstance(message, object) and type(message).__name__ == "AIMessage":
            content = getattr(message, "content", "")
            return content if isinstance(content, str) else str(content)
    return ""


def _called_tools(messages: Sequence[object]) -> list[str]:
    """从图状态里提取被调过的工具名。

    真模型没有 ``model.called_tools``（那是脚本化模型的假账），但每条 AIMessage 都带着
    ``tool_calls``，所以从历史里读比在中间件里挂回调更可靠——不与实现细节耦合。
    """
    names: list[str] = []
    for message in messages:
        for call in getattr(message, "tool_calls", None) or ():
            name = call.get("name") if isinstance(call, dict) else getattr(call, "name", "")
            if name:
                names.append(str(name))
    return names


def _live_model() -> object:
    """主循环用真模型。``EVAL_MODEL`` 可换模型名，其余参数仍取 TOOL_PROFILE。"""
    from autoparts.agent.config import TOOL_PROFILE
    from autoparts.agent.llm import build_chat_model

    name = os.environ.get("EVAL_MODEL", "").strip() or TOOL_PROFILE.model
    return build_chat_model(replace(TOOL_PROFILE, model=name))


async def run_live(
    cases: Sequence[EvalCase] = CASES, *, timeout_seconds: float = 180.0
) -> tuple[list[CaseResult], dict[str, int]]:
    """真模型跑一遍。与 ``run()`` 共用同一套打分器，只把模型换掉。

    提示词用仓库里的 ``prompts/main.md``（不是 dry-run 那句占位），否则测到的不是产品；
    不包含 HTTP 层的评审重做与 SSE，那一层另由 ``evals.observability.drive_cases`` 量。

    返回值第二项是真模型报的 token 用量——成本要靠它算，不能拍脑袋估。
    """
    from langchain_core.messages import HumanMessage

    from autoparts.agent.harness.config import load_harness_config
    from autoparts.agent.harness.middlewares import build_middlewares
    from autoparts.agent.runtime import build_agent

    model = _live_model()
    usage = {"input_tokens": 0, "output_tokens": 0}
    transport = httpx.ASGITransport(app=create_mock_erp())
    async with httpx.AsyncClient(transport=transport, base_url="http://mock.erp") as erp:
        server = create_server(build_dependencies(ErpClient("http://mock.erp", client=erp)))
        async with AsyncExitStack() as stack:
            tools, checkpointer = await _tools_and_checkpointer(stack, server)
            results: list[CaseResult] = []
            for case in cases:
                runtime = build_agent(
                    tools,
                    model=model,  # type: ignore[arg-type]
                    middlewares=build_middlewares(load_harness_config()),
                    checkpointer=checkpointer,
                )
                started = time.perf_counter()
                called: list[str] = []
                try:
                    state = await asyncio.wait_for(
                        runtime.graph.ainvoke(
                            {"messages": [HumanMessage(case.question)]},
                            config={"configurable": {"thread_id": case.id}},
                        ),
                        timeout=timeout_seconds,
                    )
                    messages = list(state["messages"])
                    called = _called_tools(messages)
                    answer = _final_text(messages)
                    error = None
                    interrupted = bool(state.get("__interrupt__"))
                    for message in messages:
                        meta = getattr(message, "usage_metadata", None) or {}
                        usage["input_tokens"] += int(meta.get("input_tokens") or 0)
                        usage["output_tokens"] += int(meta.get("output_tokens") or 0)
                except TimeoutError:
                    answer, error, interrupted = "", f"超时 {timeout_seconds:.0f}s", False
                except Exception as exc:  # 评测是边界：一条案例崩了不能中断整轮
                    answer, error, interrupted = "", f"{type(exc).__name__}: {exc}", False
                elapsed = int((time.perf_counter() - started) * 1000)
                results.append(
                    score(
                        case,
                        tools=called,
                        answer=answer,
                        duration_ms=elapsed,
                        error=error,
                        interrupted=interrupted,
                    )
                )
                print(
                    f"{'PASS' if results[-1].passed else 'FAIL'} {case.id} "
                    f"({elapsed} ms, 工具 {len(called)} 次)",
                    flush=True,
                )
            print(
                f"\n实测用量：input {usage['input_tokens']} / "
                f"output {usage['output_tokens']} tokens，{len(cases)} 条",
                flush=True,
            )
            return results, usage


def save(
    results: Sequence[CaseResult],
    *,
    mode: str,
    cases: Sequence[EvalCase] = CASES,
    usage: dict[str, int] | None = None,
) -> Path:
    """把一次运行落盘成**一个目录**，而不是一个 json。

    半年后回来看结果，最常问的是「当时跑的是哪套题」——`results.jsonl` 里只有 id，
    id 在 `dataset.py` 里早被改过几轮了。所以这里把**题目本身**也快照一份：
    同一个目录里的东西永远自洽，不需要回去考古。

    目录里五个文件各回答一个问题：
    - ``dataset.json``：这次考的题（含 note，说明每条在防什么退化）
    - ``manifest.json``：什么时候、什么模式、跑了多少条
    - ``results.jsonl``：逐条结果（一行一条，方便 grep / 直接灌进别处）
    - ``summary.json``：组件指标（通过率之外还差在哪）
    - ``report.md``：给人看的那一份
    """
    stamp = time.strftime("%Y%m%d-%H%M%S")
    target = RESULTS / f"{mode}-{stamp}"
    index = 1
    while target.exists():  # 同一秒跑两次不该互相覆盖
        index += 1
        target = RESULTS / f"{mode}-{stamp}-{index}"
    target.mkdir(parents=True)
    metrics = component_metrics(results)
    manifest = {
        "mode": mode,
        "saved_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "cases": len(results),
        "passed": metrics.passed,
        "pass_rate": metrics.pass_rate,
    }
    if usage:
        # 真模型跑出来的用量：成本与耗时都靠它算，不写进去就只能事后拍脑袋
        manifest["usage"] = dict(usage)
    _write_json(target / "dataset.json", [asdict(case) for case in cases])
    _write_json(target / "manifest.json", manifest)
    _write_json(target / "summary.json", asdict(metrics))
    (target / "results.jsonl").write_text(
        "".join(json.dumps(asdict(item), ensure_ascii=False) + "\n" for item in results),
        encoding="utf-8",
    )
    (target / "report.md").write_text(render(results, mode=mode), encoding="utf-8")
    return target


def _write_json(path: Path, payload: object) -> None:
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def main(argv: Sequence[str] | None = None) -> int:
    # Windows 中文控制台默认 GBK，报告里的 ✅/❌ 会直接 UnicodeEncodeError
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description="跑业务评测集")
    parser.add_argument("--mode", choices=["dry-run", "live"], default="dry-run")
    parser.add_argument("--save", action="store_true", help="把结果写到 results/")
    parser.add_argument("--extended", action="store_true", help="连边界分支一起跑（36 条，慢）")
    args = parser.parse_args(argv)

    usage: dict[str, int] | None = None
    if args.mode == "live":
        results, usage = asyncio.run(run_live(cases_for(args.extended)))
    else:
        results = asyncio.run(run(cases_for(args.extended)))
    print(render(results, mode=args.mode))
    if args.save:
        target = save(results, mode=args.mode, cases=cases_for(args.extended), usage=usage)
        print(f"\n结果已写入 {target}")
    return 0 if all(item.passed for item in results) else 1


if __name__ == "__main__":
    sys.exit(main())
