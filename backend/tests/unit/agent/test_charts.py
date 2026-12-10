"""图表：数字不对的时候，错误要出在工具边界，不能画成一张错的图。"""

from __future__ import annotations

import json

import pytest

from autoparts.agent.charts import MAX_POINTS, ChartSpec, build_chart, chart_tool
from autoparts.shared.errors import ParamError


def spec(**overrides: object) -> ChartSpec:
    base = {
        "chart_type": "bar",
        "title": "按状态统计的采购金额",
        "points": [{"label": "已审核", "value": 120.0}],
    }
    return ChartSpec(**{**base, **overrides})  # type: ignore[arg-type]


def tool_payload(**kwargs: object) -> dict[str, object]:
    return json.loads(chart_tool().invoke(kwargs))


def test_builds_a_bar_chart() -> None:
    payload = build_chart(spec())

    assert payload["kind"] == "chart"
    assert payload["chartType"] == "bar"
    assert payload["points"] == [{"label": "已审核", "value": 120.0}]
    assert payload["unit"] is None


def test_values_are_rounded_to_cents() -> None:
    payload = build_chart(spec(points=[{"label": "a", "value": 1.23456}]))

    assert payload["points"][0]["value"] == 1.23


def test_negative_value_is_rejected() -> None:
    """负数画进采购金额图必然误导，宁可让它报错。"""
    with pytest.raises(ParamError) as excinfo:
        build_chart(spec(points=[{"label": "a", "value": -1.0}]))

    assert "退货" in str(excinfo.value.to_dict()["hint"])


def test_nan_is_rejected() -> None:
    with pytest.raises(ParamError):
        build_chart(spec(points=[{"label": "a", "value": float("nan")}]))


def test_empty_label_is_rejected() -> None:
    with pytest.raises(ParamError) as excinfo:
        build_chart(spec(points=[{"label": "  ", "value": 1.0}]))

    assert "横轴标签" in str(excinfo.value.to_dict()["hint"])


def test_too_many_points_is_rejected() -> None:
    points = [{"label": str(index), "value": 1.0} for index in range(MAX_POINTS + 1)]

    with pytest.raises(ParamError) as excinfo:
        build_chart(spec(points=points))

    assert str(MAX_POINTS) in str(excinfo.value.to_dict()["hint"])


def test_missing_title_is_rejected() -> None:
    with pytest.raises(ParamError):
        build_chart(spec(title="   "))


def test_pie_needs_at_least_two_slices() -> None:
    """占比图只有一块等于「100%」——没有信息量，还会让人以为图坏了。"""
    with pytest.raises(ParamError) as excinfo:
        build_chart(spec(chart_type="pie"))

    assert "bar" in str(excinfo.value.to_dict()["hint"])


def test_donut_accepts_two_slices() -> None:
    payload = build_chart(
        spec(
            chart_type="donut",
            points=[{"label": "a", "value": 3.0}, {"label": "b", "value": 1.0}],
        )
    )

    assert payload["chartType"] == "donut"
    assert len(payload["points"]) == 2


def test_tool_returns_an_envelope() -> None:
    payload = tool_payload(
        chart_type="hbar",
        title="采购额排名",
        points=[{"label": "刹车片", "value": 5200}, {"label": "滤芯", "value": 1800}],
        unit="元",
    )

    assert payload["ok"] is True
    assert payload["data"]["chartType"] == "hbar"
    assert payload["data"]["unit"] == "元"
