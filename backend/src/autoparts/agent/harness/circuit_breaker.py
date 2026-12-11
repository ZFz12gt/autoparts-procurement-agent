"""沙箱熔断：连续失败就停止尝试，过一段时间再放一个试探。

为什么需要它：容器本身不会「半死」很久，但 docker daemon 会。daemon 卡住时每次调用都会
卡到超时（5 秒），而模型在同一个回合里可能连着调三次——用户等 15 秒，等来的还是一句
「执行失败」。熔断把这段时间变成即时的失败信封。

三个状态用最少的代码实现（没有半开定时器，只有时间戳）：

    CLOSED  正常，失败计数清零
    OPEN    连续 N 次失败，直接拒绝，直到 cooldown 到期
    HALF_OPEN  cooldown 到期后放**一个**请求过去试探；成功回 CLOSED、失败重新 OPEN

状态挂在这个中间件实例上，而实例是跨请求共享的——所以计数与状态必须用锁保护，
且不能用「每回合重置」的假设（那正是并发 bug 的来源）。
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable
from typing import Any

from langchain.agents.middleware import AgentMiddleware
from langchain_core.messages import ToolMessage
from langgraph.prebuilt.tool_node import ToolCallRequest

from ...shared.envelope import ToolResult, serialize
from ...shared.errors import BusinessError
from ...shared.log import get_logger

__all__ = ["CircuitBreakerMiddleware", "CircuitState"]

logger = get_logger(__name__)

#: 受熔断保护的工具：都是「要起容器」的那些。
PROTECTED_TOOLS = frozenset({"run_python", "run_skill"})


class CircuitState(str):
    CLOSED = "closed"
    OPEN = "open"
    HALF_OPEN = "half_open"


class CircuitBreakerMiddleware(AgentMiddleware):
    """按工具名分组的熔断器。默认 3 次失败 → 停 60 秒。"""

    def __init__(
        self,
        *,
        threshold: int = 3,
        cooldown: float = 60.0,
        protected: frozenset[str] = PROTECTED_TOOLS,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        super().__init__()
        self._threshold = max(threshold, 1)
        self._cooldown = cooldown
        self._protected = protected
        self._clock = clock
        self._failures: dict[str, int] = {}
        self._opened_at: dict[str, float] = {}
        self._lock = asyncio.Lock()

    # ------------------------------------------------------------ 观测

    def state_of(self, name: str) -> str:
        opened = self._opened_at.get(name)
        if opened is None:
            return CircuitState.CLOSED
        if self._clock() - opened < self._cooldown:
            return CircuitState.OPEN
        return CircuitState.HALF_OPEN

    # ------------------------------------------------------------ 钩子

    async def awrap_tool_call(
        self,
        request: ToolCallRequest,
        handler: Callable[[ToolCallRequest], Awaitable[Any]],
    ) -> Any:
        name = str(request.tool_call.get("name", ""))
        if name not in self._protected:
            return await handler(request)

        async with self._lock:
            state = self.state_of(name)
            if state == CircuitState.OPEN:
                remaining = int(self._cooldown - (self._clock() - self._opened_at[name]))
                return _reject(request, name, remaining)
            if state == CircuitState.HALF_OPEN:
                # 试探：先关掉熔断器，成功就真的是恢复了，失败会重新打开
                self._opened_at.pop(name, None)
                self._failures[name] = 0

        try:
            result = await handler(request)
        except BaseException:
            await self._record_failure(name)
            raise
        await self._record_success(name)
        return result

    def wrap_tool_call(
        self, request: ToolCallRequest, handler: Callable[[ToolCallRequest], Any]
    ) -> Any:
        name = str(request.tool_call.get("name", ""))
        if name not in self._protected or self.state_of(name) == CircuitState.OPEN:
            return (
                handler(request)
                if name not in self._protected
                else _reject(request, name, int(self._cooldown))
            )
        return handler(request)

    # ------------------------------------------------------------ 计数

    async def _record_failure(self, name: str) -> None:
        async with self._lock:
            count = self._failures.get(name, 0) + 1
            self._failures[name] = count
            if count >= self._threshold:
                self._opened_at[name] = self._clock()
                logger.warning(
                    "沙箱熔断打开：%s 连续失败 %s 次，暂停 %ss", name, count, self._cooldown
                )

    async def _record_success(self, name: str) -> None:
        async with self._lock:
            self._failures[name] = 0
            self._opened_at.pop(name, None)


def _reject(request: ToolCallRequest, name: str, remaining: int) -> ToolMessage:
    error = BusinessError(
        f"{name} 暂时不可用（连续执行失败，已熔断）",
        hint=f"大约 {max(remaining, 0)} 秒后会自动恢复；这期间请改用工具数据或手工估算，"
        "并说明无法精确计算",
    )
    return ToolMessage(
        content=serialize(ToolResult.failure(error)),
        tool_call_id=str(request.tool_call.get("id", "")),
        status="error",
    )
