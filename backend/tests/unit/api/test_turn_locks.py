"""同一用户的回合互斥。

这一层没有 IO，所以能直接断言「谁先谁后」；集成层的用例只验证它在真流里确实生效。
"""

from __future__ import annotations

import asyncio

import pytest

from autoparts.api.turn_lock import TurnLocks


async def test_same_user_runs_one_turn_at_a_time() -> None:
    """两轮不能重叠：重叠会让后一轮读到前一轮还没写回的旧历史。"""
    locks = TurnLocks()
    order: list[str] = []

    async def turn(name: str, delay: float) -> None:
        async with locks.hold("u1"):
            order.append(f"{name}:start")
            await asyncio.sleep(delay)
            order.append(f"{name}:end")

    await asyncio.gather(turn("a", 0.02), turn("b", 0))

    assert order == ["a:start", "a:end", "b:start", "b:end"]


async def test_different_users_do_not_wait_for_each_other() -> None:
    """沙箱本来就按用户隔离，互相排期只是白白变慢。"""
    locks = TurnLocks()
    order: list[str] = []

    async def turn(name: str, user: str, delay: float) -> None:
        async with locks.hold(user):
            order.append(f"{name}:start")
            await asyncio.sleep(delay)
            order.append(f"{name}:end")

    await asyncio.gather(turn("a", "u1", 0.02), turn("b", "u2", 0))

    assert order == ["a:start", "b:start", "b:end", "a:end"]


async def test_single_user_mode_shares_one_lock() -> None:
    """不区分用户时沙箱也只有一份，所以所有回合共用一把锁。"""
    locks = TurnLocks()

    assert locks.for_user(None) is locks.for_user("")
    assert locks.for_user("u1") is not locks.for_user(None)


async def test_lock_is_released_when_the_turn_crashes() -> None:
    """崩掉的回合不释放锁，这个用户后面的提问就全部排队等一个已经死掉的回合。"""
    locks = TurnLocks()

    with pytest.raises(RuntimeError):
        async with locks.hold("u1"):
            raise RuntimeError("boom")

    assert not locks.for_user("u1").locked()


async def test_idle_locks_are_pruned_when_the_table_is_full() -> None:
    """用户数一多，锁表不能变成内存泄漏。"""
    locks = TurnLocks(max_locks=4)
    stale = locks.for_user("stale")
    for index in range(4):
        locks.for_user(f"u{index}")

    assert locks.for_user("stale") is not stale


async def test_a_busy_lock_is_never_pruned() -> None:
    """正在跑的回合手里的锁对象不能被换掉，否则下一个同用户请求会拿到另一把锁，互斥失效。"""
    locks = TurnLocks(max_locks=2)
    held = locks.for_user("busy")
    await held.acquire()
    try:
        for index in range(4):
            locks.for_user(f"u{index}")

        assert locks.for_user("busy") is held
    finally:
        held.release()
