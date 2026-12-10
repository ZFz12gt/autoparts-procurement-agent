"""图表工具：校验比画图重要。

模型给的数据错得很安静——负数、NaN、30 个点、空标签，在文字里看不出来，画出来
才知道。所以边界全卡在后端，前端只负责画合法数据。
"""

from __future__ import annotations

import json
import math

import pytest
from pydantic import ValidationError

from autoparts.agent.charts import MAX_POINTS, ChartSpec, Point, build_chart, chart_tool
from autoparts.agent.harness.forms import interaction_tools
from autoparts.shared.errors import ParamError


def spec(**overrides: object) -> ChartSpec:
    base: dict[str, object] = {
        "chart_type": "bar",
        "title": "按状态统计的采购金额",
        "points": [Point(label="已审核", value=1200), Point(label="已完成", value=919)],
    }
    return ChartSpec(**{**base, **overrides})  # type: ignore[arg-type]


def test_valid_chart_is_normalized() -> None:
    chart = build_chart(spec(unit="元"))

    assert chart["kind"] == "chart"
    assert chart["chartType"] == "bar"
    assert chart["unit"] == "元"
    assert [point["value"] for point in chart["points"]] == [1200.0, 919.0]


def test_values_are_rounded_to_cents() -> None:
    """金额保留两位：图上不显示，但提示词/回答里会引用这个数。"""
    chart = build_chart(spec(points=[Point(label="a", value=12.3456)]))

    assert chart["points"][0]["value"] == 12.35


def test_unit_can_be_empty() -> None:
    assert build_chart(spec(unit="  "))["unit"] is None
    assert build_chart(spec(unit=None))["unit"] is None


def test_title_is_required() -> None:
    with pytest.raises(ParamError) as excinfo:
        build_chart(spec(title="   "))

    assert "标题" in excinfo.value.message


def test_empty_points_are_rejected() -> None:
    with pytest.raises(ParamError) as excinfo:
        build_chart(spec(points=[]))

    assert "没有数据点" in excinfo.value.message


def test_too_many_points_are_rejected_with_the_limit() -> None:
    points = [Point(label=f"m{index}", value=index) for index in range(MAX_POINTS + 1)]

    with pytest.raises(ParamError) as excinfo:
        build_chart(spec(points=points))

    assert str(MAX_POINTS) in str(excinfo.value.to_dict()["hint"])


def test_point_limit_itself_is_allowed() -> None:
    points = [Point(label=f"m{index}", value=index) for index in range(MAX_POINTS)]

    assert len(build_chart(spec(points=points))["points"]) == MAX_POINTS


def test_blank_label_is_rejected() -> None:
    with pytest.raises(ParamError) as excinfo:
        build_chart(spec(points=[Point(label="  ", value=1)]))

    assert "没有标签" in excinfo.value.message


def test_nan_is_rejected() -> None:
    """NaN 会画出一条看不见的线，用户以为数据是 0。"""
    with pytest.raises(ParamError):
        build_chart(spec(points=[Point(label="a", value=math.nan)]))


def test_negative_value_is_rejected_with_a_reason() -> None:
    with pytest.raises(ParamError) as excinfo:
        build_chart(spec(points=[Point(label="退货", value=-100)]))

    assert "负数" in excinfo.value.message
    assert "退货" in str(excinfo.value.to_dict()["hint"])


def test_unknown_chart_type_cannot_be_constructed() -> None:
    with pytest.raises(ValidationError):
        ChartSpec(chart_type="pie", title="x", points=[Point(label="a", value=1)])  # type: ignore[arg-type]


def test_tool_returns_an_envelope_with_the_chart() -> None:
    tool = chart_tool()

    raw = tool.invoke(
        {
            "chart_type": "line",
            "title": "月度走势",
            "points": [{"label": "2026-05", "value": 3}, {"label": "2026-06", "value": 5}],
        }
    )
    payload = json.loads(raw)

    assert payload["ok"] is True
    assert payload["data"]["chartType"] == "line"
    assert len(payload["data"]["points"]) == 2


def test_tool_rejects_empty_points_with_a_hint() -> None:
    """空列表能通过 schema（结构合法），但要过业务校验——错误信息的措辞在这层统一。"""
    tool = chart_tool()

    with pytest.raises(ParamError) as excinfo:
        tool.invoke({"chart_type": "bar", "title": "x", "points": []})

    assert excinfo.value.to_dict()["hint"]


def test_tool_description_scopes_its_use() -> None:
    description = chart_tool().description or ""

    assert "必须来自工具返回" in description


def test_chart_is_part_of_interaction_tools() -> None:
    """图表不碰 ERP：MCP 挂了也要能画（画的是已经查出来的数字）。"""
    assert "render_chart" in {tool.name for tool in interaction_tools()}
