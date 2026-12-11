"""工具异常兜底：一次工具失败不该让整个回合死掉。

这是被真实的 bug 逼出来的：模型调 ``generate_document`` 时传了 ``format="pdf"``，
工具抛 ``ParamError``，异常穿出 ToolNode，整条流直接变成一帧 ``error``——
用户看到的是「对话中断」，而模型明明还能改一次参数重来。

框架默认行为是「工具异常 → 抛出」（这一版 ``create_agent`` 没有 ``handle_tool_errors``
开关），所以兜底放在中间件里：``awrap_tool_call`` 捕获异常，换成一条 ``status="error"``
的 ToolMessage，内容是标准失败信封。模型读到 ``hint`` 就知道该怎么改。

为什么 try/except 允许出现在这里：它和 ``shared/envelope.py``、``api/errors.py``
是同一类东西——**系统的边界**。边界之外不许写 try/except，因为那里的异常应该被
设计掉（校验、类型、状态机），而不是被吞掉。这条规则由 ``tasks.py`` 的架构检查盯着。
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any

from langchain.agents.middleware import AgentMiddleware
from langchain_core.messages import ToolMessage
from langgraph.errors import GraphBubbleUp
from langgraph.prebuilt.tool_node import ToolCallRequest

from ...shared.envelope import ToolResult, serialize
from ...shared.errors import AppError
from ...shared.log import get_logger

__all__ = ["ToolErrorMiddleware", "collected_failures", "track_failures"]

logger = get_logger(__name__)

#: 本轮里被兜住的失败（工具名, 信封 JSON）。中间件把 ToolMessage 直接交还给图，绕过了
#: 工具自身的执行，于是 ``on_tool_end`` 不会触发——前端会留一张「一直在跑」的卡片。
#: 所以这里顺手记一份，让路由层在流末尾补上结束帧。用 ContextVar 而不是模块全局：
#: 全局会被并发请求互相污染。
_failures: ContextVar[list[tuple[str, str]] | None] = ContextVar("tool_failures", default=None)


@contextmanager
def track_failures() -> Iterator[list[tuple[str, str]]]:
    """在一段流里收集被兜住的工具失败。退出时恢复上一层，嵌套调用互不干扰。"""
    bucket: list[tuple[str, str]] = []
    token = _failures.set(bucket)
    try:
        yield bucket
    finally:
        _failures.reset(token)


def collected_failures() -> list[tuple[str, str]]:
    return list(_failures.get() or [])


def _record(name: str, content: str) -> None:
    bucket = _failures.get()
    if bucket is not None:
        bucket.append((name, content))


class ToolErrorMiddleware(AgentMiddleware):
    """把工具异常变回「模型能读懂的失败信封」。

    两个不能兜的东西：
    - ``BaseException``（``KeyboardInterrupt`` / ``CancelledError``）：控制流，吞掉会让
      进程停不下来或恢复不了；
    - ``GraphBubbleUp``（``GraphInterrupt`` 的基类）：中断是**控制流不是错误**。
      兜住它就等于把「停下来问用户」变成一个「工具失败了」的信封——人永远等不到
      那张卡，Agent 会以为用户拒绝了。这个 bug 只有在真的跑一次中断时才看得出。
    """

    async def awrap_tool_call(
        self,
        request: ToolCallRequest,
        handler: Callable[[ToolCallRequest], Awaitable[Any]],
    ) -> Any:
        tool_call: Mapping[str, Any] = request.tool_call
        name = str(tool_call.get("name", ""))
        try:
            return await handler(request)
        except GraphBubbleUp:
            raise  # 中断 / 跳转是控制流，必须让它穿到底
        except AppError as exc:
            # 业务代码主动抛的错：原样转成信封，message/hint 都已经是给模型看的
            logger.info("tool %s rejected: %s", name, exc.message)
            return _failed(tool_call, ToolResult.failure(exc))
        except Exception as exc:  # 边界：绝不让 traceback 穿过 ToolNode
            logger.exception("tool %s crashed", name)
            return _failed(tool_call, ToolResult.unexpected(exc))

    def wrap_tool_call(
        self,
        request: ToolCallRequest,
        handler: Callable[[ToolCallRequest], Any],
    ) -> Any:
        """同步路径（``ainvoke`` 之外的调用）同样兜底，语义保持一致。"""
        tool_call: Mapping[str, Any] = request.tool_call
        name = str(tool_call.get("name", ""))
        try:
            return handler(request)
        except GraphBubbleUp:
            raise
        except AppError as exc:
            logger.info("tool %s rejected: %s", name, exc.message)
            return _failed(tool_call, ToolResult.failure(exc))
        except Exception as exc:
            logger.exception("tool %s crashed", name)
            return _failed(tool_call, ToolResult.unexpected(exc))


def _failed(tool_call: Mapping[str, Any], result: ToolResult) -> ToolMessage:
    content = serialize(result)
    _record(str(tool_call.get("name", "")), content)
    return ToolMessage(
        content=content,
        tool_call_id=str(tool_call.get("id", "")),
        status="error",
    )
