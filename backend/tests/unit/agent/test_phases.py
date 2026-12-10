"""四阶段状态机的测试。

阶段错乱是最难查的一类问题：用户看到进度条倒退、或者「已完成」之后还在跑工具。
所以这里把每条合法/非法迁移都钉一遍，包括「同一阶段重复触发」这种中间件里真实会发生的事。
"""

from __future__ import annotations

import pytest

from autoparts.agent.harness.phases import (
    ALLOWED_TRANSITIONS,
    PHASE_LABELS,
    PHASE_ORDER,
    Phase,
    PhaseMachine,
)
from autoparts.shared.errors import BusinessError


def machine_at(*phases: Phase) -> PhaseMachine:
    machine = PhaseMachine()
    for phase in phases:
        machine.advance(phase)
    return machine


def path_to(phase: Phase | None) -> tuple[Phase, ...]:
    """走到某阶段的一条合法路径（用来构造用例的初始状态）。"""
    routes: dict[Phase | None, tuple[Phase, ...]] = {
        None: (),
        Phase.PLANNING: (Phase.PLANNING,),
        Phase.EXECUTING: (Phase.PLANNING, Phase.EXECUTING),
        Phase.REVIEWING: (Phase.PLANNING, Phase.EXECUTING, Phase.REVIEWING),
        Phase.RESULT: (Phase.PLANNING, Phase.EXECUTING, Phase.RESULT),
    }
    return routes[phase]


def test_starts_empty() -> None:
    machine = PhaseMachine()

    assert machine.phase is None
    assert machine.history == []
    assert machine.label == "未开始"
    assert machine.is_done is False


def test_happy_path_visits_all_four_phases() -> None:
    machine = machine_at(*(PHASE_ORDER))

    assert machine.phase is Phase.RESULT
    assert machine.history == [*PHASE_ORDER]
    assert machine.is_done is True
    assert machine.label == "result(已完成)"


def test_executing_can_skip_review() -> None:
    """「你好」这种请求不值得走评审：执行完直接出结果。"""
    machine = machine_at(Phase.PLANNING, Phase.EXECUTING, Phase.RESULT)

    assert machine.is_done is True
    assert Phase.REVIEWING not in machine.history


def test_review_can_bounce_back_to_execution() -> None:
    """评审打回是回路的意义，不是失败。"""
    machine = machine_at(Phase.PLANNING, Phase.EXECUTING, Phase.REVIEWING, Phase.EXECUTING)

    assert machine.phase is Phase.EXECUTING
    assert machine.history[-2:] == [Phase.REVIEWING, Phase.EXECUTING]


def test_same_phase_is_a_noop() -> None:
    """中间件可能被重复触发：同一阶段再进一次不该报错，也不该污染 history。"""
    machine = machine_at(Phase.PLANNING, Phase.EXECUTING)

    machine.advance(Phase.EXECUTING)

    assert machine.history == [Phase.PLANNING, Phase.EXECUTING]


@pytest.mark.parametrize(
    ("start", "target"),
    [
        (None, Phase.EXECUTING),  # 没规划就执行
        (None, Phase.RESULT),  # 没干任何事就出结果
        (Phase.PLANNING, Phase.RESULT),  # 规划完直接宣布完成
        (Phase.PLANNING, Phase.REVIEWING),  # 还没执行就评审
        (Phase.EXECUTING, Phase.PLANNING),  # 执行中回头重新规划
        (Phase.REVIEWING, Phase.PLANNING),  # 评审中回头重新规划
        (Phase.RESULT, Phase.PLANNING),  # 结束后重开
        (Phase.RESULT, Phase.EXECUTING),
    ],
)
def test_illegal_transitions_are_rejected(start: Phase | None, target: Phase) -> None:
    machine = machine_at(*path_to(start))

    with pytest.raises(BusinessError) as excinfo:
        machine.advance(target)

    assert "不能从" in str(excinfo.value)
    assert excinfo.value.hint  # 必须告诉人允许的下一步
    assert machine.phase is start  # 失败不改变状态


def test_error_message_lists_allowed_next_steps() -> None:
    machine = machine_at(Phase.PLANNING, Phase.EXECUTING)

    with pytest.raises(BusinessError) as excinfo:
        machine.advance(Phase.PLANNING)

    assert "reviewing" in excinfo.value.hint
    assert "result" in excinfo.value.hint


def test_terminal_phase_says_so() -> None:
    machine = machine_at(*(PHASE_ORDER))

    with pytest.raises(BusinessError) as excinfo:
        machine.advance(Phase.EXECUTING)

    assert "终态" in excinfo.value.hint


def test_transition_table_covers_every_phase() -> None:
    """加阶段时忘了配流转会在这里挂掉，而不是留一个放行的默认分支。"""
    for phase in PHASE_ORDER:
        assert phase in ALLOWED_TRANSITIONS

    assert ALLOWED_TRANSITIONS[None] == frozenset({Phase.PLANNING})
    assert ALLOWED_TRANSITIONS[Phase.RESULT] == frozenset()


def test_labels_are_chinese_and_complete() -> None:
    assert set(PHASE_LABELS) == set(PHASE_ORDER)
    assert all(label and not label.isascii() for label in PHASE_LABELS.values())


def test_accepted_phase_name_as_string() -> None:
    """阶段值可能来自配置/事件字符串：收下它，但只认枚举里的那四个。"""
    machine = PhaseMachine()

    assert machine.advance(Phase("planning")) is Phase.PLANNING  # type: ignore[arg-type]

    with pytest.raises(ValueError):
        machine.advance(Phase("thinking"))  # type: ignore[arg-type]
