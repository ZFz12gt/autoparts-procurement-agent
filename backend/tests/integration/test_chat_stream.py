"""流式对话集成测试：主干事件、持久化、错误分支与回合锁。

用真的 MCP 工具链 + 脚本化模型，读真的 SSE 帧。断言重点是**顺序**与**落库/鉴权**：
前端靠主干顺序画卡片，错误帧与锁的问题则只有走完整链路才暴露。
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import replace
from typing import Any

import httpx
import pytest
from fastmcp import FastMCP
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage
from langchain_core.outputs import ChatResult

from autoparts.agent.harness.config import DEFAULT_CONFIG
from autoparts.agent.harness.review_gate import ReviewGate
from autoparts.api.app import create_app
from autoparts.api.session import InMemoryConversationStore
from autoparts.sessions import Session
from autoparts.settings import get_settings
from autoparts.shared.errors import BusinessError
from fakes import ScriptedChatModel


class RecordingGrader:
    """只回一句话的假 grader，记录收到的提示词。"""

    def __init__(self, content: str = '{"verdict": "satisfied", "reason": "符合标准"}') -> None:
        self.content = content
        self.prompts: list[str] = []

    async def ainvoke(self, input: Any, **kwargs: Any) -> Any:
        self.prompts.append(str(input[-1].content))
        return type("R", (), {"content": self.content})()


@asynccontextmanager
async def chat_client(
    mcp_server: FastMCP,
    model: Any,
    *,
    store: InMemoryConversationStore | None = None,
    reviewer: ReviewGate | None = None,
) -> AsyncIterator[httpx.AsyncClient]:
    app = create_app(
        tool_source=mcp_server,
        model=model,
        store=store or InMemoryConversationStore(),
        # 不显式关掉的话，本机 .env 里的 MONGO_URI 会让用例变成「必须有 Mongo 在跑」
        settings=get_settings().model_copy(update={"mongo_uri": None}),
        reviewer=reviewer or ReviewGate(DEFAULT_CONFIG, grader=RecordingGrader()),
    )
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://api.test") as client:
            yield client


async def read_events(response: httpx.Response) -> list[tuple[str, dict[str, Any]]]:
    """把 SSE 流拆成 [(事件名, data)]。"""
    events: list[tuple[str, dict[str, Any]]] = []
    name: str | None = None
    async for line in response.aiter_lines():
        if line.startswith("event: "):
            name = line.removeprefix("event: ")
        elif line.startswith("data: ") and name:
            events.append((name, json.loads(line.removeprefix("data: "))))
            name = None
    return events


#: 镜像流：进度条/动画另读，不算「聊天区主干」。
_SIDE_CHANNELS = frozenset({"phase", "thinking", "tool_args", "tool_result"})


def names(events: list[tuple[str, dict[str, Any]]]) -> list[str]:
    return [name for name, _ in events if name not in _SIDE_CHANNELS]


def phases(events: list[tuple[str, dict[str, Any]]]) -> list[str]:
    return [data["phase"] for name, data in events if name == "phase"]


def _text(message: BaseMessage) -> str:
    return message.content if isinstance(message.content, str) else str(message.content)


def talking_model(answer: str = "当前有 3 条低于安全库存。") -> ScriptedChatModel:
    return ScriptedChatModel(
        responses=[
            AIMessage(
                content="",
                tool_calls=[
                    {"name": "inventory_warning", "args": {}, "id": "call-1", "type": "tool_call"}
                ],
            ),
            AIMessage(content=answer),
        ]
    )


async def test_single_turn_stream_contract(mcp_server: FastMCP) -> None:
    async with chat_client(mcp_server, talking_model()) as client:
        async with client.stream("POST", "/api/chat", json={"message": "查低库存"}) as response:
            assert response.status_code == 200
            assert response.headers["content-type"].startswith("text/event-stream")
            events = await read_events(response)

    # 主干顺序：库存类提问会评审一次，其余是工具卡片 + 两块 token
    assert names(events) == [
        "start",
        "tool_start",
        "tool_end",
        "token",
        "token",
        "review",
        "done",
    ]
    tool_start = next(data for name, data in events if name == "tool_start")
    assert tool_start["id"] and tool_start["name"] == "inventory_warning"
    assert tool_start["arguments"] == {}

    # 工具镜像事件：同一 id，args → start → result → end
    tool_order = [name for name, _ in events if name.startswith("tool_")]
    assert tool_order == ["tool_args", "tool_start", "tool_result", "tool_end"]
    by_name = {name: data for name, data in events if name.startswith("tool_")}
    assert len({data["id"] for data in by_name.values()}) == 1
    assert '"total":3' in str(by_name["tool_result"]["content"])
    tool_end = by_name["tool_end"]
    assert tool_end["ok"] is True and '"total":3' in str(tool_end["preview"])

    # token 拼起来就是最终答案，并计入工具调用数
    tokens = "".join(data["text"] for name, data in events if name == "token")
    done = events[-1][1]
    assert tokens == done["answer"] and done["toolCalls"] == 1

    # 动画与阶段：thinking 成对且在第一个实质帧前；阶段顺序固定、全部在 done 之前
    states = [data["state"] for name, data in events if name == "thinking"]
    assert states == ["start", "end"]
    first_thinking = next(i for i, (name, _) in enumerate(events) if name == "thinking")
    assert first_thinking < max(i for i, (name, _) in enumerate(events) if name == "thinking")
    assert phases(events) == ["planning", "executing", "reviewing", "result"]
    assert all(data["label"] for name, data in events if name == "phase")
    last_phase = max(i for i, (name, _) in enumerate(events) if name == "phase")
    assert events[last_phase][1]["phase"] == "result" and last_phase < len(events) - 1


async def test_greeting_skips_the_review_stage(mcp_server: FastMCP) -> None:
    model = ScriptedChatModel(responses=[AIMessage(content="你好，需要查什么？")])
    async with chat_client(mcp_server, model) as client:
        async with client.stream("POST", "/api/chat", json={"message": "你好"}) as response:
            events = await read_events(response)

    assert phases(events) == ["planning", "executing", "result"]
    assert not any(name == "review" for name, _ in events)


async def test_turn_is_persisted_and_second_turn_reuses_history(mcp_server: FastMCP) -> None:
    model = talking_model()
    store = InMemoryConversationStore()
    async with chat_client(mcp_server, model, store=store) as client:
        async with client.stream("POST", "/api/chat", json={"message": "查低库存"}) as first:
            session_id = (await read_events(first))[0][1]["sessionId"]
        session = store.get(str(session_id))
        assert session is not None
        assert [message.type for message in session.messages] == ["human", "ai"]
        assert session.title == "查低库存"
        # 中间的工具调用不落库：它会把下一次对话的上下文预算吃光
        assert not any(message.type == "tool" for message in session.messages)

        async with client.stream(
            "POST", "/api/chat", json={"message": "那价格呢", "session_id": session_id}
        ) as second:
            assert second.status_code == 200
            await read_events(second)

    later = model.calls[-1]
    assert any(_text(message) == "查低库存" for message in later[:-1])


async def test_bad_session_and_empty_message_are_rejected_before_streaming(
    mcp_server: FastMCP,
) -> None:
    store = InMemoryConversationStore()
    async with chat_client(mcp_server, talking_model(), store=store) as client:
        unknown = await client.post("/api/chat", json={"message": "查低库存", "session_id": "nope"})
        assert unknown.status_code == 409
        assert unknown.json()["error"]["error_type"] == "business"

        async with client.stream(
            "POST", "/api/chat", json={"message": "查低库存", "user_id": "u1"}
        ) as first:
            session_id = (await read_events(first))[0][1]["sessionId"]
        forbidden = await client.post(
            "/api/chat",
            json={"message": "继续", "session_id": session_id, "user_id": "u2"},
        )
        assert forbidden.status_code == 403
        assert forbidden.json()["error"]["error_type"] == "business"

        empty = await client.post("/api/chat", json={"message": ""})
        assert empty.status_code == 422


class BrokenModel(ScriptedChatModel):
    def _generate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: Any = None,
        **kwargs: Any,
    ) -> ChatResult:
        raise RuntimeError("上游模型 502")


class AppErrorModel(ScriptedChatModel):
    def _generate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: Any = None,
        **kwargs: Any,
    ) -> ChatResult:
        raise BusinessError("调模型次数超限", hint="稍后再试或换一个会话")


async def test_model_crash_app_error_and_empty_answer_become_error_frames(
    mcp_server: FastMCP,
) -> None:
    async with chat_client(mcp_server, BrokenModel(responses=[AIMessage(content="x")])) as client:
        async with client.stream("POST", "/api/chat", json={"message": "在吗"}) as response:
            assert response.status_code == 200
            events = await read_events(response)
    assert names(events) == ["start", "error"]
    assert events[-1][1]["errorType"] == "system" and events[-1][1]["hint"]

    async with chat_client(mcp_server, AppErrorModel(responses=[AIMessage(content="x")])) as client:
        async with client.stream("POST", "/api/chat", json={"message": "在吗"}) as response:
            events = await read_events(response)
    assert events[-1][0] == "error"
    assert events[-1][1]["errorType"] == "business"
    assert events[-1][1]["hint"] == "稍后再试或换一个会话"

    store = InMemoryConversationStore()
    empty_model = ScriptedChatModel(responses=[AIMessage(content="")])
    async with chat_client(mcp_server, empty_model, store=store) as client:
        async with client.stream("POST", "/api/chat", json={"message": "在吗"}) as response:
            events = await read_events(response)
    assert names(events) == ["start", "error"]
    assert "没有给出回答" in str(events[-1][1]["message"])
    assert all(summary.turn_count == 0 for summary in store.list())


async def test_trace_carries_model_spans_and_first_token(mcp_server: FastMCP) -> None:
    async with chat_client(mcp_server, talking_model()) as client:
        async with client.stream("POST", "/api/chat", json={"message": "查低库存"}) as response:
            await read_events(response)
        records = (await client.get("/api/traces")).json()["records"]

    record = records[0]
    assert record["modelCalls"] >= 2
    assert record["firstTokenMs"] is not None
    assert record["modelTimeRatio"] is not None
    assert len(record["models"]) == record["modelCalls"]
    # 脚本模型不回 usage：记 0，但不能因此少了 models 这一栏
    assert record["inputTokens"] == 0


class RebuildingStore(InMemoryConversationStore):
    """读历史时重建消息对象（不带 id），与 Mongo 的读取路径一致。"""

    async def aget(self, session_id: str) -> Session | None:
        session = await super().aget(session_id)
        if session is None:
            return None
        rebuilt = [
            AIMessage(content=_text(item))
            if isinstance(item, AIMessage)
            else HumanMessage(content=_text(item))
            for item in session.messages
        ]
        return replace(session, messages=rebuilt)


async def test_repeated_turns_do_not_duplicate_history(mcp_server: FastMCP) -> None:
    model = talking_model()
    store = RebuildingStore()
    session_id: str | None = None
    async with chat_client(mcp_server, model, store=store) as client:
        for _ in range(3):
            payload = {"message": "查低库存", "session_id": session_id}
            async with client.stream("POST", "/api/chat", json=payload) as response:
                events = await read_events(response)
            assert not any(name == "error" for name in names(events))
            session_id = events[0][1]["sessionId"]

    asked = [_text(message) for message in model.calls[-1]]
    assert asked.count("查低库存") == 3


async def test_order_info_frame_then_resume(mcp_server: FastMCP) -> None:
    model = ScriptedChatModel(
        responses=[
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "name": "request_order_info",
                        "args": {"intent": "create"},
                        "id": "call-info",
                        "type": "tool_call",
                    }
                ],
            ),
            AIMessage(content="订单信息已补齐：零件 1，10 件，单价 25.50。"),
        ]
    )
    async with chat_client(mcp_server, model) as client:
        async with client.stream("POST", "/api/chat", json={"message": "给零件 1 下个单"}) as first:
            events = await read_events(first)
            session_id = events[0][1]["sessionId"]

        pending = [data for name, data in events if name in {"interrupt", "approval"}]
        assert len(pending) == 1, names(events)
        frame = pending[0]
        assert frame["kind"] == "order_info"
        assert frame["missingFields"] == ["lines"]
        assert frame["approvalId"]

        async with client.stream(
            "POST",
            "/api/chat/resume",
            json={
                "session_id": session_id,
                "approval_id": frame["approvalId"],
                "data": {"lines": [{"part_id": 1, "quantity": 10, "unit_price": 25.5}]},
            },
        ) as resumed:
            after = await read_events(resumed)

    assert names(after)[-1] == "done"
    assert "10 件" in after[-1][1]["answer"]


async def test_caller_rubric_forces_a_review_even_for_a_greeting(
    mcp_server: FastMCP,
) -> None:
    grader = RecordingGrader()
    reviewer = ReviewGate(DEFAULT_CONFIG, grader=grader)
    model = ScriptedChatModel(responses=[AIMessage(content="你好，需要查什么？")])

    async with chat_client(mcp_server, model, reviewer=reviewer) as client:
        async with client.stream(
            "POST",
            "/api/chat",
            json={"message": "你好", "review_rubric": "1. 必须先打招呼"},
        ) as response:
            events = await read_events(response)

    review = [data for name, data in events if name == "review"]
    assert review and review[0]["verdict"] == "satisfied"
    assert "1. 必须先打招呼" in grader.prompts[0]


async def test_review_result_is_persisted_for_the_session_state(
    mcp_server: FastMCP,
) -> None:
    reviewer = ReviewGate(DEFAULT_CONFIG, grader=RecordingGrader())
    model = ScriptedChatModel(responses=[AIMessage(content="当前 3 条库存")])

    async with chat_client(mcp_server, model, reviewer=reviewer) as client:
        async with client.stream("POST", "/api/chat", json={"message": "库存还有多少"}) as response:
            events = await read_events(response)
        session_id = events[0][1]["sessionId"]
        state = (await client.get(f"/api/chat/{session_id}/state")).json()

    assert state["interrupted"] is False
    assert state["review"]["verdict"] == "satisfied"
    assert state["review"]["attempt"] == 1


async def test_degraded_app_still_answers_without_tools(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    model = ScriptedChatModel(responses=[AIMessage(content="现在查不了库存，请稍后再试。")])
    import functools

    from autoparts.api import app as app_module

    monkeypatch.setattr(
        app_module,
        "open_tools_or_empty",
        functools.partial(app_module.open_tools_or_empty, retries=1, backoff=0),
    )
    app = create_app(
        tool_source="http://127.0.0.1:1/sse",
        model=model,
        settings=get_settings().model_copy(update={"mongo_uri": None}),
    )

    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://api.test") as client:
            async with client.stream("POST", "/api/chat", json={"message": "查低库存"}) as response:
                events = await read_events(response)

    main = names(events)
    assert main[0] == "start" and main[-1] == "done"
    assert not any(name == "error" for name in main)
    assert "查不了库存" in events[-1][1]["answer"]


class SlowModel(ScriptedChatModel):
    delay: float = 0.05

    async def _astream(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: Any = None,
        **kwargs: Any,
    ) -> Any:
        await asyncio.sleep(self.delay)
        async for chunk in super()._astream(messages, stop, run_manager, **kwargs):
            yield chunk


class FlakyModel(ScriptedChatModel):
    boom: bool = True

    def _generate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: Any = None,
        **kwargs: Any,
    ) -> ChatResult:
        if self.boom:
            self.boom = False
            raise RuntimeError("第一次必炸")
        return super()._generate(messages, stop, run_manager, **kwargs)


async def post_turn(
    client: httpx.AsyncClient, message: str, *, session_id: str | None = None
) -> tuple[list[tuple[str, dict[str, Any]]], str]:
    payload: dict[str, Any] = {"message": message, "user_id": "u1"}
    if session_id is not None:
        payload["session_id"] = session_id
    async with client.stream("POST", "/api/chat", json=payload) as response:
        events = await read_events(response)
    return events, events[0][1]["sessionId"]


async def test_turn_lock_serializes_concurrent_turns_and_releases_on_crash(
    mcp_server: FastMCP,
) -> None:
    model = SlowModel(
        responses=[AIMessage(content="第一次的答案"), AIMessage(content="第二次的答案")]
    )
    async with chat_client(mcp_server, model) as client:
        _, session_id = await post_turn(client, "第一个问题")
        second = asyncio.create_task(post_turn(client, "第二个问题", session_id=session_id))
        await asyncio.sleep(0.01)
        third = asyncio.create_task(post_turn(client, "第三个问题", session_id=session_id))
        (second_events, _), (third_events, _) = await asyncio.gather(second, third)

    assert names(second_events)[-1] == "done"
    assert names(third_events)[-1] == "done"
    third_input = "".join(str(getattr(message, "content", "")) for message in model.calls[-1])
    assert "第一次的答案" in third_input and "第二次的答案" in third_input

    crashing = FlakyModel(responses=[AIMessage(content="好了")])
    async with chat_client(mcp_server, crashing) as client:
        first, session_id = await post_turn(client, "第一个问题")
        second, _ = await asyncio.wait_for(
            post_turn(client, "第二个问题", session_id=session_id), timeout=5
        )
    assert names(first) == ["start", "error"]
    assert names(second)[-1] == "done"


class BrokenStore(InMemoryConversationStore):
    """落库必炸：模拟 Mongo 抖动或会话被 LRU 淘汰。"""

    async def aappend(self, *args: Any, **kwargs: Any) -> Session:
        raise RuntimeError("mongo 抖了一下")


async def test_persist_failure_still_emits_done(mcp_server: FastMCP) -> None:
    model = ScriptedChatModel(responses=[AIMessage(content="在的")])
    async with chat_client(mcp_server, model, store=BrokenStore()) as client:
        async with client.stream("POST", "/api/chat", json={"message": "在吗"}) as response:
            events = await read_events(response)

    assert "error" not in names(events)
    assert events[-1][0] == "done" and events[-1][1]["answer"] == "在的"
