"""给悬空的 tool_call 补一条工具结果。

为什么需要它：OpenAI 兼容协议（DeepSeek 也在内）要求**每条 assistant 的 ``tool_calls``
后面都必须有一条对应的 tool 消息**。历史里只要漏一条，下一次请求就会被 400 拒掉，
而且报错信息只说「invalid tool_calls」，看不出是哪一轮漏的。

什么时候会漏：

- 工具执行到一半进程退出 / 请求被取消，checkpoint 里留下「AI 说要调工具」但没有结果；
- 某个在 ``ToolErrorMiddleware`` **外层**的中间件在工具阶段抛错，异常被上层吞掉；
- 以后把完整消息轨迹（含 tool_calls）持久化进会话历史，回放时缺了工具结果。

正常路径上不会：拒绝有 ``_denied()``、超限有 ``_limit_message()``、工具异常有
``ToolErrorMiddleware``，三者都返回 ToolMessage。但「三条路都记得写」是纪律，
不是机制——这个中间件把纪律变成机制：每次模型调用前扫一遍，缺什么补什么。

补出来的结果与「用户拒绝」同形（失败信封 + hint），模型看到的是
「这个操作没执行」，而不是一段空白，于是它能向用户解释而不是重试。
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from langchain.agents.middleware import AgentMiddleware
from langchain_core.messages import AIMessage, BaseMessage, ToolMessage

from ...shared.envelope import ToolResult, serialize
from ...shared.errors import BusinessError
from ...shared.log import get_logger

__all__ = ["PatchToolCallsMiddleware", "patch_dangling_tool_calls"]

logger = get_logger(__name__)


def _synthetic(tool_call_id: str, name: str) -> ToolMessage:
    """补出来的「未执行」结果。与审批拒绝同形，模型能照同一套逻辑处理。"""
    result = ToolResult.failure(
        BusinessError(
            f"工具 {name or '（未知）'} 没有返回结果：这次调用被中断或未执行",
            hint="不要重试同一个调用；告诉用户这一步没完成，并说明可以怎么重新开始。",
        )
    )
    return ToolMessage(
        content=serialize(result),
        tool_call_id=tool_call_id,
        name=name or "unknown",
        status="error",
    )


def patch_dangling_tool_calls(messages: Sequence[BaseMessage]) -> list[BaseMessage] | None:
    """补齐缺失的工具结果；没有缺失就返回 None（调用方据此跳过写状态）。

    判定用「全历史已出现的 ``tool_call_id``」而不是「紧跟其后的连续 tool 消息」：
    一条工具结果可能被别的中间件插进消息导致不再相邻，按相邻判断会把已有的结果
    判成缺失，反而补出重复条目。
    """
    answered = {
        str(message.tool_call_id)
        for message in messages
        if isinstance(message, ToolMessage) and message.tool_call_id
    }

    repaired: list[BaseMessage] | None = None
    missing_total = 0
    for index, message in enumerate(messages):
        if not isinstance(message, AIMessage) or not message.tool_calls:
            continue
        missing = [call for call in message.tool_calls if str(call.get("id") or "") not in answered]
        if not missing:
            continue

        # 插在这条 AI 消息之后、它自己的工具结果之后：补的结果必须紧跟着对应的调用，
        # 否则协议校验依旧不过。
        position = index + 1
        while position < len(messages) and isinstance(messages[position], ToolMessage):
            position += 1

        if repaired is None:
            repaired = list(messages)
        for offset, call in enumerate(missing):
            call_id = str(call.get("id") or "")
            repaired.insert(position + offset, _synthetic(call_id, str(call.get("name") or "")))
            answered.add(call_id)
            missing_total += 1

    if repaired is not None:
        logger.warning("补写 %s 条缺失的工具结果（历史里有悬空的 tool_call）", missing_total)
    return repaired


class PatchToolCallsMiddleware(AgentMiddleware):
    """每次模型调用前，把悬空的 tool_call 补成合法的工具结果。

    只在真有问题时才写状态：正常回合里它一次都不会触发，等于零开销。
    """

    def before_model(self, state: Any, runtime: Any) -> dict[str, Any] | None:
        return self._repair(state)

    async def abefore_model(self, state: Any, runtime: Any) -> dict[str, Any] | None:
        return self._repair(state)

    @staticmethod
    def _repair(state: Any) -> dict[str, Any] | None:
        messages = state.get("messages") if isinstance(state, dict) else None
        if not messages:
            return None
        repaired = patch_dangling_tool_calls(messages)
        if repaired is None:
            return None
        return {"messages": repaired}
