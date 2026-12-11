"""「这一轮能不能重跑」的判据。

打回重跑是本项目的核心卖点，但它有一个前提：重跑不会重复产生副作用。两个已知的例外——
写库和子 Agent 委派——都必须被拦住，否则用户看到的是「评审打回」，
系统实际做的是「再下一遍单」或「把整段分析再做一遍」。
"""

from __future__ import annotations

from autoparts.agent.subagents import DELEGATE_TOOL
from autoparts.agent.tracing import TraceRecorder
from autoparts.api.routers.chat import _not_replayable


def recorder(*calls: tuple[str, bool]) -> TraceRecorder:
    """按 (工具名, 是否成功) 造一条 trace。"""
    record = TraceRecorder(session_id="s", question="q")
    for index, (name, ok) in enumerate(calls):
        run_id = f"run-{index}"
        record.tool_started(run_id, name)
        record.tool_finished(run_id, name, ok=ok)
    return record


def test_read_only_turn_can_be_replayed() -> None:
    """只读的一轮打回重跑是安全的：这正是评审回路存在的意义。"""
    assert not _not_replayable(recorder(("inventory_warning", True), ("part_search", True)))


def test_successful_write_blocks_the_replay() -> None:
    assert _not_replayable(recorder(("part_search", True), ("order_create", True)))


def test_failed_write_does_not_block() -> None:
    """写失败等于没写：重跑不会多下一单。"""
    assert not _not_replayable(recorder(("order_create", False)))


def test_delegation_blocks_the_replay() -> None:
    """子图的工具记录不会完整回到主图：看不出来它做过什么，就别赌它没副作用。"""
    assert _not_replayable(recorder((DELEGATE_TOOL, True)))


def test_failed_delegation_does_not_block() -> None:
    assert not _not_replayable(recorder((DELEGATE_TOOL, False)))


def test_empty_turn_can_be_replayed() -> None:
    assert not _not_replayable(recorder())
