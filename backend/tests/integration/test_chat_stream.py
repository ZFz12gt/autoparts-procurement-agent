"""流式对话的集成测试。

用真的 MCP 工具链 + 脚本化模型，读真的 SSE 帧。断言的重点是**顺序**：
start → tool_start → tool_end → token… → done。前端就是靠这个顺序画卡片和逐字输出的，
顺序错了界面会错乱，但 HTTP 状态码仍然是 200，所以只能在这里测。

phase 事件、thinking 与 tool_* 的镜像事件是几条独立的流：进度条读 phase，
动画读 thinking，聊天区读 token/tool_start/tool_end。所以 ``names()`` 只留下
「聊天区主干」，其余的单独断言——否则每加一种镜像事件，这些用例全都要改。
"""

from __future__ import annotations

import asyncio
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
        # 这几条用例验的是流与落库失败的处理，不需要真库：不显式关掉的话，
        # 本机 .env 里的 MONGO_URI 会让它们变成「必须有 Mongo 在跑」。
        settings=get_settings().model_copy(update={"mongo_uri": None}),
        # 默认给一个「一定判通过」的 grader。不给的话评审会用脚本模型自己当判官，
        # 它只会重复同一句答案，于是被打回重试到 max_iterations——帧里就会
        # 出现好几轮 phase/review，这些用例断言了个寂寞（改动前它们能过，
        # 只是因为图先撞上 LangGraph 默认的 25 步）。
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
    import json

    async for line in response.aiter_lines():
        if line.startswith("event: "):
            name = line.removeprefix("event: ")
        elif line.startswith("data: ") and name:
            events.append((name, json.loads(line.removeprefix("data: "))))
            name = None
    return events


#: 不参与「聊天区主干顺序」断言的事件：它们是镜像流，各自有专门的用例。
_SIDE_CHANNELS = frozenset({"phase", "thinking", "tool_args", "tool_result"})


def names(events: list[tuple[str, dict[str, Any]]]) -> list[str]:
    """聊天区主干事件名（不含 phase / thinking / tool_args / tool_result）。"""
    return [name for name, _ in events if name not in _SIDE_CHANNELS]


def phases(events: list[tuple[str, dict[str, Any]]]) -> list[str]:
    return [data["phase"] for name, data in events if name == "phase"]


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


async def test_stream_order_covers_the_whole_turn(mcp_server: FastMCP) -> None:
    async with chat_client(mcp_server, talking_model()) as client:
        async with client.stream("POST", "/api/chat", json={"message": "查低库存"}) as response:
            assert response.status_code == 200
            assert response.headers["content-type"].startswith("text/event-stream")
            events = await read_events(response)

    # 库存类提问命中任务类型关键词 → 会走一次评审，所以主干里多一帧 review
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
    # id 必须带：同名工具一轮里会被调多次，只靠 name 配对会让卡片互相覆盖
    assert tool_start["id"]
    assert tool_start["name"] == "inventory_warning"
    assert tool_start["arguments"] == {}


async def test_thinking_wraps_the_first_real_frame(mcp_server: FastMCP) -> None:
    """thinking start/end 必须成对，而且 end 在第一个实质帧之前。"""
    async with chat_client(mcp_server, talking_model()) as client:
        async with client.stream("POST", "/api/chat", json={"message": "查低库存"}) as response:
            events = await read_events(response)

    states = [data["state"] for name, data in events if name == "thinking"]
    assert states == ["start", "end"]
    started = next(i for i, (name, _) in enumerate(events) if name == "thinking")
    ended = [
        index
        for index, (name, data) in enumerate(events)
        if name == "thinking" and data["state"] == "end"
    ]
    assert started < ended[0]


async def test_tool_events_carry_preview_and_args(mcp_server: FastMCP) -> None:
    """tool_args 在 tool_start 之前，tool_result 在 tool_end 之前，三者的 id 一致。"""
    async with chat_client(mcp_server, talking_model()) as client:
        async with client.stream("POST", "/api/chat", json={"message": "查低库存"}) as response:
            events = await read_events(response)

    order = [name for name, _ in events if name.startswith("tool_")]
    assert order == ["tool_args", "tool_start", "tool_result", "tool_end"]
    by_name = {name: data for name, data in events if name.startswith("tool_")}
    ids = {data["id"] for data in by_name.values()}
    assert len(ids) == 1 and next(iter(ids))  # 同一次调用只有一个 id
    assert '"total":3' in str(by_name["tool_result"]["content"])


async def test_phases_follow_the_four_stage_order(mcp_server: FastMCP) -> None:
    """库存类提问命中任务类型关键词 → 要评审：planning → executing → reviewing → result。"""
    async with chat_client(mcp_server, talking_model()) as client:
        async with client.stream("POST", "/api/chat", json={"message": "查低库存"}) as response:
            events = await read_events(response)

    assert phases(events) == ["planning", "executing", "reviewing", "result"]
    assert all(data["label"] for name, data in events if name == "phase")


async def test_greeting_skips_the_review_stage(mcp_server: FastMCP) -> None:
    """寒暄没有可验收的事实：不评审，也不走 reviewing。"""
    model = ScriptedChatModel(responses=[AIMessage(content="你好，需要查什么？")])
    async with chat_client(mcp_server, model) as client:
        async with client.stream("POST", "/api/chat", json={"message": "你好"}) as response:
            events = await read_events(response)

    assert phases(events) == ["planning", "executing", "result"]


async def test_tokens_add_up_to_the_answer(mcp_server: FastMCP) -> None:
    async with chat_client(mcp_server, talking_model()) as client:
        async with client.stream("POST", "/api/chat", json={"message": "查低库存"}) as response:
            events = await read_events(response)

    tokens = "".join(data["text"] for name, data in events if name == "token")
    done = events[-1][1]
    assert tokens == done["answer"]
    assert done["toolCalls"] == 1


async def test_tool_end_carries_the_real_envelope(mcp_server: FastMCP) -> None:
    async with chat_client(mcp_server, talking_model()) as client:
        async with client.stream("POST", "/api/chat", json={"message": "查低库存"}) as response:
            events = await read_events(response)

    tool_end = next(data for name, data in events if name == "tool_end")
    assert tool_end["ok"] is True
    assert '"total":3' in str(tool_end["preview"])


async def test_turn_is_persisted_to_the_session(mcp_server: FastMCP) -> None:
    store = InMemoryConversationStore()
    async with chat_client(mcp_server, talking_model(), store=store) as client:
        async with client.stream("POST", "/api/chat", json={"message": "查低库存"}) as response:
            events = await read_events(response)

    session_id = events[0][1]["sessionId"]
    session = store.get(str(session_id))
    assert session is not None
    assert [message.type for message in session.messages] == ["human", "ai"]
    assert session.title == "查低库存"
    # 中间的工具调用不落库：它会把下一次对话的上下文预算吃光
    assert not any(message.type == "tool" for message in session.messages)


async def test_trace_carries_model_spans_and_first_token(mcp_server: FastMCP) -> None:
    """一轮跑完后，落库的 trace 要能回答「慢在哪」：模型调用次数、首 token、耗时占比。

    少了这一块，时延全记到工具头上，而工具通常是最快的那一段。这里断言的是
    **埋点接进了真实的 astream_events 链路**，不断言具体耗时（那取决于机器）。
    """
    async with chat_client(mcp_server, talking_model()) as client:
        async with client.stream("POST", "/api/chat", json={"message": "查低库存"}) as response:
            await read_events(response)
        records = (await client.get("/api/traces")).json()["records"]

    record = records[0]
    # 两轮模型调用：先决定调工具，再拿结果作答。评审在默认配置里由 grader 走，不算在这里。
    assert record["modelCalls"] >= 2
    assert record["firstTokenMs"] is not None
    assert record["modelTimeRatio"] is not None
    assert len(record["models"]) == record["modelCalls"]
    # 脚本模型不回 usage：记 0，但不能因此少了 models 这一栏
    assert record["inputTokens"] == 0


async def test_second_turn_reuses_history(mcp_server: FastMCP) -> None:
    model = talking_model()
    store = InMemoryConversationStore()
    async with chat_client(mcp_server, model, store=store) as client:
        async with client.stream("POST", "/api/chat", json={"message": "查低库存"}) as first:
            session_id = (await read_events(first))[0][1]["sessionId"]
        async with client.stream(
            "POST", "/api/chat", json={"message": "那价格呢", "session_id": session_id}
        ) as second:
            assert second.status_code == 200

    # 第二次请求时，模型看到的历史里应该有第一轮的问答
    later = model.calls[-1]
    assert any(_text(message) == "查低库存" for message in later[:-1])


async def test_unknown_session_is_rejected_before_streaming(mcp_server: FastMCP) -> None:
    """会话不存在时还没开始流，所以可以老老实实回 409/400，而不是发一帧 error。"""
    async with chat_client(mcp_server, talking_model()) as client:
        response = await client.post(
            "/api/chat", json={"message": "查低库存", "session_id": "nope"}
        )

    assert response.status_code == 409  # business → 409（状态冲突），不是参数错
    assert response.json()["error"]["error_type"] == "business"


async def test_other_users_session_is_forbidden(mcp_server: FastMCP) -> None:
    """知道 sessionId 不等于有权限：别人的会话要 403，不是 409（重试也无效）。"""
    store = InMemoryConversationStore()
    async with chat_client(mcp_server, talking_model(), store=store) as client:
        async with client.stream(
            "POST", "/api/chat", json={"message": "查低库存", "user_id": "u1"}
        ) as first:
            session_id = (await read_events(first))[0][1]["sessionId"]
        response = await client.post(
            "/api/chat",
            json={"message": "继续", "session_id": session_id, "user_id": "u2"},
        )

    assert response.status_code == 403
    assert response.json()["error"]["error_type"] == "business"


async def test_empty_message_is_rejected_by_schema(mcp_server: FastMCP) -> None:
    async with chat_client(mcp_server, talking_model()) as client:
        response = await client.post("/api/chat", json={"message": ""})

    assert response.status_code == 422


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
    """抛我们自己的异常：流里应该原样带上 error_type 与 hint，而不是变成「未知错误」。"""

    def _generate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: Any = None,
        **kwargs: Any,
    ) -> ChatResult:
        raise BusinessError("调模型次数超限", hint="稍后再试或换一个会话")


async def test_model_crash_becomes_an_error_event(mcp_server: FastMCP) -> None:
    """流已经开始了：只能发一帧 error，不能改状态码。"""
    async with chat_client(mcp_server, BrokenModel(responses=[AIMessage(content="x")])) as client:
        async with client.stream("POST", "/api/chat", json={"message": "在吗"}) as response:
            assert response.status_code == 200
            events = await read_events(response)

    assert names(events) == ["start", "error"]
    assert events[-1][1]["errorType"] == "system"
    assert events[-1][1]["hint"]


async def test_app_error_keeps_its_type_in_the_stream(mcp_server: FastMCP) -> None:
    async with chat_client(mcp_server, AppErrorModel(responses=[AIMessage(content="x")])) as client:
        async with client.stream("POST", "/api/chat", json={"message": "在吗"}) as response:
            events = await read_events(response)

    assert events[-1][0] == "error"
    assert events[-1][1]["errorType"] == "business"
    assert events[-1][1]["hint"] == "稍后再试或换一个会话"


async def test_empty_answer_is_reported_instead_of_persisted(mcp_server: FastMCP) -> None:
    """模型一个字都没吐：不要存一条空回答，那会让历史里出现空白气泡。"""
    store = InMemoryConversationStore()
    model = ScriptedChatModel(responses=[AIMessage(content="")])
    async with chat_client(mcp_server, model, store=store) as client:
        async with client.stream("POST", "/api/chat", json={"message": "在吗"}) as response:
            events = await read_events(response)

    assert names(events) == ["start", "error"]
    assert "没有给出回答" in str(events[-1][1]["message"])
    assert all(summary.turn_count == 0 for summary in store.list())


async def test_phase_events_come_before_the_done_event(mcp_server: FastMCP) -> None:
    """阶段必须在 done 之前全部发完：否则前端进度条会卡在「执行中」。"""
    async with chat_client(mcp_server, talking_model()) as client:
        async with client.stream("POST", "/api/chat", json={"message": "查低库存"}) as response:
            events = await read_events(response)

    last_phase = max(index for index, (name, _) in enumerate(events) if name == "phase")
    assert names(events)[-1] == "done"
    assert events[last_phase][1]["phase"] == "result"
    assert last_phase < len(events) - 1


async def test_degraded_app_still_answers_without_tools(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """MCP 挂了：流照常，只是模型没有工具可用。"""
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
        # 验的是降级，不是落库：不关掉真库的话这条用例就变成了「本机得先起 Mongo」
        settings=get_settings().model_copy(update={"mongo_uri": None}),
    )

    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://api.test") as client:
            async with client.stream("POST", "/api/chat", json={"message": "查低库存"}) as response:
                events = await read_events(response)

    main = names(events)
    assert main[0] == "start"
    assert main[-1] == "done"
    # 没工具时正确行为是「告诉用户查不了」而不是报错；可能被评审打回重写几次，
    # 所以只断言首尾与最终答案，不锁死中间帧数。
    assert not any(name == "error" for name in main)
    done = events[-1][1]
    assert "查不了库存" in done["answer"]


def _text(message: BaseMessage) -> str:
    return message.content if isinstance(message.content, str) else str(message.content)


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
    """每轮都把整份历史当新消息喂给图，会让 state 按轮数平方增长（第 N 轮约 N² 条）。"""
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


class RecordingGrader:
    """只回一句话的假 grader，记录收到的提示词。"""

    def __init__(self, content: str = '{"verdict": "satisfied", "reason": "符合标准"}') -> None:
        self.content = content
        self.prompts: list[str] = []

    async def ainvoke(self, input: Any, **kwargs: Any) -> Any:
        self.prompts.append(str(input[-1].content))
        return type("R", (), {"content": self.content})()


async def test_caller_rubric_forces_a_review_even_for_a_greeting(
    mcp_server: FastMCP,
) -> None:
    """请求里带了验收标准就是「要一个判定」：路由说不用审也不能跳过。"""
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


class SlowModel(ScriptedChatModel):
    """每轮慢一点，好让「并发两轮」真的重叠起来。"""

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
    """第一次调用就炸，之后正常：用来验「崩掉的回合也把回合锁放掉」。"""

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
    """发一句、读完整个流，返回 (事件, sessionId)。"""
    payload: dict[str, Any] = {"message": message, "user_id": "u1"}
    if session_id is not None:
        payload["session_id"] = session_id
    async with client.stream("POST", "/api/chat", json=payload) as response:
        events = await read_events(response)
    return events, events[0][1]["sessionId"]


async def test_concurrent_turns_of_one_user_see_the_previous_answer(
    mcp_server: FastMCP,
) -> None:
    """同一用户并发两轮：后一轮的上下文里必须有前一轮刚写回去的答案。

    没有回合锁时，两轮都在「上一轮写回历史之前」读到同一份快照，
    于是第三问的输入里看不见第二答——用户看到的是「它忘了我刚说过什么」。
    """
    model = SlowModel(
        responses=[
            AIMessage(content="第一次的答案"),
            AIMessage(content="第二次的答案"),
        ]
    )
    async with chat_client(mcp_server, model) as client:
        _, session_id = await post_turn(client, "第一个问题")
        # 先起第二轮，等它进到持锁状态再起第三轮：两个请求真的重叠
        second = asyncio.create_task(post_turn(client, "第二个问题", session_id=session_id))
        await asyncio.sleep(0.01)
        third = asyncio.create_task(post_turn(client, "第三个问题", session_id=session_id))
        (second_events, _), (third_events, _) = await asyncio.gather(second, third)

    assert names(second_events)[-1] == "done"
    assert names(third_events)[-1] == "done"
    # 第三轮是最后执行的那一轮，它的输入里必须同时有第一答和第二答
    third_input = "".join(str(getattr(message, "content", "")) for message in model.calls[-1])
    assert "第一次的答案" in third_input
    assert "第二次的答案" in third_input


async def test_a_crashed_turn_releases_the_turn_lock(mcp_server: FastMCP) -> None:
    """崩掉的回合不释放锁，这个用户后面的提问就会一直排队。"""
    model = FlakyModel(responses=[AIMessage(content="好了")])
    async with chat_client(mcp_server, model) as client:
        first, session_id = await post_turn(client, "第一个问题")
        # 5 秒还没动静就是锁泄漏了——宁可让测试红，也不要静默挂住
        second, _ = await asyncio.wait_for(
            post_turn(client, "第二个问题", session_id=session_id), timeout=5
        )

    assert names(first) == ["start", "error"]
    assert names(second)[-1] == "done"


async def test_review_result_is_persisted_for_the_session_state(
    mcp_server: FastMCP,
) -> None:
    """评审在图外跑，结论要补写回状态：刷新页面后 /state 还能读到同一份结论。"""
    reviewer = ReviewGate(DEFAULT_CONFIG, grader=RecordingGrader())
    model = ScriptedChatModel(responses=[AIMessage(content="当前 3 条库存")])

    async with chat_client(mcp_server, model, reviewer=reviewer) as client:
        async with client.stream("POST", "/api/chat", json={"message": "库存还有多少"}) as response:
            events = await read_events(response)
        session_id = events[0][1]["sessionId"]
        state = (await client.get(f"/api/chat/{session_id}/state")).json()

    assert state["interrupted"] is False  # 事后写状态不能凭空弄出一个中断
    assert state["review"]["verdict"] == "satisfied"
    assert state["review"]["attempt"] == 1


class BrokenStore(InMemoryConversationStore):
    """落库必炸：模拟 Mongo 抖动或会话被 LRU 淘汰。"""

    async def aappend(self, *args: Any, **kwargs: Any) -> Session:
        raise RuntimeError("mongo 抖了一下")


async def test_persist_failure_still_emits_done(mcp_server: FastMCP) -> None:
    """答案已经发完了，落库失败不能把 done 帧吞掉——前端会按契约一直转圈。"""
    model = ScriptedChatModel(responses=[AIMessage(content="在的")])
    async with chat_client(mcp_server, model, store=BrokenStore()) as client:
        async with client.stream("POST", "/api/chat", json={"message": "在吗"}) as response:
            events = await read_events(response)

    assert "error" not in names(events)
    assert events[-1][0] == "done"
    assert events[-1][1]["answer"] == "在的"
