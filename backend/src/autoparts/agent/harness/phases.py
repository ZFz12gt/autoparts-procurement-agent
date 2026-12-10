"""四阶段状态机：planning → executing → reviewing → result。

为什么要有它：LLM 的一次「查 + 分析 + 下单」不是一句话，而是一段过程。前端需要一个
可展示的进度（用户能看到它在干什么），后端需要一个可判定的位置（这一步该不该评审）。
把阶段藏进提示词里让模型自己声明，等于让被监督者报告自己的进度。

几条刻意的规则：
- **规划只有一个入口**：还没开始时才允许进入 planning，避免一个回合里反复「重新规划」。
- **执行可以直接到结果**：不是每个问题都值得评审（「你好」也要走 grader 是浪费）。
- **评审可以打回执行**：这是回路的意义。打回不是失败，是「重做一次」。
- **结果态是终态**：结束后不允许再流转，想继续就开新一轮——否则历史里会出现
  两个 result 之间的悬空阶段。

非法流转一律抛 BusinessError（带允许的下一步），而不是静默纠正：静默纠正会让
「阶段不对」这种 bug 在日志里完全看不出来。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum

from ...shared.errors import BusinessError

__all__ = [
    "ALLOWED_TRANSITIONS",
    "PHASE_LABELS",
    "PHASE_ORDER",
    "Phase",
    "PhaseMachine",
]


class Phase(StrEnum):
    """阶段值。与 SSE 事件里的 ``phase`` 字段一一对应，前端按这个值选样式。"""

    PLANNING = "planning"
    EXECUTING = "executing"
    REVIEWING = "reviewing"
    RESULT = "result"


PHASE_ORDER: tuple[Phase, ...] = (
    Phase.PLANNING,
    Phase.EXECUTING,
    Phase.REVIEWING,
    Phase.RESULT,
)

PHASE_LABELS: dict[Phase, str] = {
    Phase.PLANNING: "规划中",
    Phase.EXECUTING: "执行中",
    Phase.REVIEWING: "审查中",
    Phase.RESULT: "已完成",
}

#: 允许的迁移表。写成显式表而不是 if-else：加阶段时忘了配转换会变成 KeyError，
#: 而不是一个悄悄放行的默认分支。
ALLOWED_TRANSITIONS: dict[Phase | None, frozenset[Phase]] = {
    None: frozenset({Phase.PLANNING}),
    Phase.PLANNING: frozenset({Phase.EXECUTING}),
    Phase.EXECUTING: frozenset({Phase.REVIEWING, Phase.RESULT}),
    Phase.REVIEWING: frozenset({Phase.EXECUTING, Phase.RESULT}),
    Phase.RESULT: frozenset(),
}


@dataclass(slots=True)
class PhaseMachine:
    """一次回合的阶段轨迹。纯内存、无 IO，方便在中间件和测试里随手用。"""

    phase: Phase | None = None
    history: list[Phase] = field(default_factory=list)

    def advance(self, target: Phase) -> Phase:
        """流转到目标阶段。同一阶段重复调用是 no-op（中间件可能重复触发）。"""
        wanted = Phase(target)
        if self.phase is wanted:
            return wanted

        allowed = ALLOWED_TRANSITIONS[self.phase]
        if wanted not in allowed:
            raise BusinessError(
                f"阶段不能从 {self._name(self.phase)} 流转到 {wanted.value}",
                hint=f"允许的下一步：{self._names(allowed)}",
            )
        self.phase = wanted
        self.history.append(wanted)
        return wanted

    @property
    def is_done(self) -> bool:
        return self.phase is Phase.RESULT

    @property
    def label(self) -> str:
        return self._name(self.phase)

    @staticmethod
    def _name(phase: Phase | None) -> str:
        return "未开始" if phase is None else f"{phase.value}({PHASE_LABELS[phase]})"

    @staticmethod
    def _names(phases: frozenset[Phase]) -> str:
        return "、".join(
            f"{phase.value}({PHASE_LABELS[phase]})"
            for phase in sorted(phases, key=PHASE_ORDER.index)
        ) or "无（已是终态）"
