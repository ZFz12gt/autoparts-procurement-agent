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

import json
from collections.abc import Awaitable, Callable
from typing import Any, Literal

from langchain_core.tools import BaseTool, tool
from pydantic import BaseModel, Field

from ..shared.envelope import ToolResult, serialize
from ..shared.errors import BusinessError, ParamError
from .artifacts import ArtifactStore
from .sandbox import SandboxFile, SandboxResult

__all__ = [
    "MAX_POINTS",
    "MAX_SLICES",
    "PNG_SCRIPT",
    "ChartRequest",
    "ChartRunner",
    "ChartSpec",
    "build_chart",
    "chart_tool",
]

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


class ChartRequest(ChartSpec):
    """工具入参：比 ``ChartSpec`` 多一个 ``format``。

    不给 ``ChartSpec`` 加这个字段：``build_chart`` 是纯校验，不认识「怎么渲染」；
    把输出格式塞进领域模型，每加一种格式都要改校验函数。
    """

    format: Literal["json", "png"] = Field(
        default="json",
        description=(
            "json 交给前端画（快，默认）；png 在沙箱里渲染成图片（能下载、"
            "能贴进文档，但需要服务端配好带 matplotlib 的沙箱镜像）"
        ),
    )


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


#: 在沙箱里把同一份数据渲染成 PNG 的脚本。
#:
#: 几条刻意的写法：
#: - 数据走 ``argv[1]``（JSON），**不拼进代码**：模型给的标题和标签里可能有引号、
#:   换行、甚至代码片段，拼进字符串就是把注入点交给它；
#: - 输出固定写 ``/output/chart.png``：只有这个目录被挂成可写（根文件系统只读）；
#: - 只用 Agg 后端：容器里没有 X server，用默认后端会直接报错。
PNG_SCRIPT = '''\
import json
import sys

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402

spec = json.loads(sys.argv[1])
labels = [point["label"] for point in spec["points"]]
values = [point["value"] for point in spec["points"]]
kind = spec["chartType"]
unit = spec.get("unit") or ""

fig, ax = plt.subplots(figsize=(7.5, 4), dpi=120)
if kind in ("pie", "donut"):
    ax.pie(values, labels=labels, autopct="%1.1f%%", startangle=90)
    if kind == "donut":
        ax.add_artist(plt.Circle((0, 0), 0.55, color="white"))
    ax.axis("equal")
else:
    if kind == "hbar":
        ax.barh(labels, values)
        ax.invert_yaxis()
        if unit:
            ax.set_xlabel(unit)
    else:
        if kind == "bar":
            ax.bar(labels, values)
        else:
            ax.plot(labels, values, marker="o")
            if kind == "area":
                ax.fill_between(range(len(values)), values, alpha=0.3)
        ax.grid(axis="y", linestyle="--", alpha=0.4)
        if max(len(label) for label in labels) > 6:
            plt.setp(ax.get_xticklabels(), rotation=30, ha="right")
        if unit:
            ax.set_ylabel(unit)
    for side in ("top", "right"):
        ax.spines[side].set_visible(False)

ax.set_title(spec["title"])
fig.tight_layout()
fig.savefig("/output/chart.png", bbox_inches="tight")
print("chart.png")
'''

#: 出图执行器：(脚本, JSON 数据) → 沙箱结果。装配层给的是带 collect 的一次性容器。
ChartRunner = Callable[[str, str], Awaitable[SandboxResult]]


def chart_tool(
    artifacts: ArtifactStore | None = None,
    png: ChartRunner | None = None,
) -> BaseTool:
    """造一个 render_chart 工具。

    - ``format="json"``（默认）：交给前端画，不用沙箱，任何部署都可用；
    - ``format="png"``：在沙箱里渲染成图片存进产物库。需要 ``artifacts`` 与 ``png``
      两样都给，否则报错而**不是静默降级成 json**——模型以为出了图、用户却只看到
      一张表，这种“成功”比报错难查得多。
    """

    @tool("render_chart", args_schema=ChartRequest)
    async def render_chart(
        chart_type: ChartType,
        title: str,
        points: list[Point],
        unit: str | None = None,
        format: Literal["json", "png"] = "json",
    ) -> str:
        """把一组数字画成柱状/条形/折线/面积/饼/环图。

        用户要「看趋势 / 看分布 / 看占比」时用。

        数据必须来自工具返回，不要估算；点数控制在 20 个以内，多了先汇总。
        只需要给标签和数值，坐标轴、比例自动生成。
        用户要图片文件、或要把图贴进报告时，用 format="png"。
        """
        spec = ChartRequest(
            chart_type=chart_type, title=title, points=points, unit=unit, format=format
        )
        payload = build_chart(spec)
        if format == "json":
            return serialize(ToolResult.success(payload))
        return serialize(ToolResult.success(await _render_png(spec, payload, artifacts, png)))

    return render_chart


async def _render_png(
    spec: ChartRequest,
    payload: dict[str, Any],
    artifacts: ArtifactStore | None,
    png: ChartRunner | None,
) -> dict[str, Any]:
    """跑出图脚本，把 PNG 存进产物库，返回带下载地址的载荷。"""
    if artifacts is None or png is None:
        raise BusinessError(
            "服务端没有开启图片出图",
            hint=(
                "想看数据用 format=\"json\"（前端会画）；"
                "要图片文件需要运维开启沙箱并指向带 matplotlib 的镜像"
            ),
        )
    result = await png(PNG_SCRIPT, json.dumps(payload, ensure_ascii=False))
    image = _only(result, "chart.png")
    if image is None:
        detail = (result.stderr or result.stdout).strip()[:400] or "（没有任何输出）"
        hint = "检查沙箱镜像里有没有 matplotlib；构建方式见 config/sandbox.Dockerfile"
        raise BusinessError(f"出图失败（退出码 {result.exit_code}）：{detail}", hint=hint)

    artifact = artifacts.put(
        f"{_safe_name(spec.title)}.png", "image/png", image.content
    )
    return {**payload, "format": "png", "image": artifact.to_payload()}


def _only(result: SandboxResult, filename: str) -> SandboxFile | None:
    """从收集回来的文件里挑出要的那一个。不取第一个：文件顺序不保证有意义。"""
    for item in result.files:
        if item.name == filename:
            return item
    return None


def _safe_name(title: str) -> str:
    """把标题变成安全的文件名。文件名不可控就是另一个路径穿越点。"""
    cleaned = "".join(ch for ch in title if ch.isalnum() or ch in "-_")
    return cleaned[:40] or "chart"
