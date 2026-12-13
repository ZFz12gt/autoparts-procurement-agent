"""把结果渲染成 Markdown 报告。

报告是给人看的，所以顺序按「先结论、再细节」：通过率 → 组件指标 → 逐条结果 → 未通过清单。
不放聚合图表：7 条案例画饼图只会让人觉得在凑页数。

断言列故意排在工具与关键词之间：一条案例红在哪一格，要能一眼看出来。
"""

from __future__ import annotations

from collections.abc import Sequence

from .metrics import component_metrics
from .scoring import CaseResult

MODE_NOTE = {
    "dry-run": "dry-run：用脚本化模型重放期望调用，验证评测管线本身，不代表模型质量。",
    "live": "live：真实模型跑出来的结果。",
}

VERDICT = {
    "approve": "✅ 审批通过后落库",
    "reject": "✅ 审批拒绝后未落库",
}


def _verdict(item: CaseResult) -> str:
    if item.error:
        return "❌ " + item.error
    if item.passed:
        if item.resumed:
            return VERDICT.get(item.resumed, f"✅ 已恢复（{item.resumed}）")
        return "✅ 中断待审批" if item.interrupted else "✅"
    misses = [*(f"缺工具 {name}" for name in item.missing_tools)]
    misses += [f"缺关键词 {name}" for name in item.missing_terms]
    misses += [f"断言 {check}" for check in item.failed_checks]
    return "❌ " + "；".join(misses or ["未达标"])


def render(results: Sequence[CaseResult], *, mode: str = "dry-run") -> str:
    metrics = component_metrics(results)
    lines = [
        "# 业务评测报告",
        "",
        f"> {MODE_NOTE.get(mode, mode)}",
        "",
        f"- 通过：{metrics.passed}/{metrics.cases}（{metrics.pass_rate:.0%}）",
        f"- 平均耗时：{metrics.avg_duration_ms:.0f} ms",
        f"- 工具精确率 {metrics.tool_precision:.0%} / 召回率 {metrics.tool_recall:.0%}"
        f"（平均每例调 {metrics.avg_tools:.1f} 个）",
        f"- 审批闭环：代跑 {metrics.approvals} 条，仍停在中途 {metrics.interrupted} 条",
        f"- 重复调用（同一条里同一个工具调多次）：{metrics.repeated_calls} 次",
        f"- 乱调（期望与允许之外的调用）：{metrics.waste_calls} 次"
        f"（占全部调用 {metrics.waste_rate:.0%}）",
        f"- 结构化断言：失败 {metrics.failed_checks} 项",
        "",
        "| 案例 | 工具 | 关键词 | 断言 | 耗时 | 结果 |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    for item in results:
        lines.append(
            "| {case} | {tools} | {terms} | {checks} | {ms} ms | {verdict} |".format(
                case=item.case_id,
                tools=(
                    ("✅" if item.tool_ok else "缺 " + "、".join(item.missing_tools))
                    + (f"（乱调 {len(item.waste_tools)}）" if item.waste_tools else "")
                ),
                terms="✅" if item.terms_ok else "缺 " + "、".join(item.missing_terms),
                checks=(
                    "—"
                    if not item.checks_declared
                    else "✅"
                    if item.checks_ok
                    else f"❌ {len(item.failed_checks)}"
                ),
                ms=item.duration_ms,
                verdict=_verdict(item),
            )
        )

    failed = [item for item in results if not item.passed]
    if failed:
        lines.extend(["", "## 未通过的案例", ""])
        for item in failed:
            lines.append(f"### {item.case_id}")
            lines.append(f"- 提问：{item.question}")
            lines.append(f"- 实际工具：{'、'.join(item.tools) or '（没有调工具）'}")
            if item.failed_checks:
                lines.append("- 断言未通过：")
                lines.extend(f"  - {check}" for check in item.failed_checks)
            lines.append(f"- 回答：{item.answer[:200] or '（空）'}")
    return "\n".join(lines) + "\n"
