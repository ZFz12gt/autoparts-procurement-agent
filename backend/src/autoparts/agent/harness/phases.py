"""四阶段状态机：planning → executing → reviewing → result。

为什么要有它：LLM 的一次「查 + 分析 + 下单」不是一句话，而是一段过程。前端需要一个
可展示的进度（用户能看到它在干什么），后端需要一个可判定的位置（这一步该不该评审）。
把阶段藏进提示词里让模型自己声明，等于让被监督者报告自己的进度。

几条刻意的规则：
- **规划有两个入口**：回合开始（未开始 → planning），以及上一轮的 result。
  阶段跟着 ``thread_id`` 持久化，不放开 result → planning 的话，第二次提问就永远
  停在「已完成」，进度条再也动不了。
- **执行可以直接到结果**：不是每个问题都值得评审（「你好」也要走 grader 是浪费）。
- **规划也可以直接到结果**：一轮就答完的简单请求不必假装自己「执行」过。
- **评审可以打回执行**：这是回路的意义。打回不是失败，是「重做一次」。
- 自环（executing → executing、reviewing → reviewing）写在表里但不产生事件：
  ``advance`` 对同阶段是 no-op，留着是为了和参考实现的迁移表逐条对得上。
- **thinking 是流开始前的占位态**：前端已经收到连接、但 before_agent 还没跑。
  它不是 DSL 阶段（不进 harness.yaml 的 phases 列表），只用于 SSE 的首帧。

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

    #: 流已开始、模型还没开始干活。不是 DSL 阶段，不参与 yaml 校验。
    THINKING = "thinking"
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

#: 展示顺序。``PHASE_ORDER`` 只含 DSL 的四个阶段（yaml 要照着它校验），
#: 但排序/报错文案里也要给 thinking 一个位置。
_SORT_ORDER: tuple[Phase, ...] = (Phase.THINKING, *PHASE_ORDER)

PHASE_LABELS: dict[Phase, str] = {
    Phase.THINKING: "思考中",
    Phase.PLANNING: "规划中",
    Phase.EXECUTING: "执行中",
    Phase.REVIEWING: "审查中",
    Phase.RESULT: "已完成",
}

#: 允许的迁移表。写成显式表而不是 if-else：加阶段时忘了配转换会变成 KeyError，
#: 而不是一个悄悄放行的默认分支。逐条与参考实现对齐（含直连与自环），
#: 这样两边对比时差异只会在「钩子怎么写」，不在「哪些边算合法」。
ALLOWED_TRANSITIONS: dict[Phase | None, frozenset[Phase]] = {
    None: frozenset({Phase.PLANNING}),  # 新会话首轮（thinking 只是 SSE 占位，不进 state）
    Phase.THINKING: frozenset({Phase.PLANNING}),  # 仅流刚开始
    # 规划完直接收尾：一轮答完的简单请求不必经过 executing
    Phase.PLANNING: frozenset({Phase.EXECUTING, Phase.REVIEWING, Phase.RESULT}),
    Phase.EXECUTING: frozenset({Phase.EXECUTING, Phase.REVIEWING, Phase.RESULT}),
    # 评审打回执行是回路；评审原地不动是重评一次
    Phase.REVIEWING: frozenset({Phase.REVIEWING, Phase.EXECUTING, Phase.RESULT}),
    # 新一轮对话回到 planning：阶段按 thread_id 持久化，不放开这条边，
    # 第二次提问就会被卡在 result 上（迁移失败只在日志里留一行 warning）。
    Phase.RESULT: frozenset({Phase.PLANNING, Phase.RESULT}),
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
        return (
            "、".join(
                f"{phase.value}({PHASE_LABELS[phase]})"
                for phase in sorted(phases, key=_SORT_ORDER.index)
            )
            or "无（无可走的下一步）"
        )
