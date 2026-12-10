"""图表：让模型把数字交成一张图，而不是一堆句子。

为什么要在工具层做校验：模型生成的图表数据错得很安静——负数、NaN、30 个点、标签为空，
在文字里看不出来，画出来才知道。而这些错误到前端就成了「空白图表」或「坐标轴乱掉」，
用户只会觉得系统坏了。所以边界全部卡在后端，前端只画合法的数据。

为什么只做这几种：
- 柱状/条形/折线/面积覆盖采购场景里 95% 的诉求（按状态拆、按月走势、横向排名）；
- 饼/环要求「合计有意义」，所以只允许**少而整**的数据（2..12 项）——
  采购数据里常常是不同口径的数字凑在一起，画饼会误导；
- 没有堆叠/多序列：那需要「一个标签下多组值」的数据结构，模型给出的口径经常对不齐
  （少一列、顺序不同），画出来是错的但看着正常——比不画更糟。
"""

from __future__ import annotations

from typing import Any, Literal

from langchain_core.tools import BaseTool, tool
from pydantic import BaseModel, Field

from ..shared.envelope import ToolResult, serialize
from ..shared.errors import ParamError

__all__ = ["MAX_POINTS", "MAX_SLICES", "ChartSpec", "build_chart", "chart_tool"]

#: 一屏最多画多少根柱子/多少个点。再多标签必然重叠，图就不如表。
MAX_POINTS = 20

#: 饼/环最多切几块：再多人眼已经分不出面积。
MAX_SLICES = 12

#: 需要「合计有意义」的类型。
_SHARE_TYPES = frozenset({"pie", "donut"})

ChartType = Literal["bar", "hbar", "line", "area", "pie", "donut"]


class Point(BaseModel):
    label: str = Field(description="横轴标签，如「已审核」或「2026-05」")
    value: float = Field(description="数值，必须是非负有限数")


class ChartSpec(BaseModel):
    chart_type: ChartType = Field(
        description=(
            "bar 柱状 / hbar 条形（横向，适合排名）/ line 折线 / "
            "area 面积 / pie 饼 / donut 环"
        )
    )
    title: str = Field(description="图标题，一句话说清这张图画的是什么")
    points: list[Point] = Field(description=f"数据点，1..{MAX_POINTS} 个，按要展示的顺序")
    unit: str | None = Field(default=None, description="单位，如「元」「件」，可留空")


def build_chart(spec: ChartSpec) -> dict[str, Any]:
    """校验并整理成前端能直接画的结构。"""
    title = spec.title.strip()
    if not title:
        raise ParamError("图表必须有标题", hint="写成「按状态统计的采购金额」这样的一句话")

    if not spec.points:
        raise ParamError("图表没有数据点", hint="至少给一个数据点再画图")
    if spec.chart_type in _SHARE_TYPES and not 2 <= len(spec.points) <= MAX_SLICES:
        raise ParamError(
            f"饼/环图需要 2..{MAX_SLICES} 项数据（现在 {len(spec.points)} 项）",
            hint="项数多了改用 bar（柱状），比例不直观但能看清每一项",
        )
    if len(spec.points) > MAX_POINTS:
        raise ParamError(
            f"数据点太多（{len(spec.points)} 个）",
            hint=f"最多 {MAX_POINTS} 个；更多请先汇总或分页，否则标签会重叠",
        )

    points: list[dict[str, Any]] = []
    for index, point in enumerate(spec.points):
        label = point.label.strip()
        if not label:
            raise ParamError(f"第 {index + 1} 个数据点没有标签", hint="每个点都要有横轴标签")
        if point.value != point.value:  # NaN：任何比较都不成立，只能这样判断
            raise ParamError(f"「{label}」的值不是数字", hint="数字必须来自工具返回")
        if point.value < 0:
            raise ParamError(
                f"「{label}」的值是负数（{point.value}）",
                hint="采购金额/数量不应为负；如果是退货，请单独说明，不要画在同一张图里",
            )
        points.append({"label": label, "value": round(float(point.value), 2)})

    return {
        "kind": "chart",
        "chartType": spec.chart_type,
        "title": title,
        "unit": (spec.unit or "").strip() or None,
        "points": points,
    }


def chart_tool() -> BaseTool:
    """造一个 render_chart 工具（前端认 kind: "chart"）。"""

    @tool("render_chart", args_schema=ChartSpec)
    def render_chart(
        chart_type: ChartType,
        title: str,
        points: list[Point],
        unit: str | None = None,
    ) -> str:
        """把一组数字画成柱状/条形/折线/面积/饼/环图。

        用户要「看趋势 / 看分布 / 看占比」时用。

        数据必须来自工具返回，不要估算；点数控制在 20 个以内，多了先汇总。
        只需要给标签和数值，坐标轴、比例由前端算。
        """
        payload = build_chart(
            ChartSpec(chart_type=chart_type, title=title, points=points, unit=unit)
        )
        return serialize(ToolResult.success(payload))

    return render_chart
