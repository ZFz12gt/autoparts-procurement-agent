"""流式对话路由：``POST /api/chat`` → SSE。

一个回合里发生的事：
1. 取会话（没给 sessionId 就新建）；
2. 把历史消息 + 这次提问交给 Agent，边跑边把 token / 工具调用 / 阶段推给前端；
3. 需要评审时判一次，打回就带着评审意见再跑一遍（最多 max_iterations 次）；
4. 结束后把「用户提问 + 最终回答」写回会话。

第 4 步只存这两条：中间的 AIMessage(tool_calls)、ToolMessage、评审意见都是实现细节，
存下来会让历史越来越长、把上下文预算吃光，而且下一次对话模型并不需要重看这些。

打回重跑是**整轮重来**，不是「只重写最后一段」：重跑时模型能看到前一次的回答和评审
意见，但工具会被再调一遍。之所以接受这个代价，是因为省事的做法（把草稿塞回同一个图）
会让图和对话历史的对应关系变得模糊，出问题时很难解释「这个答案是哪一轮的产物」。
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Mapping
from typing import Any

from fastapi import APIRouter
from fastapi.responses import StreamingResponse
from langchain_core.messages import AIMessage, HumanMessage
from pydantic import BaseModel, Field

from ...agent.harness.router import route
from ...shared.errors import AppError, BusinessError, InfrastructureError
from ...shared.log import get_logger
from ..context import AppContext, AppContextDep
from ..sse import (
    done_event,
    error_event,
    phase_event,
    review_event,
    start_event,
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


@router.post("/chat")
async def chat(payload: ChatRequest, context: AppContextDep) -> StreamingResponse:
    """跑一个回合，以 SSE 返回。错误也在流里（流开始后改不了状态码）。"""
    session = context.store.get(payload.session_id) if payload.session_id else None
    if payload.session_id and session is None:
        raise BusinessError(
            f"会话 {payload.session_id} 不存在",
            hint="会话可能已过期；不带 sessionId 重新开一个",
        )
    current = session or context.store.create()
    history = list(current.messages)
    return StreamingResponse(
        _turn(context, current.id, payload.message.strip(), history),
        media_type="text/event-stream",
        headers=STREAM_HEADERS,
    )


async def _turn(
    context: AppContext,
    session_id: str,
    message: str,
    history: list[Any],
) -> AsyncIterator[str]:
    yield start_event(session_id)
    decision = route(message, context.harness)
    messages: list[Any] = [*history, HumanMessage(message)]
    tool_calls = 0
    answer = ""
    attempt = 0

    try:
        while True:
            attempt += 1
            buffer: list[str] = []
            # 打回重跑是**新的一次图执行**，状态从零开始。显式把阶段起点置为「规划中」，
            # 否则重跑的前两个阶段事件会被当成「未开始 → 规划中」重新发一遍，
            # 前端的进度条看起来像倒退。
            initial: dict[str, Any] = {"messages": messages}
            if attempt > 1:
                initial["phase"] = "planning"
            async for event in context.agent.graph.astream_events(initial, version="v2"):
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
                    yield phase_event(phase, label or phase)
                else:
                    yield frame

            answer = "".join(buffer).strip()
            if not answer:
                # 模型没吐字（例如只回了一条带 tool_calls 的空消息）：与其给空答案，
                # 不如明确告诉前端这一轮没有产出。
                yield error_event(BusinessError("模型没有给出回答", hint="换个说法再问一次"))
                return
            reviewer = context.reviewer
            # 评审开关 + 次数上限：上限到了就带着当前答案收工，不让用户无限等
            if (
                reviewer is None
                or not decision.should_review
                or attempt > context.harness.review.max_iterations
            ):
                break

            outcome = await reviewer.evaluate(
                question=message, answer=answer, task_type=decision.task_type
            )
            yield review_event(outcome.verdict.value, outcome.reason, attempt)
            if outcome.passed:
                break
            # 带着评审意见重跑：把上一轮的回答留在历史里，模型才知道要改什么
            messages = [
                *messages,
                AIMessage(content=answer),
                HumanMessage(content=f"评审意见：{outcome.reason}\n请据此修正后重新作答。"),
            ]
    except AppError as exc:
        logger.warning("chat failed: %s", exc)
        yield error_event(exc)
        return
    except Exception as exc:  # 边界：流里的异常只能变成一帧，不能变成 500
        logger.exception("chat crashed: %s", exc)
        yield error_event(
            InfrastructureError("对话中断", hint="可重试一次；仍失败请附上 request_id 反馈")
        )
        return

    context.store.append(session_id, [HumanMessage(message), AIMessage(answer)])
    yield done_event(session_id, answer, tool_calls)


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


def _phase_frame(event: Mapping[str, Any]) -> str | None:
    """中间件把阶段写进 state，这里从流里读出来。

    依赖 langgraph 的 ``on_chain_stream`` 形状：state 更新会以 chunk 的形式出现。
    只认带 ``phase`` 的 chunk，其余一律丢弃——所以框架换了别的 chunk 也不会误报。
    """
    chunk = event["data"].get("chunk")
    if not isinstance(chunk, Mapping):
        return None
    phase = chunk.get("phase")
    if not isinstance(phase, str):
        return None
    return f"phase:{phase}|{chunk.get('phase_label') or phase}"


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
