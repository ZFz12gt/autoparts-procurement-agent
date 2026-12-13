"""组件指标：把「整体通过率」拆成几个能定位问题的数。

通过率只回答「有没有变好」。要回答「为什么变差」，得看：
- 工具选得对不对（选错工具 = 提示词或工具描述的问题，跟模型推理无关）；
- 有没有多调（多调说明工具描述没划清边界，白烧 token）；
- 回答有没有覆盖要点（工具对了但没写结论 = 提示词里「必须引用证据」那条没生效）；
- 审批恢复跑了几条（写操作走完闭环的占比，漏了就是审批链路没测到）。

刻意不做一个综合分：综合分只能排序，不能指路，而评测存在的意义是指路。
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from .scoring import CaseResult

__all__ = ["Metrics", "component_metrics"]


@dataclass(frozen=True, slots=True)
class Metrics:
    cases: int
    passed: int
    pass_rate: float
    #: 调用的工具里，期望工具占多少（低 = 多调了无关工具）
    tool_precision: float
    #: 期望工具里，实际调到了多少（低 = 少调/调错）
    tool_recall: float
    avg_tools: float
    avg_duration_ms: float
    #: 结束时仍停在中断上的案例数
    interrupted: int
    #: 代跑了审批恢复的案例数（approve + reject）
    approvals: int
    #: 同一条案例里重复调同一个工具的次数。工具精确率会把「多步」也算成不准
    #: （写下单本来就是查件 → 查供应商 → 建单三步），所以「打转」要单独看这一项。
    repeated_calls: int
    #: 调在「期望 ∪ 允许」之外的次数——这才是「乱调」
    waste_calls: int
    #: waste_calls / 全部调用
    waste_rate: float
    #: 结构化断言失败次数（一次案例可能挂多条）
    failed_checks: int
    errors: int

    def as_dict(self) -> dict[str, float | int]:
        return {
            "cases": self.cases,
            "passed": self.passed,
            "pass_rate": round(self.pass_rate, 3),
            "tool_precision": round(self.tool_precision, 3),
            "tool_recall": round(self.tool_recall, 3),
            "avg_tools": round(self.avg_tools, 2),
            "avg_duration_ms": round(self.avg_duration_ms, 1),
            "interrupted": self.interrupted,
            "approvals": self.approvals,
            "repeated_calls": self.repeated_calls,
            "waste_calls": self.waste_calls,
            "waste_rate": round(self.waste_rate, 3),
            "failed_checks": self.failed_checks,
            "errors": self.errors,
        }


def component_metrics(results: Sequence[CaseResult]) -> Metrics:
    """从逐条结果算组件指标。空集合返回全 0，不抛异常——报告要能出。"""
    total = len(results)
    if total == 0:
        return Metrics(
            cases=0,
            passed=0,
            pass_rate=0.0,
            tool_precision=0.0,
            tool_recall=0.0,
            avg_tools=0.0,
            avg_duration_ms=0.0,
            interrupted=0,
            approvals=0,
            repeated_calls=0,
            waste_calls=0,
            waste_rate=0.0,
            failed_checks=0,
            errors=0,
        )

    expected = called = hit = waste = 0
    for result in results:
        expected += len(result.expected)
        called += len(result.tools)
        hit += len(set(result.expected) & set(result.tools))
        waste += len(result.waste_tools)

    return Metrics(
        cases=total,
        passed=sum(1 for result in results if result.passed),
        pass_rate=sum(1 for result in results if result.passed) / total,
        tool_precision=hit / called if called else 0.0,
        tool_recall=hit / expected if expected else 1.0,
        avg_tools=called / total,
        avg_duration_ms=sum(result.duration_ms for result in results) / total,
        interrupted=sum(1 for result in results if result.interrupted),
        approvals=sum(1 for result in results if result.resumed),
        repeated_calls=sum(len(result.tools) - len(set(result.tools)) for result in results),
        waste_calls=waste,
        waste_rate=waste / called if called else 0.0,
        failed_checks=sum(len(result.failed_checks) for result in results),
        errors=sum(1 for result in results if result.error),
    )
