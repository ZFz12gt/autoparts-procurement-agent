"""打分：一次问答算不算对，只用一个纯函数判。

三层，各拦一类错：

1. **工具命中** —— 该调的工具调到了吗（调错工具 = 提示词/工具描述的问题）；
2. **关键词** —— 用户看得到结论吗（工具对了但答非所问照样不行）；
3. **结构化断言** —— 模型真的读了 ERP 吗（见 ``checks.py``：查流水、查订单表、查中断载荷）。

前两层只管「说得像」，第三层管「做对了」。只有第三层能判「该写没写」「不该写却写了」
「写了但写错参数」——这些恰好是采购场景里唯一不能错的部分。

刻意不做一个综合分：综合分只能排序，不能指路，而评测存在的意义是指路。
"""

from __future__ import annotations

from dataclasses import dataclass, field

from .checks import ErpSnapshot, run_checks
from .dataset import EvalCase


@dataclass(slots=True)
class CaseResult:
    case_id: str
    question: str
    tools: list[str]
    answer: str
    duration_ms: int
    error: str | None = None
    #: 结束时是否仍停在中途等人工审批（写操作的正常终点之一）
    interrupted: bool = False
    #: 替人点过的审批按钮（approve / reject）；None = 没走恢复
    resumed: str | None = None
    #: 期望调用的工具（组件指标要算「多调了几个」，光看缺什么不够）
    expected: list[str] = field(default_factory=list)
    missing_tools: list[str] = field(default_factory=list)
    missing_terms: list[str] = field(default_factory=list)
    #: 调在「期望 ∪ 允许」之外的调用：这才是「乱调」，跟「多步」无关
    waste_tools: list[str] = field(default_factory=list)
    #: 结构化断言失败项："名字：原因"。全过就是空
    failed_checks: list[str] = field(default_factory=list)
    #: 这条案例是否声明过断言。报告要能区分「没断言」与「断言全过」
    checks_declared: bool = False

    @property
    def tool_ok(self) -> bool:
        return not self.missing_tools

    @property
    def terms_ok(self) -> bool:
        # 中断的场景没有回答，关键词检查无从谈起：此时只认工具与断言
        return self.interrupted or not self.missing_terms

    @property
    def waste_ok(self) -> bool:
        return not self.waste_tools

    @property
    def checks_ok(self) -> bool:
        return not self.failed_checks

    @property
    def passed(self) -> bool:
        return self.error is None and self.tool_ok and self.terms_ok and self.checks_ok


def _matched_expectation(case: EvalCase, tools: list[str]) -> tuple[str, ...] | None:
    """主期望与等价组里，第一组全部命中的。都不中返回 None。"""
    for group in (case.expect_tools, *case.alt_tools):
        if all(name in tools for name in group):
            return group
    return None


def _waste(case: EvalCase, tools: list[str], matched: tuple[str, ...] | None) -> list[str]:
    """调在「期望 ∪ 允许 ∪ 等价组」之外的调用。

    这是精确率的替代口径。精确率 = 命中 / 全部调用，任何多步链路都会把它压低
    （写下单本来就是查件 → 查供应商 → 建单三步），所以它测的是「链路长短」，不是
    「有没有乱调」。把允许集合减掉，剩下的才是真的浪费。
    """
    allowed = set(matched or case.expect_tools) | set(case.allow_tools)
    for group in case.alt_tools:
        allowed |= set(group)
    return [name for name in tools if name not in allowed]


def score(
    case: EvalCase,
    *,
    tools: list[str],
    answer: str,
    duration_ms: int,
    error: str | None = None,
    interrupted: bool = False,
    resumed: str | None = None,
    snap: ErpSnapshot | None = None,
) -> CaseResult:
    """判定一条案例。缺失项都要列出来——报告里要能看出「差在哪一格」。"""
    matched = _matched_expectation(case, tools)
    missing_tools = [] if matched else list(case.expect_tools)
    waste_tools = _waste(case, tools, matched)
    missing_terms = [term for term in case.must_mention if term not in answer]
    failed_checks: list[str] = []
    if case.checks:
        # fail-closed：声明了断言却没给快照，不能悄悄算过——那正是评测最坏的失效方式
        failed_checks = (
            run_checks(case, snap) if snap is not None else ["没有 ERP 快照，结构化断言未执行"]
        )
    return CaseResult(
        case_id=case.id,
        question=case.question,
        tools=tools,
        answer=answer,
        duration_ms=duration_ms,
        error=error,
        interrupted=interrupted,
        resumed=resumed,
        # 走等价组命中时，精确率按那一组算：否则「换了同样对的工具」会被扣成多余调用
        expected=list(matched or case.expect_tools),
        missing_tools=missing_tools,
        missing_terms=missing_terms,
        waste_tools=waste_tools,
        failed_checks=failed_checks,
        checks_declared=bool(case.checks),
    )
