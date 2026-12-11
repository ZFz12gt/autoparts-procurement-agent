"""流式对话路由：``POST /api/chat`` 与审批恢复 ``POST /api/chat/approval``，都是 SSE。

一个回合里发生的事：
1. 取会话（没给 sessionId 就新建）；
2. 把历史消息 + 这次提问交给 Agent，边跑边把 token / 工具调用 / 阶段推给前端；
3. 需要评审时判一次，打回就带着评审意见再跑一遍（最多 max_iterations 次）；
4. 写工具要审批：流停在 ``approval`` 事件上等人点，点完用 approval 接口继续同一回合；
5. 结束后把「用户提问 + 最终回答」写回会话。

第 5 步只存这两条：中间的 AIMessage(tool_calls)、ToolMessage、评审意见都是实现细节，
存下来会让历史越来越长、把上下文预算吃光，而且下一次对话模型并不需要重看这些。

打回重跑是**整轮重来**，不是「只重写最后一段」：重跑时模型能看到前一次的回答和评审
意见，但工具会被再调一遍。之所以接受这个代价，是因为省事的做法（把草稿塞回同一个图）
会让图和对话历史的对应关系变得模糊，出问题时很难解释「这个答案是哪一轮的产物」。

审批走中断（interrupt）而不是「先执行再撤销」：写操作没有撤销语义，只能先停下来问。
代价是这个回合必须存在 checkpointer 里（thread_id = sessionId），恢复时从断点继续。
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Mapping
from typing import Any, Literal

from fastapi import APIRouter
from fastapi.responses import StreamingResponse
from langchain_core.messages import AIMessage, HumanMessage
from langchain_core.runnables import RunnableConfig
from langgraph.types import Command
from pydantic import BaseModel, Field

from ...agent.harness.limits import escalate
from ...agent.harness.router import route_async
from ...agent.harness.tool_errors import track_failures
from ...agent.request_scope import use_user
from ...agent.tracing import TraceRecorder
from ...shared.errors import AppError, BusinessError, InfrastructureError
from ...shared.log import get_logger
from ..context import AppContext, AppContextDep
from ..sse import (
    _read_status,
    approval_event,
    done_event,
    error_event,
    phase_event,
    review_event,
    start_event,
    todo_event,
    token_event,
    tool_end_event,
    tool_start_event,
)

__all__ = ["router"]

logger = get_logger(__name__)

router = APIRouter(prefix="/api", tags=["chat"])

#: SSE 必须禁掉的中间层行为：nginx 默认缓冲会让「流式」变成「一次性返回」。
STREAM_HEADERS = {
    "Cache-Control": "no-cache",
    "Connection": "keep-alive",
    "X-Accel-Buffering": "no",
}


class ChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=4000, description="用户这次说的话")
    session_id: str | None = Field(default=None, description="续聊时带上；新会话留空")
    user_id: str = Field(default="", max_length=64, description="会话归属；留空表示不区分用户")
    username: str = Field(default="", max_length=64, description="展示用的用户名")


class ApprovalVote(BaseModel):
    session_id: str = Field(description="等待审批的会话")
    approval_id: str = Field(description="approval 事件里给的 approvalId")
    decision: Literal["approve", "reject"] = Field(description="批准或拒绝")


@router.post("/chat")
async def chat(payload: ChatRequest, context: AppContextDep) -> StreamingResponse:
    """跑一个回合，以 SSE 返回。错误也在流里（流开始后改不了状态码）。"""
    session = await context.store.aget(payload.session_id) if payload.session_id else None
    if payload.session_id and session is None:
        raise BusinessError(
            f"会话 {payload.session_id} 不存在",
            hint="会话可能已过期；不带 sessionId 重新开一个",
        )
    current = session or await context.store.acreate(
        user_id=payload.user_id, username=payload.username
    )
    if await _pending_of(context, current.id) is not None:
        raise BusinessError(
            "上一轮操作还在等待审批",
            hint="先调用 POST /api/chat/approval 批准或拒绝，再继续对话",
        )
    history = list(current.messages)
    return StreamingResponse(
        _turn(context, current.id, payload.message.strip(), history, user_id=current.user_id),
        media_type="text/event-stream",
        headers=STREAM_HEADERS,
    )


@router.get("/chat/{session_id}/state")
async def turn_state(session_id: str, context: AppContextDep) -> dict[str, Any]:
    """这一轮是不是停在等审批。

    前端刷新页面后要能恢复「有一张审批卡在等我」的状态：只靠内存里的 SSE 流做不到，
    流已经断了。所以给一个显式的查询口，返回中断详情（没有就 null）。
    """
    if await context.store.aget(session_id) is None:
        raise BusinessError(
            f"会话 {session_id} 不存在", hint="会话可能已过期；从历史列表重新打开"
        )
    pending = await _pending_of(context, session_id)
    return {"sessionId": session_id, "interrupted": pending is not None, "pending": pending}


@router.post("/chat/approval")
async def approval(payload: ApprovalVote, context: AppContextDep) -> StreamingResponse:
    """批准/拒绝后继续同一回合。校验 approvalId，防止重复提交或旧页面误批。"""
    if await context.store.aget(payload.session_id) is None:
        raise BusinessError(
            f"会话 {payload.session_id} 不存在", hint="重新发起一次对话；审批状态不会跨会话保留"
        )
    pending = await _pending_of(context, payload.session_id)
    if pending is None:
        raise BusinessError(
            "当前没有等待审批的操作",
            hint="可能已经处理过，或会话已重开；发新消息即可继续",
        )
    if pending["approvalId"] != payload.approval_id:
        raise BusinessError(
            "审批编号不匹配",
            hint="页面上可能是过期的审批卡；用最新的一帧 approval 事件里的 approvalId",
        )
    return StreamingResponse(
        _resume(context, payload.session_id, payload.decision),
        media_type="text/event-stream",
        headers=STREAM_HEADERS,
    )


class TurnState:
    """一次流式执行的产出。用可变对象收集，免得生成器返回值到处传。"""

    __slots__ = ("answer", "pending", "tool_calls")

    def __init__(self) -> None:
        self.answer = ""
        self.tool_calls = 0
        self.pending: dict[str, Any] | None = None


async def _turn(
    context: AppContext,
    session_id: str,
    message: str,
    history: list[Any],
    *,
    user_id: str | None = None,
) -> AsyncIterator[str]:
    # 沙箱按用户分桶，工具只读 ContextVar——模型改不了自己的身份
    with use_user(user_id):
        async for frame in _turn_locked(context, session_id, message, history):
            yield frame


async def _turn_locked(
    context: AppContext,
    session_id: str,
    message: str,
    history: list[Any],
) -> AsyncIterator[str]:
    yield start_event(session_id)
    decision = await route_async(message, context.harness, context.classifier)
    messages: list[Any] = [*history, HumanMessage(message)]
    turn = TurnState()
    trace = TraceRecorder(session_id=session_id, question=message)
    trace.routed(
        source=decision.source,
        task_type=decision.task_type.value,
        review=decision.should_review,
    )
    attempt = 0

    try:
        while True:
            attempt += 1
            initial: dict[str, Any] = {"messages": messages}
            if attempt > 1:
                # 打回重跑是**新的一次图执行**，状态从零开始。显式把阶段起点置为
                # 「规划中」，否则前两个阶段事件会重新发一遍，进度条看起来像倒退。
                initial["phase"] = "planning"
            async for frame in _stream(context, session_id, initial, turn, trace):
                yield frame

            if turn.pending is not None:
                # 审批前先把提问落库：答案要等用户点完才有，但问题已经发生了
                await context.store.aappend(session_id, [HumanMessage(message)])
                await _save_trace(context, trace, status="approval")
                yield approval_event(turn.pending)
                return
            if not turn.answer:
                await _save_trace(context, trace, status="no_answer")
                yield _no_answer()
                return
            reviewer = context.reviewer
            # 路由只在开场判一次；执行过程中可能出现它看不见的风险（写操作、工具失败、
            # 跨数据源、委派）。所以执行结束再按工具记录升级一次。
            escalation = escalate(
                [span.name for span in trace.tools],
                errors=sum(1 for span in trace.tools if not span.ok),
            )
            if reviewer is None or attempt > context.harness.review.max_iterations:
                break
            if not decision.should_review and not escalation.needed:
                break
            if not decision.should_review:
                trace.phase("reviewing")

            outcome = await reviewer.evaluate(
                question=message,
                answer=turn.answer,
                task_type=decision.task_type,
                tool_names=[span.name for span in trace.tools],
            )
            trace.reviewed(outcome.verdict.value, attempt, outcome.reason)
            yield review_event(outcome.verdict.value, outcome.reason, attempt)
            if outcome.passed:
                break
            # 带着评审意见重跑：把上一轮的回答留在历史里，模型才知道要改什么
            messages = [
                *messages,
                AIMessage(content=turn.answer),
                HumanMessage(content=f"评审意见：{outcome.reason}\n请据此修正后重新作答。"),
            ]
    except AppError as exc:
        logger.warning("chat failed: %s", exc)
        await _save_trace(context, trace, status="error", error=exc.message)
        yield error_event(exc)
        return
    except Exception as exc:  # 边界：流里的异常只能变成一帧，不能变成 500
        logger.exception("chat crashed: %s", exc)
        await _save_trace(context, trace, status="error", error=str(exc))
        yield _crashed()
        return

    await context.store.aappend(session_id, [HumanMessage(message), AIMessage(turn.answer)])
    await _save_trace(context, trace, status="done")
    yield done_event(session_id, turn.answer, turn.tool_calls)


async def _resume(
    context: AppContext, session_id: str, decision: str, *, user_id: str | None = None
) -> AsyncIterator[str]:
    """从断点继续。恢复后**不再评审**：这一轮的主体已经在审批前跑完了，
    再打回会变成「批了又重做」，与用户的确认动作冲突。"""
    with use_user(user_id):
        async for frame in _resume_locked(context, session_id, decision):
            yield frame


async def _resume_locked(
    context: AppContext, session_id: str, decision: str
) -> AsyncIterator[str]:
    yield start_event(session_id)
    turn = TurnState()
    trace = TraceRecorder(session_id=session_id, question=f"[审批恢复：{decision}]")
    # 恢复轮不走路由：是人在点按钮，不是模型判任务类型。但 trace 里必须留一笔，
    # 否则「这条回合为什么没走过路由」在汇总里看起来像丢数据。
    trace.routed(source="explicit", task_type="approval", review=False)
    try:
        async for frame in _stream(
            context, session_id, Command(resume=decision), turn, trace
        ):
            yield frame
        if turn.pending is not None:  # 一回合里有第二个写工具
            await _save_trace(context, trace, status="approval")
            yield approval_event(turn.pending)
            return
        if not turn.answer:
            await _save_trace(context, trace, status="no_answer")
            yield _no_answer()
            return
    except AppError as exc:
        logger.warning("approval resume failed: %s", exc)
        await _save_trace(context, trace, status="error", error=exc.message)
        yield error_event(exc)
        return
    except Exception as exc:  # 边界：同上
        logger.exception("approval resume crashed: %s", exc)
        await _save_trace(context, trace, status="error", error=str(exc))
        yield _crashed()
        return

    await context.store.aappend(session_id, [AIMessage(turn.answer)])
    await _save_trace(context, trace, status="done")
    yield done_event(session_id, turn.answer, turn.tool_calls)


async def _stream(
    context: AppContext,
    session_id: str,
    payload: Any,
    turn: TurnState,
    trace: TraceRecorder,
) -> AsyncIterator[str]:
    """把图的执行翻译成 SSE 帧，并把结果收进 ``turn``。"""
    buffer: list[str] = []
    tool_calls = 0
    config: RunnableConfig = {"configurable": {"thread_id": session_id}}
    with track_failures() as failures:
        async for event in context.agent.graph.astream_events(
            payload, config=config, version="v2"
        ):
            _record(trace, event)
            frame = _frame(event)
            if frame is None:
                continue
            if isinstance(frame, tuple):  # 工具计数，不是要发出去的帧
                tool_calls += 1
                yield frame[0]
            elif frame == "reset":
                buffer.clear()
            elif frame.startswith("token:"):
                text = frame[len("token:") :]
                if text:  # 空 token 不发：前端会多出一堆无意义的帧
                    buffer.append(text)
                    yield token_event(text)
            elif frame.startswith("phase:"):
                phase, _, label = frame[len("phase:") :].partition("|")
                trace.phase(phase)
                yield phase_event(phase, label or phase)
            elif frame.startswith("todos:"):
                yield todo_event(json.loads(frame[len("todos:") :]))
            else:
                yield frame
    # 被异常兜底接住的工具没有走正常执行路径，on_tool_end 不会触发：这里补上结束帧，
    # 否则前端会留一张永远转圈的工具卡片。
    for name, preview in failures:
        trace.record_failure(name, _error_type_of(preview))
        yield tool_end_event(name, preview)  # preview 是失败信封，ok/errorType 从里面读

    turn.answer = "".join(buffer).strip()
    turn.tool_calls = tool_calls
    turn.pending = await _pending_of(context, session_id)


async def _pending_of(context: AppContext, session_id: str) -> dict[str, Any] | None:
    """从图状态里读「有没有中断在等审批」。没有 checkpointer 时永远返回 None。"""
    state = await context.agent.graph.aget_state({"configurable": {"thread_id": session_id}})
    for task in getattr(state, "tasks", ()):
        for item in getattr(task, "interrupts", ()):
            value = item.value
            if not isinstance(value, Mapping) or value.get("kind") != "approval":
                continue
            return {**value, "approvalId": str(getattr(item, "id", ""))}
    return None


def _no_answer() -> str:
    # 模型没吐字（例如只回了一条带 tool_calls 的空消息）：与其给空答案，
    # 不如明确告诉前端这一轮没有产出。
    return error_event(BusinessError("模型没有给出回答", hint="换个说法再问一次"))


def _crashed() -> str:
    return error_event(
        InfrastructureError("对话中断", hint="可重试一次；仍失败请附上 request_id 反馈")
    )


def _frame(event: Mapping[str, Any]) -> str | tuple[str] | None:
    """把 langgraph 事件翻译成一帧 SSE（或一个 tool 计数标记）。"""
    kind = event["event"]
    if kind == "on_chat_model_start":
        # 一轮里模型会被调用多次（工具前后各一次）：调用方据此清空 buffer，
        # 否则把「我准备调工具」的碎话也拼进最终答案里。
        return "reset"
    if kind == "on_chat_model_stream":
        return f"token:{_chunk_text(event)}"
    if kind == "on_tool_start":
        return (tool_start_event(event.get("name", ""), event["data"].get("input")),)
    if kind == "on_tool_end":
        return tool_end_event(event.get("name", ""), _text_of(event["data"].get("output")))
    if kind == "on_chain_stream":
        return _phase_frame(event)
    return None


def _error_type_of(preview: str) -> str | None:
    try:
        payload = json.loads(preview)
    except ValueError:
        return None
    value = payload.get("error_type") if isinstance(payload, dict) else None
    return value if isinstance(value, str) else None


def _record(trace: TraceRecorder, event: Mapping[str, Any]) -> None:
    """把工具事件记进 trace。用 run_id 而不是名字配对：同一轮里同名工具会被调多次。"""
    kind = event.get("event")
    run_id = str(event.get("run_id", ""))
    if kind == "on_tool_start":
        trace.tool_started(run_id, str(event.get("name", "")))
    elif kind == "on_tool_end":
        output = event["data"].get("output")
        ok, error_type = _read_status(_text_of(output))
        trace.tool_finished(
            run_id, str(event.get("name", "")), ok=ok, error_type=error_type
        )


async def _save_trace(
    context: AppContext, trace: TraceRecorder, *, status: str, error: str | None = None
) -> None:
    await context.traces.asave(trace.finish(status=status, error=error))


def _phase_frame(event: Mapping[str, Any]) -> str | None:
    """把 state 更新翻译成 phase / todos 帧。

    langgraph 的 chunk 有两种形状：中间件写入是**平铺**的（``{"phase": ...}``），
    节点写入嵌在节点名下面（``{"tools": {"todos": [...]}}``）。只认平铺形状会漏掉
    工具写的字段——待办就完全到不了前端，而且没有任何报错。所以两层都看。
    """
    chunk = event["data"].get("chunk")
    if not isinstance(chunk, Mapping):
        return None

    todos = _dig(chunk, "todos")
    if isinstance(todos, list):
        return f"todos:{json.dumps(todos, ensure_ascii=False)}"
    # 阶段只认平铺的 chunk：中间件的写入会同时以「平铺」和「中间件名下」两种形状出现，
    # 两层都收会让每个阶段发两遍，前端进度条看起来像在原地跳。
    phase = chunk.get("phase")
    if not isinstance(phase, str):
        return None
    label = chunk.get("phase_label")
    return f"phase:{phase}|{label if isinstance(label, str) and label else phase}"


def _dig(chunk: Mapping[str, Any], key: str) -> Any:
    """先看平铺，再看一层嵌套（节点名 → 状态增量）。

    工具写 state 是用 ``Command``：它的更新嵌在节点名下（``{"tools": {"todos": ...}}``），
    只认平铺形状就会漏掉工具写的字段——待办到不了前端，而且没有任何报错。
    """
    if key in chunk:
        return chunk[key]
    for value in chunk.values():
        if isinstance(value, Mapping) and key in value:
            return value[key]
    return None


def _text_of(output: Any) -> str:
    """工具输出是 ToolMessage，不是字符串：直接 str() 会把整个对象 repr 发给前端。"""
    content = getattr(output, "content", output)
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(
            str(block.get("text", "")) if isinstance(block, dict) else str(block)
            for block in content
        )
    return str(content)


def _chunk_text(event: Mapping[str, Any]) -> str:
    """从 on_chat_model_stream 事件里抠出文本。内容块的形态由模型厂商决定。"""
    chunk = event["data"].get("chunk")
    content = getattr(chunk, "content", "")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for block in content:
            if isinstance(block, dict) and block.get("type") == "text":
                parts.append(str(block.get("text", "")))
            elif isinstance(block, str):
                parts.append(block)
        return "".join(parts)
    return ""
