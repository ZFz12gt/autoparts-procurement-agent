"""可观测性：一次回合的 trace。

旧的 test_observability.py 测的是 Langfuse 上报；这里测同一条底线——**一个回合结束后
能不能复盘它**：走了哪些阶段、调了哪些工具、各花多久、评审判了什么。
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import httpx
from fastmcp import FastMCP
from langchain_core.messages import AIMessage

from autoparts.agent.tracing import MAX_TOOL_SPANS, TraceRecorder, route_stats
from autoparts.api.app import create_app
from autoparts.api.session import InMemoryConversationStore
from autoparts.settings import Settings
from fakes import ScriptedChatModel

INVENTORY_ARGS: dict[str, Any] = {}

#: 只开观测开关的最小合法配置：phases 必须四个且有序，其余段可省（省＝用默认）。
HARNESS_YAML_TRACE_OFF = """\
phases:
  - name: planning
    label: 规划中
  - name: executing
    label: 执行中
  - name: reviewing
    label: 审查中
  - name: result
    label: 已完成
observability:
  trace_phase_transitions: false
"""


@asynccontextmanager
async def api(mcp_server: FastMCP, model: ScriptedChatModel) -> AsyncIterator[httpx.AsyncClient]:
    app = create_app(tool_source=mcp_server, model=model, store=InMemoryConversationStore())
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://api.test") as client:
            yield client


async def read_events(response: httpx.Response) -> list[tuple[str, dict[str, Any]]]:
    events: list[tuple[str, dict[str, Any]]] = []
    name: str | None = None
    async for line in response.aiter_lines():
        if line.startswith("event: "):
            name = line.removeprefix("event: ")
        elif line.startswith("data: ") and name:
            events.append((name, json.loads(line.removeprefix("data: "))))
            name = None
    return events


def tool_model() -> ScriptedChatModel:
    return ScriptedChatModel(
        responses=[
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "name": "inventory_warning",
                        "args": INVENTORY_ARGS,
                        "id": "c1",
                        "type": "tool_call",
                    }
                ],
            ),
            AIMessage(content="有 3 条低于安全库存。"),
        ]
    )


# ---------------------------------------------------------------- 记录器本身


def test_recorder_collects_phases_tools_and_duration() -> None:
    recorder = TraceRecorder(session_id="s1", question="哪些件缺货")
    recorder.phase("planning")
    recorder.phase("planning")  # 重复阶段只记一次：进度条语义
    recorder.phase("executing")
    recorder.tool_started("run-1", "inventory_warning")
    recorder.tool_finished("run-1", "inventory_warning", ok=True)
    recorder.reviewed("pass", 1, "数据完整")

    trace = recorder.finish(status="done")

    assert trace["phases"] == ["planning", "executing"]
    span = trace["tools"][0]
    assert span["name"] == "inventory_warning"
    assert span["ok"] is True
    assert span["errorType"] is None
    assert span["durationMs"] >= 0
    assert trace["review"]["verdict"] == "pass"
    assert trace["attempts"] == 1
    assert trace["durationMs"] >= 0
    assert trace["status"] == "done"


def test_recorder_caps_tool_spans() -> None:
    """异常循环里工具会被调几百次：trace 不能跟着无限长。"""
    recorder = TraceRecorder(session_id="s", question="q")
    for index in range(MAX_TOOL_SPANS + 5):
        recorder.tool_started(str(index), "t")
        recorder.tool_finished(str(index), "t", ok=True)

    trace = recorder.finish(status="done")

    assert len(trace["tools"]) == MAX_TOOL_SPANS
    assert trace["toolCount"] == MAX_TOOL_SPANS + 5


def test_tool_finish_without_start_still_records() -> None:
    """兜底路径（中间件拦下的工具）没有 start 事件，也必须留下痕迹。"""
    recorder = TraceRecorder(session_id="s", question="q")
    recorder.tool_finished("ghost", "generate_document", ok=False, error_type="param")

    trace = recorder.finish(status="error", error="格式不对")

    assert trace["tools"][0]["name"] == "generate_document"
    assert trace["tools"][0]["errorType"] == "param"
    assert trace["error"] == "格式不对"


# ---------------------------------------------------------------- 真回合


async def test_trace_is_queryable_after_a_turn(mcp_server: FastMCP) -> None:
    async with api(mcp_server, tool_model()) as client:
        async with client.stream("POST", "/api/chat", json={"message": "哪些件缺货"}) as r:
            events = await read_events(r)
        session_id = events[0][1]["sessionId"]
        records = (await client.get("/api/traces", params={"session_id": session_id})).json()

    assert records["total"] == 1
    trace = records["records"][0]
    assert trace["question"] == "哪些件缺货"
    assert trace["status"] == "done"
    assert trace["phases"][0] == "planning"
    assert trace["phases"][-1] == "result"
    assert trace["tools"][0]["name"] == "inventory_warning"
    assert trace["tools"][0]["ok"] is True
    assert trace["toolCount"] == 1


async def test_failed_turn_is_recorded_with_status(mcp_server: FastMCP) -> None:
    """失败也要留 trace：出问题的那一轮才是最有价值的一轮。"""
    model = ScriptedChatModel(
        responses=[
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "name": "generate_document",
                        "args": {"title": "报告", "content": "正文", "format": "pdf"},
                        "id": "c1",
                        "type": "tool_call",
                    }
                ],
            ),
            AIMessage(content="换个格式重来。"),
        ]
    )
    async with api(mcp_server, model) as client:
        async with client.stream("POST", "/api/chat", json={"message": "导出 pdf"}) as r:
            events = await read_events(r)
        session_id = events[0][1]["sessionId"]
        trace = (await client.get("/api/traces")).json()["records"][0]

    assert trace["sessionId"] == session_id
    assert trace["status"] == "done"  # 工具失败但回合正常收尾
    assert trace["tools"][0]["ok"] is False
    assert trace["tools"][0]["errorType"] == "param"


async def test_traces_can_be_filtered_by_session(mcp_server: FastMCP) -> None:
    model = ScriptedChatModel(responses=[AIMessage(content="库存充足。")])
    async with api(mcp_server, model) as client:
        for _ in range(2):
            async with client.stream("POST", "/api/chat", json={"message": "库存够吗"}) as r:
                await read_events(r)
        everything = (await client.get("/api/traces")).json()
        nothing = (await client.get("/api/traces", params={"session_id": "nope"})).json()

    assert everything["total"] == 2
    assert nothing["total"] == 0


async def test_trace_can_be_switched_off_by_config(mcp_server: FastMCP, tmp_path: Path) -> None:
    """开关是「要不要落库」，不是「存了但不显示」：关掉后请求路径上一次写入都不做，
    回合本身照常跑完（阶段、答案、done 帧一个不少）。"""
    harness = tmp_path / "harness.yaml"
    harness.write_text(HARNESS_YAML_TRACE_OFF, encoding="utf-8")
    app = create_app(
        tool_source=mcp_server,
        model=ScriptedChatModel(responses=[AIMessage(content="库存充足。")]),
        store=InMemoryConversationStore(),
        settings=Settings().model_copy(update={"harness_config": harness}),
    )
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://api.test") as client:
            async with client.stream("POST", "/api/chat", json={"message": "库存够吗"}) as r:
                events = await read_events(r)
            records = (await client.get("/api/traces")).json()

    assert [name for name, _ in events if name == "phase"]  # 阶段照发
    assert events[-1][0] == "done"
    assert records["total"] == 0


# ---------------------------------------------------------------- 编排顺序


def test_api_waits_for_a_listening_mcp() -> None:
    """「已启动」不等于「已在监听」：这段窗口里 api 会连不上 MCP 并静默降级成无工具。

    真实踩过：compose 起来后 /ready 返回 503、tools=0，手动重启 api 就好了。
    这不是偶发，是可复现的启动竞态。
    """
    root = __import__("pathlib").Path(__file__).resolve().parents[3]
    text = (root / "docker-compose.yml").read_text(encoding="utf-8")

    assert "condition: service_healthy" in text
    assert "condition: service_started" not in text


def test_route_source_is_recorded_in_the_trace() -> None:
    """混合路由的两个失败模式看起来一样、原因完全不同：
    「规则没命中」是关键词要补，「模型也判不准」是分类指令要改。"""
    trace = TraceRecorder(session_id="s1", question="这玩意儿还能用多久")
    trace.routed(source="fallback", task_type="default", review=True)

    payload = trace.finish(status="done")

    assert payload["route"]["source"] == "fallback"
    assert payload["route"]["review"] == "true"


def test_route_stats_tell_the_two_failure_modes_apart() -> None:
    records = [
        {"route": {"source": "rule", "review": "false"}},
        {"route": {"source": "rule", "review": "true"}},
        {"route": {"source": "model", "review": "true"}},
        {"route": {"source": "fallback", "review": "true"}},
        {"status": "done"},  # 没有 route 的旧记录不该影响统计
    ]

    stats = route_stats(records)

    assert stats["total"] == 4
    assert stats["bySource"] == {"rule": 2, "model": 1, "fallback": 1}
    assert stats["ruleHitRate"] == 0.5
    assert stats["reviewRate"] == 0.75


def test_route_stats_of_an_empty_set() -> None:
    assert route_stats([]) == {
        "total": 0,
        "bySource": {},
        "reviewRate": 0.0,
        "ruleHitRate": 0.0,
    }


async def test_route_stats_endpoint_aggregates_stored_traces(mcp_server: FastMCP) -> None:
    """「规则省了几次模型调用」要能直接查，而不是翻日志自己数。"""
    model = ScriptedChatModel(responses=[AIMessage(content="库存充足。")])
    async with api(mcp_server, model) as client:
        async with client.stream("POST", "/api/chat", json={"message": "库存够吗"}) as r:
            await read_events(r)
        stats = (await client.get("/api/stats/routes")).json()

    assert stats["total"] == 1
    assert stats["bySource"] == {"rule": 1}
    assert stats["ruleHitRate"] == 1.0
