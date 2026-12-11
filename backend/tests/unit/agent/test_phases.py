"""四阶段状态机的测试。

阶段错乱是最难查的一类问题：用户看到进度条倒退、或者「已完成」之后还在跑工具。
所以这里把每条合法/非法迁移都钉一遍，包括「同一阶段重复触发」这种中间件里真实会发生的事。

两条容易搞反的规则：
- ``result → planning`` 是**合法**的：阶段跟着 thread_id 持久化，不放开这条边，
  第二次提问就会被卡在「已完成」上；
- ``thinking`` 不是 DSL 阶段（不进 harness.yaml），只用于流开始前的 SSE 首帧。
"""

from __future__ import annotations

import pytest
from langchain_core.messages import AIMessage, HumanMessage

from autoparts.agent.harness.config import DEFAULT_CONFIG
from autoparts.agent.harness.middlewares import HarnessPhaseMiddleware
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


def test_planning_can_finish_without_executing() -> None:
    """一轮就答完的简单请求不必假装自己「执行」过（与参考实现的迁移表对齐）。"""
    machine = machine_at(Phase.PLANNING, Phase.RESULT)

    assert machine.is_done is True
    assert machine.history == [Phase.PLANNING, Phase.RESULT]


def test_same_phase_is_a_noop() -> None:
    """中间件可能被重复触发：同一阶段再进一次不该报错，也不该污染 history。"""
    machine = machine_at(Phase.PLANNING, Phase.EXECUTING)

    machine.advance(Phase.EXECUTING)

    assert machine.history == [Phase.PLANNING, Phase.EXECUTING]


def test_new_turn_returns_to_planning() -> None:
    """阶段按 thread_id 持久化：第二轮必须能从 result 回到 planning。

    不放这条边时迁移会被宽恕（只打一行 warning），于是进度条从第二轮起永远卡在
    「已完成」——用户看不出错，只觉得系统变蠢了。
    """
    machine = machine_at(*(PHASE_ORDER))

    machine.advance(Phase.PLANNING)

    assert machine.phase is Phase.PLANNING
    assert machine.is_done is False


@pytest.mark.parametrize(
    ("start", "target"),
    [
        (None, Phase.THINKING),  # thinking 只是 SSE 占位，不能写进 state
        (None, Phase.EXECUTING),  # 没规划就执行
        (None, Phase.RESULT),  # 没干任何事就出结果
        (Phase.THINKING, Phase.EXECUTING),  # 想过就直接执行
        (Phase.THINKING, Phase.RESULT),  # 想过就直接宣布完成
        (Phase.EXECUTING, Phase.PLANNING),  # 执行中回头重新规划
        (Phase.REVIEWING, Phase.PLANNING),  # 评审中回头重新规划
        (Phase.RESULT, Phase.EXECUTING),
    ],
)
def test_illegal_transitions_are_rejected(start: Phase | None, target: Phase) -> None:
    machine = PhaseMachine(phase=start)  # 直接从目标阶段起步，只测这一条边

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


def test_terminal_phase_lists_what_is_still_allowed() -> None:
    machine = machine_at(*(PHASE_ORDER))

    with pytest.raises(BusinessError) as excinfo:
        machine.advance(Phase.EXECUTING)

    assert "planning" in excinfo.value.hint
    assert "已无可走的下一步" not in excinfo.value.hint


def test_transition_table_covers_every_phase() -> None:
    """加阶段时忘了配流转会在这里挂掉，而不是留一个放行的默认分支。"""
    for phase in PHASE_ORDER:
        assert phase in ALLOWED_TRANSITIONS

    assert ALLOWED_TRANSITIONS[None] == frozenset({Phase.PLANNING})
    assert ALLOWED_TRANSITIONS[Phase.THINKING] == frozenset({Phase.PLANNING})
    assert ALLOWED_TRANSITIONS[Phase.PLANNING] == frozenset(
        {Phase.EXECUTING, Phase.REVIEWING, Phase.RESULT}
    )
    assert ALLOWED_TRANSITIONS[Phase.RESULT] == frozenset({Phase.PLANNING, Phase.RESULT})


def test_labels_are_chinese_and_complete() -> None:
    """每个阶段都要有中文标签；thinking 不参与 yaml 校验，但也要能展示。"""
    assert set(PHASE_ORDER) <= set(PHASE_LABELS)
    assert Phase.THINKING in PHASE_LABELS
    assert all(label and not label.isascii() for label in PHASE_LABELS.values())


def test_thinking_is_not_a_dsl_phase() -> None:
    """harness.yaml 只校验这四个阶段；thinking 加进去会让所有已有配置变成非法。"""
    assert Phase.THINKING not in PHASE_ORDER


def test_accepted_phase_name_as_string() -> None:
    """阶段值可能来自配置/事件字符串：收下它，但只认枚举里的那几个。"""
    machine = PhaseMachine()

    assert machine.advance(Phase("planning")) is Phase.PLANNING  # type: ignore[arg-type]
    assert Phase("thinking") is Phase.THINKING

    with pytest.raises(ValueError):
        machine.advance(Phase("nope"))  # type: ignore[arg-type]


# ---------------------------------------------------------------- 中间件写进 state 的东西


def middleware() -> HarnessPhaseMiddleware:
    return HarnessPhaseMiddleware(DEFAULT_CONFIG)


def test_middleware_syncs_the_plan_from_todos() -> None:
    """todos 是工具写的原始状态，plan 是给消费方的稳定形状：两者一起进 state。"""
    state = {
        "phase": "executing",
        "todos": [{"content": "查库存", "status": "in_progress"}],
        "messages": [],
    }

    update = middleware().after_agent(state, None)

    assert update["phase"] == "result"
    assert update["plan"]["steps"][0]["content"] == "查库存"
    assert update["plan"]["current_step"] == "step-0"


def test_middleware_does_not_rewrite_an_unchanged_plan() -> None:
    """内容没变就不写：每次钩子都重写会把「同一份计划」变成每次都变了。"""
    plan = {
        "steps": [{"id": "step-0", "content": "查库存", "status": "completed"}],
        "current_step": None,
    }
    state = {
        "phase": "executing",
        "todos": [{"content": "查库存", "status": "completed"}],
        "plan": plan,
        "messages": [],
    }

    assert middleware().after_agent(state, None) == {"phase": "result", "phase_label": "已完成"}


def test_pending_tool_calls_keep_the_phase_but_still_sync_the_plan() -> None:
    state = {
        "phase": "executing",
        "todos": [{"content": "查库存", "status": "in_progress"}],
        "messages": [
            AIMessage(
                content="",
                tool_calls=[
                    {"name": "inventory_warning", "args": {}, "id": "c1", "type": "tool_call"}
                ],
            )
        ],
    }

    update = middleware().after_model(state, None)

    assert "phase" not in update
    assert update["plan"]["current_step"] == "step-0"


# ---------------------------------------------------------------- 阶段跟着真实决定走


def test_review_phase_follows_the_seeded_decision() -> None:
    """路由问过模型分类器之后，中间件不能再按同步规则判一遍：两套规则不一致时，
    阶段会说「已完成」，而评审其实还在后面跑。"""
    state = {"phase": "executing", "will_review": True, "messages": [AIMessage("答完了")]}

    assert middleware().after_model(state, None)["phase"] == "reviewing"


def test_no_review_goes_straight_to_result() -> None:
    state = {
        "phase": "executing",
        "will_review": False,
        "messages": [AIMessage("你好，需要查什么？")],
    }

    assert middleware().after_model(state, None)["phase"] == "result"


def test_without_a_seeded_decision_the_local_rules_still_apply() -> None:
    """CLI 直接调图时没有路由，回退到本地规则（这里命中供应商关键词）。"""
    state = {"phase": "executing", "messages": [HumanMessage("查一下 A 供应商信用")]}

    assert middleware().after_model(state, None)["phase"] == "reviewing"
