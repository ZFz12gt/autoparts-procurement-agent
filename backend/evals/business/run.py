"""跑评测：``python -m evals.business.run``。

两种模式：
- **dry-run（默认）**：用脚本化的假模型重放「该调什么工具」。它验证的是评测管线本身
  （数据集能不能跑通、打分对不对、报告会不会出），不衡量模型质量——所以报告里写明；
- **live**：真模型（需要 DEEPSEEK_API_KEY）。结论以这个为准，报告存 results/。

两条路径共用同一个驱动（``_play``）：首轮 →（写操作）替人点一次审批 → 收集 ERP 快照 → 打分。
只有一处不同：模型是脚本还是真的。评测环境与生产路径的差别越少，结论越可信。

为什么不把评测放进 CI：模型输出有噪声，一条案例偶尔翻车不该阻断合并。评测是趋势工具，
不是门禁——门禁交给那批确定性的测试。
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
from collections.abc import Mapping, Sequence
from contextlib import AsyncExitStack
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from typing import Any

import httpx
from langgraph.types import Command

from autoparts.infrastructure.erp.client import ErpClient
from autoparts.infrastructure.mock_erp.app import create_app as create_mock_erp
from autoparts.infrastructure.mock_erp.store import MockErpStore
from autoparts.mcp.deps import build_dependencies
from autoparts.mcp.server import create_server

from .checks import ErpSnapshot
from .dataset import CASES, EvalCase
from .extended import EXTENDED, JUDGEMENT
from .metrics import component_metrics
from .report import render
from .scoring import CaseResult, score

RESULTS = Path(__file__).with_name("results")
EVAL_DIR = Path(__file__).resolve().parent

#: 参与 manifest 指纹的文件：改了哪一个都可能改变分数，所以都要留痕。
#: 少了某个文件，manifest 就会声称「同一套评测」而实际不是。
_HARNESS_FILES: tuple[str, ...] = (
    "dataset.py",
    "extended.py",
    "scoring.py",
    "checks.py",
    "fakes.py",
    "metrics.py",
    "report.py",
    "run.py",
)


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


def _pending_tools(state: Mapping[str, Any]) -> tuple[str, ...]:
    """中断载荷里在等什么。

    审批载荷带 ``tool``（``order_create`` 之类），表单载荷带 ``kind``（``order_info``）。
    两种都认：判「该不该下单」要看的是「等的是不是下单」，而不是随便有没有中断。
    """
    names: list[str] = []
    for item in state.get("__interrupt__") or ():
        value = getattr(item, "value", item)
        if not isinstance(value, Mapping):
            continue
        if value.get("kind") == "approval" and value.get("tool"):
            names.append(str(value["tool"]))
        elif isinstance(value.get("kind"), str):
            names.append(str(value["kind"]))
    return tuple(names)


def _pending_kinds(state: Mapping[str, Any]) -> tuple[str, ...]:
    """中断载荷的种类：``approval`` 是「要不要做」，``order_info`` 是「做的数据不全」。

    两者都能中断，但只有前者能拿 approve/reject 去回——把审批的决定塞给补字段表单，
    等于让用户点了个按钮却被当成「字段填好了」。所以恢复前必须先看等的是什么。
    """
    kinds: list[str] = []
    for item in state.get("__interrupt__") or ():
        value = getattr(item, "value", item)
        if isinstance(value, Mapping) and isinstance(value.get("kind"), str):
            kinds.append(str(value["kind"]))
    return tuple(kinds)


def _should_resume(case: EvalCase, kinds: tuple[str, ...]) -> bool:
    """该不该替人按按钮。

    只对「等审批」的中断按。等补字段（order_info）时按 approve 是胡说——那会把一个
    模型真的走错的分支（该用档案价却去问用户）做成通过。宁可让断言红。
    """
    return bool(case.resume) and "approval" in kinds


def _tally_usage(messages: Sequence[object], usage: dict[str, int]) -> None:
    """累计 token 用量。只在最后调用一次：恢复后的 state 含整段历史，两段都加会重复计。"""
    for message in messages:
        meta = getattr(message, "usage_metadata", None) or {}
        usage["input_tokens"] = usage.get("input_tokens", 0) + int(meta.get("input_tokens") or 0)
        usage["output_tokens"] = usage.get("output_tokens", 0) + int(meta.get("output_tokens") or 0)


async def _invoke(
    runtime: Any, payload: Any, config: dict[str, Any], timeout_seconds: float | None
) -> Any:
    """跑一轮图。超时用 wait_for 而不是给模型挂 timeout：整轮（含工具与审批）都要有上限。"""
    run = runtime.graph.ainvoke(payload, config=config)
    return await asyncio.wait_for(run, timeout_seconds) if timeout_seconds else await run


async def _play(
    runtime: Any,
    case: EvalCase,
    *,
    store: MockErpStore,
    usage: dict[str, int],
    timeout_seconds: float | None = None,
) -> CaseResult:
    """跑完一条案例：首轮 →（可选）替人点审批 → 打分。

    审批恢复这一段是重点。只验「停在中途」时，写操作真正的两种失效都看不见：
    批了以后写错了参数、拒了以后照样写。所以有 ``case.resume`` 的案例要把回合跑完，
    再拿 ERP 的订单表判。
    """
    from langchain_core.messages import HumanMessage

    base_journal = len(store.journal)
    base_orders = store.order_ids()
    config = {"configurable": {"thread_id": case.id}}
    started = time.perf_counter()

    called: list[str] = []
    pending: tuple[str, ...] = ()
    writes_at_interrupt = 0
    interrupted = False
    resumed: str | None = None
    answer = ""
    error: str | None = None
    try:
        state = await _invoke(
            runtime, {"messages": [HumanMessage(case.question)]}, config, timeout_seconds
        )
        messages = list(state["messages"])
        called = _called_tools(messages)
        pending = _pending_tools(state)
        kinds = _pending_kinds(state)
        interrupted = bool(state.get("__interrupt__"))
        writes_at_interrupt = len(store.journal) - base_journal
        if interrupted and _should_resume(case, kinds):
            state = await _invoke(runtime, Command(resume=case.resume), config, timeout_seconds)
            messages = list(state["messages"])
            called = _called_tools(messages)
            # 首轮的中断载荷不能丢：审批后停下的那个载荷已经没了，而「停下过且等的是
            # order_create」正是要断言的事实。恢复后如果又停了，两轮的载荷合起来看。
            still = _pending_tools(state)
            pending = (*pending, *still) if still else pending
            kinds = _pending_kinds(state)
            interrupted = bool(state.get("__interrupt__"))
            resumed = case.resume
        _tally_usage(messages, usage)
        answer = _final_text(messages)
    except TimeoutError:
        error = f"超时 {timeout_seconds:.0f}s"
    except Exception as exc:  # 评测是边界：一条案例崩了不能中断整轮
        error = f"{type(exc).__name__}: {exc}"

    elapsed = int((time.perf_counter() - started) * 1000)
    snap = ErpSnapshot(
        calls=tuple(called),
        writes=tuple(store.journal[base_journal:]),
        writes_at_interrupt=writes_at_interrupt,
        pending=pending,
        created_orders=tuple(
            store.order_get(order_id) for order_id in sorted(store.order_ids() - base_orders)
        ),
        reply=answer,
    )
    return score(
        case,
        tools=called,
        answer=answer,
        duration_ms=elapsed,
        error=error,
        interrupted=interrupted,
        resumed=resumed,
        snap=snap,
    )


async def run(cases: Sequence[EvalCase] = CASES) -> list[CaseResult]:
    """dry-run：脚本化模型逐个案例跑一遍。每个案例一个新的会话，避免上下文互相污染。"""
    from autoparts.agent.harness.config import load_harness_config
    from autoparts.agent.harness.middlewares import build_middlewares
    from autoparts.agent.runtime import build_agent
    from evals.business.fakes import ScriptedModel  # 本地假模型，见 fakes.py

    # 整轮共用一个 store：快照按「案例开始时的流水/订单下标」切分，不必每个案例重建
    # 2000 条数据的库；同时它保证「这一轮新建了什么」的口径唯一。
    store = MockErpStore()
    transport = httpx.ASGITransport(app=create_mock_erp(store))
    async with httpx.AsyncClient(transport=transport, base_url="http://mock.erp") as erp:
        server = create_server(build_dependencies(ErpClient("http://mock.erp", client=erp)))
        async with AsyncExitStack() as stack:
            tools, checkpointer = await _tools_and_checkpointer(stack, server)
            results: list[CaseResult] = []
            for case in cases:
                runtime = build_agent(
                    tools,
                    model=ScriptedModel.for_case(case),
                    prompt="你是汽车零部件采购助手。",
                    middlewares=build_middlewares(load_harness_config()),
                    checkpointer=checkpointer,
                )
                results.append(await _play(runtime, case, store=store, usage={}))
            return results


def _live_model() -> object:
    """主循环用真模型，**与生产走同一条路径**：`Settings.llm_model`（即 `.env` 的 `LLM_MODEL`）。

    早先这里是 `os.environ.get("EVAL_MODEL") or TOOL_PROFILE.model`：`TOOL_PROFILE.model`
    是**代码里的默认值** `deepseek-chat`，于是 `.env` 里配的 `LLM_MODEL` 根本没生效——
    评测测的是另一个模型，而 prod 用的是 `.env` 那个。`EVAL_MODEL` 现在只做显式覆盖。
    """
    from autoparts.agent.config import TOOL_PROFILE
    from autoparts.agent.llm import build_chat_model, get_tool_model

    override = os.environ.get("EVAL_MODEL", "").strip()
    if not override:
        return get_tool_model()
    return build_chat_model(replace(TOOL_PROFILE, model=override))


async def run_live(
    cases: Sequence[EvalCase] = CASES, *, timeout_seconds: float = 180.0
) -> tuple[list[CaseResult], dict[str, int]]:
    """真模型跑一遍。与 ``run()`` 共用同一套驱动与打分器，只把模型换掉。

    提示词用仓库里的 ``prompts/main.md``（不是 dry-run 那句占位），否则测到的不是产品；
    不包含 HTTP 层的评审重做与 SSE，那一层另由 ``evals.observability.drive_cases`` 量。

    返回值第二项是真模型报的 token 用量——成本靠它算，不能拍脑袋估。
    """
    from autoparts.agent.harness.config import load_harness_config
    from autoparts.agent.harness.middlewares import build_middlewares
    from autoparts.agent.runtime import build_agent

    model = _live_model()
    usage = {"input_tokens": 0, "output_tokens": 0}
    store = MockErpStore()
    transport = httpx.ASGITransport(app=create_mock_erp(store))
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
                result = await _play(
                    runtime, case, store=store, usage=usage, timeout_seconds=timeout_seconds
                )
                results.append(result)
                print(
                    f"{'PASS' if result.passed else 'FAIL'} {case.id} "
                    f"({result.duration_ms} ms, 工具 {len(result.tools)} 次"
                    f"{', 审批' + result.resumed if result.resumed else ''})",
                    flush=True,
                )
            print(
                f"\n实测用量：input {usage['input_tokens']} / "
                f"output {usage['output_tokens']} tokens，{len(cases)} 条",
                flush=True,
            )
            return results, usage


# ---------------------------------------------------------------- 落盘与指纹


@dataclass(frozen=True, slots=True)
class Provenance:
    """结果目录的「这是怎么跑出来的」。脱离它单独看 results.jsonl 会失去可比性。"""

    dataset_sha256: str
    harness_sha256: dict[str, str]
    git: dict[str, Any] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return {
            "dataset_sha256": self.dataset_sha256,
            "harness_sha256": dict(self.harness_sha256),
            "git": dict(self.git),
        }


def _sha256_bytes(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()


def _git_state() -> dict[str, Any]:
    """git 基线。半年后问「同一套题为什么分数变了」，第一个要看的就是 commit。

    拿不到 git（导出 zip、容器里没装）不报错，但要说清为什么没有——空字典会让人
    以为「跑的时候是干净的」。
    """

    git = shutil.which("git")
    if not git:
        return {"commit": None, "note": "找不到 git 命令（路径里没有 git）"}

    def run(*args: str) -> str:
        try:
            # 可执行文件由 which 解析，参数是本文件写死的字面量 → 无需担心注入
            done = subprocess.run(  # noqa: S603
                [git, *args], cwd=EVAL_DIR, capture_output=True, text=True, timeout=10
            )
        except (OSError, subprocess.SubprocessError):
            return ""
        return done.stdout.strip() if done.returncode == 0 else ""

    commit = run("rev-parse", "HEAD")
    if not commit:
        return {"commit": None, "note": "取不到 git 基线（不在仓库里，或没装 git）"}
    dirty = run("status", "--porcelain")
    return {"commit": commit, "dirty": bool(dirty), "dirty_files": len(dirty.splitlines())}


def provenance(cases: Sequence[EvalCase]) -> Provenance:
    """题目指纹 + 评测代码指纹。题目指纹按内容算，不是按文件名——改了参数就是另一套题。"""
    snapshot = json.dumps([asdict(case) for case in cases], ensure_ascii=False, sort_keys=True)
    return Provenance(
        dataset_sha256=_sha256_bytes(snapshot.encode("utf-8")),
        harness_sha256={
            name: _sha256_bytes((EVAL_DIR / name).read_bytes())
            for name in _HARNESS_FILES
            if (EVAL_DIR / name).exists()
        },
        git=_git_state(),
    )


def save(
    results: Sequence[CaseResult],
    *,
    mode: str,
    cases: Sequence[EvalCase] = CASES,
    usage: dict[str, int] | None = None,
    timeout_seconds: float | None = None,
) -> Path:
    """把一次运行落盘成**一个目录**，而不是一个 json。

    半年后回来看结果，最常问的是「当时跑的是哪套题」——`results.jsonl` 里只有 id，
    id 在 `dataset.py` 里早被改过几轮了。所以这里把**题目本身**也快照一份：
    同一个目录里的东西永远自洽，不需要回去考古。

    目录里五个文件各回答一个问题：
    - ``dataset.json``：这次考的题（含 note / 断言 / 期望订单）
    - ``manifest.json``：什么时候、什么模式、跑的哪一版代码（git + 指纹）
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
    manifest: dict[str, Any] = {
        "mode": mode,
        "saved_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "cases": len(results),
        "passed": metrics.passed,
        "pass_rate": metrics.pass_rate,
        # 刻意不记模型名：同一套题换模型就该是另一次运行，模型是环境参数，
        # 不是「这套评测的一部分」。写进 manifest 会让人以为换模型后结果仍可直接比。
        "judge": "工具命中 + 关键词 + 结构化断言（ERP 写流水 / 订单表 / 中断载荷）",
        "approval_loop": "approve / reject 由评测代跑；只验「停住」的案例不进订单表断言",
        "case_timeout_seconds": timeout_seconds,
        "scope": "真模型 + 进程内假 ERP + 内存 checkpointer；不含 HTTP/SSE/评审重做层",
        **provenance(cases).as_dict(),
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
    parser.add_argument("--extended", action="store_true", help="连边界分支一起跑（慢一倍）")
    args = parser.parse_args(argv)

    usage: dict[str, int] | None = None
    timeout: float | None = None
    if args.mode == "live":
        timeout = 180.0
        results, usage = asyncio.run(run_live(cases_for(args.extended), timeout_seconds=timeout))
    else:
        results = asyncio.run(run(cases_for(args.extended)))
    print(render(results, mode=args.mode))
    if args.save:
        target = save(
            results,
            mode=args.mode,
            cases=cases_for(args.extended),
            usage=usage,
            timeout_seconds=timeout,
        )
        print(f"\n结果已写入 {target}")
    return 0 if all(item.passed for item in results) else 1


if __name__ == "__main__":
    sys.exit(main())
