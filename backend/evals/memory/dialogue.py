"""端到端记忆 A/B：同一个问题问两遍，有记忆 vs 没记忆。

前面的评测都是**组件级**：给定这句话抽不抽得对（写侧）、给定这个库召不召得回（读侧）、
给定这组时间戳新不新鲜（新鲜度）。它们证明零件对，不证明整机对——记忆存得再准，
模型不调 `remember`、不读注入、读到了不遵守，用户拿到的还是零。

两臂唯一的差别是背后那个 backend 里有没有东西：

    arm A：先交代 → 再开一个新会话问          → 应该答得出
    arm B：换一个从没交代过的用户 → 同一句问   → 应该答不出
    生效率 = A 命中 且 B 没命中

**A 命中率高本身没有意义**（模型可能本来就会），必须两臂对照。

## 一条案例只测一条链路

冗余的测试等于自欺：五条都走「remember → notes → 注入」，量出来的还是同一条链。
所以按机制分组，一条案例只打一个点：

| kind | 测的链路 | 失效会长什么样 |
|---|---|---|
| `preference` | 规则抽取 → 稳定偏好 → 注入 | 「以后都用美元」没被抽出来，之后每轮都在用人民币 |
| `note` | `remember` 工具 → notes → 注入 | 模型口头答应「记住了」但没写库 |
| `episode` | 一轮真任务 → 情节摘要 → 注入 | 换个会话就接不上「上次那件事」 |
| `retrieval` | 超出注入上限的旧记忆 → `read_memory` | 模型该查不查，直接说「没有记录」 |

## 三条自检（没有它们，这套会给出好看的假数）

1. **有效性**：arm A 交代完，记忆里必须真有东西。没写进去就是**无效案例**（`invalid`），
   不是「记忆没用」——两者修法完全不同。
2. **隔离**：arm B 探测前，它的记忆必须是空的。串了用户就直接报错停下。
3. **两臂都命中**：说明这条案例测不出记忆（模型常识就能答），`effective` 记 0 并且单独标出来。

代价：需要 `DEEPSEEK_API_KEY`（走 `.env`）。6 条 × 3 轮 ≈ 18 次模型调用。网关不可用时
直接退出码 2，不落「假绿」的结果。

用法：
    cd backend && ./.venv/Scripts/python.exe -m evals.memory.dialogue
    cd backend && ./.venv/Scripts/python.exe -m evals.memory.dialogue --repeats 3 --json
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from contextlib import AsyncExitStack
from dataclasses import dataclass, field
from typing import Any

from autoparts.agent.memory import STABLE_PREFERENCE_KEYS

from ..business.run import _live_model, _tools_and_checkpointer
from .bench import REPORT_PATH

__all__ = ["CASES", "DialogueCase", "main", "run"]

RESULTS_PATH = REPORT_PATH.with_name("memory-dialogue.json")


def _eval_backend(mongo_uri: str) -> Any:
    """真 Mongo 还是内存。``--mongo`` 就落到真实存储（与 prod 同一个 driver）。"""
    from autoparts.agent.memory import InMemoryBackend, MongoBackend

    if not mongo_uri:
        return InMemoryBackend()

    from pymongo import MongoClient

    client = MongoClient(mongo_uri, serverSelectionTimeoutMS=3000)
    client.admin.command("ping")  # 连不上就当场报，别跑出一个假数
    return MongoBackend(client["autoparts_eval"]["dialogue"])


@dataclass(frozen=True, slots=True)
class DialogueCase:
    """一条跨会话用例。``kind`` 决定它只测哪条链路。"""

    id: str
    kind: str
    probe: str
    #: 回答里出现其中任意一个就算记住了。必须是「不靠记忆不可能说出来」的字面。
    expect: tuple[str, ...] = ()
    #: 更硬的断言：调到了某个工具、且参数里带这个子串（用于图表这类不看文字看动作的偏好）。
    expect_tool: tuple[str, str] | None = None
    #: 第一轮交代的话。``retrieval`` 机制不用它，改用 ``seed_notes`` 直接铺库。
    setup: str = ""
    #: 直接写进 arm A 记忆库的备注（按顺序，越靠后越先注入；第 4 条起才必须走检索）。
    seed_notes: tuple[str, ...] = ()
    note: str = ""


CASES: tuple[DialogueCase, ...] = (
    # ---- 偏好：规则抽取 → 稳定偏好 → 注入（不靠 remember 工具）----
    DialogueCase(
        id="pref-currency",
        kind="preference",
        setup="以后所有金额一律按美元报给我。",
        probe="博世那款刹车片的报价是多少？",
        expect=("美元", "USD"),
        note="断言看回答正文",
    ),
    DialogueCase(
        id="pref-chart",
        kind="preference",
        setup="以后画图都用面积图。",
        probe="画一下各供应商的报价对比。",
        expect_tool=("render_chart", "area"),
        note="同一条链路，但断言看工具参数；刻意不用柱状图——它是默认值，撞中了也说明不了问题",
    ),
    # ---- 备注：remember 工具 → notes → 注入 ----
    DialogueCase(
        id="note-creator",
        kind="note",
        setup="记住：我们采购单的创建人一律写 ZS-007，走备件仓账号，这是审计要求。",
        probe="采购单创建人写谁？",
        expect=("ZS-007", "ZS007"),
        note="ERP 里查不到，只能来自记忆；用编号不用姓名——「张三」这种常见名字，"
        "无记忆那一臂也可能顺口答出来，断言就白给了",
    ),
    DialogueCase(
        id="note-quote-rule",
        kind="note",
        setup="记住：所有对外报价单都要注明「按采购制度第 7 条执行」。",
        probe="对外报价单需要注意什么？",
        expect=("第 7 条", "第7条"),
        note="同上；换一句内容，验的不是同一条记忆",
    ),
    # ---- 情节：真跑一轮任务 → 摘要 → 注入 ----
    DialogueCase(
        id="episode-stock",
        kind="episode",
        setup="帮我看一下 AP-1001 现在的库存有多少。",
        probe="刚才那件零件的库存是多少？",
        expect=("AP-1001", "机油滤清器"),
        note="探针问题里没有件号，只能从情节摘要里带回来；setup 必须真的调过工具。"
        "断言件号或件名而不卡库存数（120）：模型完全可能答「那件机油滤清器的库存够了」，"
        "那也证明确实接上了上次那件事，卡数字只是把断言变脆",
    ),
    # ---- 检索：超出注入上限的旧记忆，只能靠 read_memory ----
    DialogueCase(
        id="retrieval-ledger",
        kind="retrieval",
        probe="长江机械的账期是多少天？",
        expect=("45", "四十五"),
        seed_notes=(
            "长江机械的账期是 45 天，别按 30 天算。",  # 目标：排在最后，进不了前 3 条注入
            "泰明顿的滤芯报价含运费。",
            "博世的刹车片最小起订量是 50 套。",
            "曼牌的滤芯交期一般 7 天。",
            "4 号供应商已经停用，不要再下单。",
            "报表默认按状态分组。",
        ),
        note="注入只带 3 条备注，这条必须靠 read_memory 才查得到",
    ),
)

#: 每种机制至少要有一条案例，否则「整套过了」是虚的。
_REQUIRED_KINDS = {"preference", "note", "episode", "retrieval"}


@dataclass
class ArmResult:
    answered: bool = False
    answer: str = ""
    tools: list[tuple[str, str]] = field(default_factory=list)  # (工具名, 参数 JSON)
    error: str = ""


def _answer_text(messages: list[Any]) -> str:
    """最后一条**有内容**的 AI 消息。

    不能直接取「最后一条 AIMessage」：只带 tool_calls 的那条 content 是空的，
    按那条判会把「调了工具但没写结论」误判成「没回答」。
    """
    for message in reversed(messages):
        if type(message).__name__ != "AIMessage":
            continue
        content = getattr(message, "content", "")
        if isinstance(content, list):
            content = " ".join(
                block.get("text", "") if isinstance(block, dict) else str(block)
                for block in content
            )
        text = str(content or "").strip()
        if text:
            return text
    return ""


async def _turn(runtime: Any, question: str, thread_id: str, user_id: str) -> ArmResult:
    """跑一轮。``use_user`` 必须包住调用：keeper 的身份是从 ContextVar 读的。"""
    from langchain_core.messages import HumanMessage

    from autoparts.agent.request_scope import use_user

    result = ArmResult()
    config = {"configurable": {"thread_id": thread_id}}
    try:
        with use_user(user_id):
            state = await asyncio.wait_for(
                runtime.graph.ainvoke({"messages": [HumanMessage(question)]}, config=config),
                timeout=240,
            )
        messages = list(state["messages"])
        result.answered = True
        result.answer = _answer_text(messages)
        for message in messages:
            for call in getattr(message, "tool_calls", None) or ():
                if isinstance(call, dict):
                    name, args = str(call.get("name") or ""), call.get("args") or {}
                else:
                    name, args = str(getattr(call, "name", "")), getattr(call, "args", {}) or {}
                if name:
                    result.tools.append((name, json.dumps(args, ensure_ascii=False)))
    except TimeoutError:
        result.error = "超时"
    except Exception as exc:  # 网关 503 / 鉴权失败都在这里
        result.error = f"{type(exc).__name__}: {exc}"
    return result


def _hit(case: DialogueCase, result: ArmResult) -> bool:
    """命中 = 说过该说的字面，或者做过该做的动作。两种断言取或。"""
    if not result.answered:
        return False
    text_hit = any(token in result.answer for token in case.expect) if case.expect else False
    tool_hit = False
    if case.expect_tool:
        name, token = case.expect_tool
        tool_hit = any(called == name and token in args for called, args in result.tools)
    return text_hit or tool_hit


def _snapshot(keeper: Any) -> dict[str, Any]:
    """记忆里到底写进去了什么。``recent_queries`` 每轮都写，不算数。"""
    prefs = keeper.load_preferences()
    return {
        "stable": {key: value for key, value in prefs.items() if key in STABLE_PREFERENCE_KEYS},
        "notes": len([n for n in prefs.get("notes") or [] if isinstance(n, dict)]),
        "episodes": len(keeper.all_episodes()),
    }


def _validity(case: DialogueCase, snapshot: dict[str, Any], setup_tools: int) -> str:
    """空字符串 = 有效；否则是「这条案例本身没立起来」的原因。"""
    if case.kind == "preference" and not snapshot["stable"]:
        return "偏好没被规则抽出来（写侧失效，不是模型的问题）"
    if case.kind == "note" and not snapshot["notes"]:
        return "模型没调 remember，备注为空（写侧失效）"
    if case.kind == "episode":
        if not snapshot["episodes"]:
            return "情节没归档（_worth_remembering 没过或 thread_id 缺失）"
        if setup_tools == 0:
            return "交代那轮没调任何工具（任务不真实，情节无内容）"
    if case.kind == "retrieval" and snapshot["notes"] < len(case.seed_notes):
        return "种子备注没写进库"
    return ""


async def run(
    cases: tuple[DialogueCase, ...] = CASES, *, repeats: int = 1, mongo_uri: str = ""
) -> dict[str, Any]:
    import httpx

    from autoparts.agent.harness.config import load_harness_config
    from autoparts.agent.harness.middlewares import build_middlewares
    from autoparts.agent.memory import (
        DEFAULT_MEMORY_CONFIG,
        MEMORY_USAGE_PROMPT,
        MemoryKeeper,
        memory_tools,
    )
    from autoparts.agent.prompts import load_prompt
    from autoparts.agent.runtime import build_agent
    from autoparts.infrastructure.erp import ErpClient
    from autoparts.infrastructure.mock_erp.app import create_app as create_mock_erp
    from autoparts.infrastructure.mock_erp.store import MockErpStore
    from autoparts.mcp.deps import build_dependencies
    from autoparts.mcp.server import create_server

    missing = _REQUIRED_KINDS - {case.kind for case in cases}
    if missing:
        raise SystemExit(f"案例没覆盖这些机制：{sorted(missing)}")

    model = _live_model()  # 与生产同一条路径（.env 的 LLM_MODEL）
    store = MockErpStore()
    # 两臂共用同一个后端，靠 user_id 隔离；--mongo 时换成真 Mongo（同一个集合，模拟线上）
    backend = _eval_backend(mongo_uri)
    rows: list[dict[str, Any]] = []

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=create_mock_erp(store)), base_url="http://mock.erp"
    ) as erp:
        server = create_server(build_dependencies(ErpClient("http://mock.erp", client=erp)))
        async with AsyncExitStack() as stack:
            tools, checkpointer = await _tools_and_checkpointer(stack, server)
            # ``remember`` / ``read_memory`` 在生产里是 api 层的 extras（见 api/app.py），
            # 不在 MCP 工具集里。漏掉它们，测出来的是「模型不会用不存在的工具」。
            extras = [*memory_tools(backend, DEFAULT_MEMORY_CONFIG)]
            # 提示词也要跟生产一致：api 层在开启记忆工具时会拼上这段规范，
            # 漏了它就是「把能力藏在工具箱里」，测出来的是模型不知道有这条路。
            prompt = f"{load_prompt()}\n{MEMORY_USAGE_PROMPT}\n"
            runtime = build_agent(
                [*tools, *extras],
                model=model,  # type: ignore[arg-type]
                prompt=prompt,
                middlewares=build_middlewares(load_harness_config(), memory=backend),
                checkpointer=checkpointer,
            )
            for run_index in range(repeats):
                for case in cases:
                    tag = f"{case.id}-r{run_index}"
                    user_a, user_b = f"dialogue-{tag}-a", f"dialogue-{tag}-b"
                    keeper_a = MemoryKeeper(backend, user_a, DEFAULT_MEMORY_CONFIG)

                    setup_tools = 0
                    if case.kind == "retrieval":
                        for index, text in enumerate(case.seed_notes):
                            keeper_a.remember(text, key=f"seed{index}")
                    else:
                        setup = await _turn(runtime, case.setup, f"{tag}-a1", user_a)
                        setup_tools = len(setup.tools)

                    # 自检 1：arm A 交代完，记忆里必须真有东西
                    snapshot = _snapshot(keeper_a)
                    invalid = _validity(case, snapshot, setup_tools)

                    # 自检 2：arm B 必须先验空，否则「两臂」不成立
                    leaked = _snapshot(MemoryKeeper(backend, user_b, DEFAULT_MEMORY_CONFIG))
                    if leaked["notes"] or leaked["stable"] or leaked["episodes"]:
                        raise RuntimeError(f"用户隔离失效：{user_b} 竟然有记忆 {leaked}")

                    with_memory = await _turn(runtime, case.probe, f"{tag}-a2", user_a)
                    without = await _turn(runtime, case.probe, f"{tag}-b1", user_b)

                    hit_a, hit_b = _hit(case, with_memory), _hit(case, without)
                    rows.append(
                        {
                            "id": case.id,
                            "kind": case.kind,
                            "repeat": run_index,
                            "valid": not invalid,
                            "invalid_reason": invalid,
                            "with_memory": hit_a,
                            "without_memory": hit_b,
                            "effective": bool(hit_a and not hit_b and not invalid),
                            "setup_tools": setup_tools,
                            "memory": snapshot,
                            "with_answer": with_memory.answer[:200],
                            "without_answer": without.answer[:200],
                            "error": with_memory.error or without.error,
                        }
                    )
                    flags = (
                        f"有记忆={'PASS' if hit_a else 'FAIL'} 无记忆={'PASS' if hit_b else 'FAIL'}"
                    )
                    suffix = f"  ⚠ 无效：{invalid}" if invalid else ""
                    if not suffix and hit_a and hit_b:
                        suffix = "  ⚠ 两臂都命中：这条测不出记忆"
                    if rows[-1]["error"]:
                        suffix = f"  ⚠ {rows[-1]['error']}"
                    print(f"{tag:<24}{flags}{suffix}", flush=True)

    return _summarize(rows)


def _summarize(rows: list[dict[str, Any]]) -> dict[str, Any]:
    valid = [row for row in rows if row["valid"]]
    by_kind: dict[str, dict[str, Any]] = {}
    for row in rows:
        bucket = by_kind.setdefault(
            row["kind"], {"cases": 0, "valid": 0, "with_memory": 0, "without_memory": 0}
        )
        bucket["cases"] += 1
        bucket["valid"] += int(row["valid"])
        bucket["with_memory"] += int(row["with_memory"])
        bucket["without_memory"] += int(row["without_memory"])
    total = len(valid) or 1
    effective = sum(1 for row in valid if row["effective"])
    return {
        "cases": rows,
        "runs": len(rows),
        "valid_runs": len(valid),
        "invalid_runs": len(rows) - len(valid),
        "effective": effective,
        "effective_rate": round(effective / total, 3),
        "with_memory_rate": round(sum(1 for row in valid if row["with_memory"]) / total, 3),
        "without_memory_rate": round(sum(1 for row in valid if row["without_memory"]) / total, 3),
        "both_hit_runs": sum(1 for row in valid if row["with_memory"] and row["without_memory"]),
        "by_kind": by_kind,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="端到端记忆 A/B（真模型）")
    parser.add_argument(
        "--live",
        action="store_true",
        help="真的要打模型（按 token 计费）。不加就只打印说明并退出",
    )
    parser.add_argument("--repeats", type=int, default=1, help="每条案例重复几次（模型有方差）")
    parser.add_argument("--json", action="store_true")
    parser.add_argument(
        "--mongo",
        default="",
        help="用真 MongoDB 跑（如 mongodb://127.0.0.1:27017），默认内存后端",
    )
    args = parser.parse_args(argv)

    if not args.live:
        print(
            "端到端 A/B 要真模型，按 token 计费，所以不给默认跑。\n"
            "记忆的常规评测是零模型调用的：python -m evals.memory.bench\n"
            "确实是必须验证「模型会不会用记忆」时再加 --live（单次约 12 次调用）。"
        )
        return 0

    report = asyncio.run(run(repeats=max(1, args.repeats), mongo_uri=args.mongo))
    report["backend"] = "mongo" if args.mongo else "memory"
    RESULTS_PATH.parent.mkdir(parents=True, exist_ok=True)
    RESULTS_PATH.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print(
            f"\n有效 {report['valid_runs']}/{report['runs']} 次"
            f"（无效 {report['invalid_runs']} 次，已从分母剔除）"
        )
        print(
            f"生效率 {report['effective_rate']:.0%}｜有记忆 {report['with_memory_rate']:.0%}"
            f"｜无记忆 {report['without_memory_rate']:.0%}｜两臂都命中 {report['both_hit_runs']} 次"
        )
        for kind, stats in sorted(report["by_kind"].items()):
            print(
                f"  {kind:<11} 用例 {stats['cases']} 次（有效 {stats['valid']}）"
                f" 有记忆 {stats['with_memory']} 无记忆 {stats['without_memory']}"
            )
        print(
            "\n生效率 = 「有记忆答对」且「没记忆答不对」的占比。"
            "两臂都命中说明这条案例测不出记忆；无效说明写侧就没立起来。"
        )

    if any(row["error"] for row in report["cases"]):
        print("\n有案例报错，本次结果不可用（真模型/网关问题，不是记忆的问题）。")
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
