"""把结果渲染成 Markdown 报告。

报告是给人看的，所以顺序按「先结论、再细节」：通过率 → 组件指标 → 逐条结果 → 未通过清单。
不放聚合图表：7 条案例画饼图只会让人觉得在凑页数。
"""

from __future__ import annotations

from collections.abc import Sequence

from .metrics import component_metrics
from .scoring import CaseResult

MODE_NOTE = {
    "dry-run": "dry-run：用脚本化模型重放期望调用，验证评测管线本身，不代表模型质量。",
    "live": "live：真实模型跑出来的结果。",
}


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
        "",
        "| 案例 | 工具命中 | 关键词 | 耗时 | 结果 |",
        "| --- | --- | --- | --- | --- |",
    ]
    for item in results:
        lines.append(
            "| {case} | {tools} | {terms} | {ms} ms | {verdict} |".format(
                case=item.case_id,
                tools="✅" if item.tool_ok else "缺 " + "、".join(item.missing_tools),
                terms="✅" if item.terms_ok else "缺 " + "、".join(item.missing_terms),
                ms=item.duration_ms,
                verdict=(
                    "✅ 中断待审批"
                    if item.passed and item.interrupted
                    else "✅"
                    if item.passed
                    else "❌ " + (item.error or "未达标")
                ),
            )
        )

    failed = [item for item in results if not item.passed]
    if failed:
        lines.extend(["", "## 未通过的案例", ""])
        for item in failed:
            lines.append(f"### {item.case_id}")
            lines.append(f"- 提问：{item.question}")
            lines.append(f"- 实际工具：{'、'.join(item.tools) or '（没有调工具）'}")
            lines.append(f"- 回答：{item.answer[:200] or '（空）'}")
    return "\n".join(lines) + "\n"
