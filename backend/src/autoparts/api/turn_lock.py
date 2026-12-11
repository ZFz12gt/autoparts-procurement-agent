"""同一用户的回合互斥。

为什么需要：沙箱工作区（``/work``）、产物目录、会话 checkpointer 都是**按用户分**的资源。
同一用户并发跑两轮，会在同一个工作区里互相覆盖文件；更隐蔽的是历史快照——

    回合开始时读一次 history，整份塞给图（``initial["messages"]``）。

两轮并发时，后启动的那一轮读到的是「上一轮还没写回去」的旧历史，于是同一句话问两次，
第二次的回答里看不见第一次的答案。锁把「读历史」和「写回历史」圈进同一个临界区，
这个窗口就不存在了。

锁按 ``user_id`` 分桶：不同用户本来就隔离在各自的沙箱里，让他们互相排期只是白白变慢。
单用户模式（``user_id`` 为空）所有回合共享一把锁——那时沙箱也只有一份。
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from ..shared.log import get_logger

__all__ = ["TurnLocks"]

logger = get_logger(__name__)

#: 排队超过这么久才值得记一笔。低于它是正常抖动，记了只是噪音。
_SLOW_WAIT_MS = 200

#: 锁表上限。一个 demo 进程的服务用户数是有限的；超过只可能是有人刷 user_id。
_MAX_LOCKS = 512


class TurnLocks:
    """按用户分桶的回合锁。进程级对象，跨请求共享（建在中间件实例上等于没有锁）。"""

    def __init__(self, *, max_locks: int = _MAX_LOCKS) -> None:
        self._locks: dict[str, asyncio.Lock] = {}
        self._max = max_locks

    def for_user(self, user_id: str | None) -> asyncio.Lock:
        """取这个用户的锁。没有就建一把。

        这里没有 await，所以「查-建」不会被打断，不需要额外的守卫锁。
        """
        key = user_id or ""
        lock = self._locks.get(key)
        if lock is None:
            if len(self._locks) >= self._max:
                self._prune()
            lock = self._locks[key] = asyncio.Lock()
        return lock

    @asynccontextmanager
    async def hold(self, user_id: str | None) -> AsyncIterator[None]:
        """持锁跑完一个回合。不管成功、报错还是客户端断开，退出时都会释放。"""
        lock = self.for_user(user_id)
        started = time.perf_counter()
        await lock.acquire()
        waited_ms = int((time.perf_counter() - started) * 1000)
        if waited_ms >= _SLOW_WAIT_MS:
            # 用户连点、或上一轮真的很长。记一笔，排查「怎么这么慢」时能对上。
            logger.info("回合排队 %dms（user=%s）", waited_ms, user_id or "单用户")
        try:
            yield
        finally:
            lock.release()

    def _prune(self) -> None:
        """丢掉没人持有的锁，避免用户数一多就把锁表养成内存泄漏。

        只丢空闲的那部分：正在跑的回合手里的锁对象不能被换掉，否则它会和下一个
        同用户请求各锁一把，互斥就失效了。
        """
        for key in [key for key, lock in self._locks.items() if not lock.locked()]:
            del self._locks[key]
        if len(self._locks) >= self._max:
            # 宁可让锁表继续长，也不发两把锁给同一个用户：互斥正确性优先于内存上限
            logger.warning("同时活跃的回合超过 %d 个，锁表继续增长", self._max)
