"""流式对话路由：``POST /api/chat`` → SSE。

一个回合里发生的事：
1. 取会话（没给 sessionId 就新建）；
2. 把历史消息 + 这次提问交给 Agent，边跑边把 token / 工具调用推给前端；
3. 结束后把「用户提问 + 最终回答」写回会话。

第 3 步只存这两条：中间的 AIMessage(tool_calls) 与 ToolMessage 是实现细节，存下来会让
历史越来越长、把上下文预算吃光，而且下一次对话模型并不需要重看这些。
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Mapping
from typing import Any

from fastapi import APIRouter
from fastapi.responses import StreamingResponse
from langchain_core.messages import AIMessage, HumanMessage
from pydantic import BaseModel, Field

from ...shared.errors import AppError, BusinessError, InfrastructureError
from ...shared.log import get_logger
from ..context import AppContext, AppContextDep
from ..sse import (
    done_event,
    error_event,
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
    buffer: list[str] = []
    tool_calls = 0

    try:
        async for event in context.agent.graph.astream_events(
            {"messages": [*history, HumanMessage(message)]},
            version="v2",
        ):
            kind = event["event"]
            if kind == "on_chat_model_start":
                # 一轮里模型会被调用多次（工具前后各一次）：只保留最后一次的输出，
                # 否则把「我准备调工具」的碎话也拼进最终答案里。
                buffer.clear()
            elif kind == "on_chat_model_stream":
                text = _chunk_text(event)
                if text:
                    buffer.append(text)
                    yield token_event(text)
            elif kind == "on_tool_start":
                tool_calls += 1
                yield tool_start_event(event.get("name", ""), event["data"].get("input"))
            elif kind == "on_tool_end":
                yield tool_end_event(event.get("name", ""), _text_of(event["data"].get("output")))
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

    answer = "".join(buffer).strip()
    if not answer:
        # 模型没吐字（例如只回了一条带 tool_calls 的空消息）：与其给空答案，
        # 不如明确告诉前端这一轮没有产出。
        yield error_event(BusinessError("模型没有给出回答", hint="换个说法再问一次"))
        return

    context.store.append(session_id, [HumanMessage(message), AIMessage(answer)])
    yield done_event(session_id, answer, tool_calls)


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
