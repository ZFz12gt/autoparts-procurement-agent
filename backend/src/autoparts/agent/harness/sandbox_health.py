"""沙箱健康检查：每次对话开始前探一下，坏了就重建。

为什么值得花这一次 `exec true`：docker daemon 卡住时容器**看起来还在**（`docker ps`
有它），但每次 `exec` 都会等到超时。用户看到的是「第一次查库存还好，第二次就卡 5 秒
然后失败」——这种半死状态不主动探，就只能等用户撞上。

节流（默认 30 秒）是必须的：每个回合都探一次，等于给每次提问加一次 docker 往返。
探活失败不抛异常——沙箱是增强能力，挂了应该降级成「这条工具不可用」，而不是让整轮中断。
"""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any, Protocol

from langchain.agents.middleware import AgentMiddleware

from ...shared.log import get_logger

__all__ = ["HealthProbe", "SandboxHealthMiddleware"]

logger = get_logger(__name__)


class HealthProbe(Protocol):
    """能自检的执行器。池子返回「销毁了几个」，一次性容器返回「daemon 还活着吗」。"""

    async def health_check(self) -> Any: ...


class SandboxHealthMiddleware(AgentMiddleware):
    def __init__(
        self,
        probe: HealthProbe,
        *,
        interval: float = 30.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        super().__init__()
        self._probe = probe
        self._interval = interval
        self._clock = clock
        self._checked_at = 0.0
        #: 最近一次探活结论，给 /ready 与排障用
        self.healthy = True

    def before_agent(self, state: Any, runtime: Any) -> None:
        self._maybe_check()

    async def abefore_agent(self, state: Any, runtime: Any) -> None:
        await self._maybe_check_async()

    async def _maybe_check_async(self) -> None:
        now = self._clock()
        if now - self._checked_at < self._interval:
            return
        self._checked_at = now
        try:
            result = await self._probe.health_check()
        except Exception as exc:
            self.healthy = False
            logger.warning("沙箱探活失败：%s", exc)
            return
        # 两种返回约定：一次性容器给 bool（daemon 还活着吗），池子给 int（销毁了几个），
        # 后者 0 才是健康。bool 也 isinstance(int)，所以先判 bool。
        self.healthy = result if isinstance(result, bool) else result == 0
        if not self.healthy:
            logger.warning("沙箱探活发现异常容器，已回收")

    def _maybe_check(self) -> None:
        """同步路径只更新节流时间：同步钩子里没法跑异步探活。"""
        self._checked_at = self._clock()
