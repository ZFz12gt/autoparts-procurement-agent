"""打分：一次问答算不算对，只用一个纯函数判。

刻意简单（工具命中 + 关键词命中），因为评测的价值在**数据集与趋势**，不在打分器有多聪明。
打分器一复杂，人就开始调打分器而不是改产品。
"""

from __future__ import annotations

from dataclasses import dataclass, field

from .dataset import EvalCase


@dataclass(slots=True)
class CaseResult:
    case_id: str
    question: str
    tools: list[str]
    answer: str
    duration_ms: int
    error: str | None = None
    #: 是否停在中途等人工审批（写操作的正常终点）
    interrupted: bool = False
    #: 期望调用的工具（组件指标要算「多调了几个」，光看缺什么不够）
    expected: list[str] = field(default_factory=list)
    missing_tools: list[str] = field(default_factory=list)
    missing_terms: list[str] = field(default_factory=list)

    @property
    def tool_ok(self) -> bool:
        return not self.missing_tools

    @property
    def terms_ok(self) -> bool:
        # 中断的场景没有回答，关键词检查无从谈起：此时只认工具
        return self.interrupted or not self.missing_terms

    @property
    def passed(self) -> bool:
        return self.error is None and self.tool_ok and self.terms_ok


def _matched_expectation(case: EvalCase, tools: list[str]) -> tuple[str, ...] | None:
    """主期望与等价组里，第一组全部命中的。都不中返回 None。"""
    for group in (case.expect_tools, *case.alt_tools):
        if all(name in tools for name in group):
            return group
    return None


def score(
    case: EvalCase,
    *,
    tools: list[str],
    answer: str,
    duration_ms: int,
    error: str | None = None,
    interrupted: bool = False,
) -> CaseResult:
    """判定一条案例。缺失项都要列出来——报告里要能看出「差在哪一格」。"""
    matched = _matched_expectation(case, tools)
    missing_tools = [] if matched else list(case.expect_tools)
    missing_terms = [term for term in case.must_mention if term not in answer]
    return CaseResult(
        case_id=case.id,
        question=case.question,
        tools=tools,
        answer=answer,
        duration_ms=duration_ms,
        error=error,
        interrupted=interrupted,
        # 走等价组命中时，精确率按那一组算：否则「换了同样对的工具」会被扣成多余调用
        expected=list(matched or case.expect_tools),
        missing_tools=missing_tools,
        missing_terms=missing_terms,
    )
