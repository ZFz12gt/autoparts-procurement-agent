"""图表：数字不对的时候，错误要出在工具边界，不能画成一张错的图。"""

from __future__ import annotations

import asyncio
import json

import pytest

from autoparts.agent.artifacts import InMemoryArtifactStore
from autoparts.agent.charts import (
    MAX_POINTS,
    PNG_SCRIPT,
    ChartSpec,
    build_chart,
    chart_tool,
)
from autoparts.agent.sandbox import SandboxFile, SandboxResult
from autoparts.shared.errors import BusinessError, ParamError


def spec(**overrides: object) -> ChartSpec:
    base = {
        "chart_type": "bar",
        "title": "按状态统计的采购金额",
        "points": [{"label": "已审核", "value": 120.0}],
    }
    return ChartSpec(**{**base, **overrides})  # type: ignore[arg-type]


def tool_payload(**kwargs: object) -> dict[str, object]:
    # 工具是异步的（出 PNG 要在沙箱里 await），所以测试也走 ainvoke
    return json.loads(asyncio.run(chart_tool().ainvoke(kwargs)))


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


#: 一段「能跑」的最小 PNG：只验证字节出了容器，不验证画得好不好（那是 matplotlib 的事）。
_PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 32


def png_tool(
    store: InMemoryArtifactStore, result: SandboxResult
) -> tuple[object, list[tuple[str, str]]]:
    """把沙箱换成固定返回值：测出图这条链路的接线，不碰 docker。"""
    seen: list[tuple[str, str]] = []

    async def runner(script: str, data: str) -> SandboxResult:
        seen.append((script, data))
        return result

    return chart_tool(artifacts=store, png=runner), seen


def png_request(**overrides: object) -> dict[str, object]:
    base: dict[str, object] = {
        "chart_type": "bar",
        "title": "采购额",
        "points": [{"label": "已审核", "value": 1}],
        "format": "png",
    }
    return {**base, **overrides}


def test_png_writes_an_artifact_and_keeps_the_chart_payload() -> None:
    store = InMemoryArtifactStore()
    tool, _ = png_tool(
        store, SandboxResult(0, "chart.png", "", (SandboxFile("chart.png", _PNG),))
    )

    payload = json.loads(asyncio.run(tool.ainvoke(png_request())))  # type: ignore[attr-defined]
    data = payload["data"]

    # 出了图片也不能把前端画图要的字段丢掉：同一份数据既要能画，又要能下载
    assert data["chartType"] == "bar"
    assert data["points"] == [{"label": "已审核", "value": 1.0}]
    assert data["format"] == "png"
    assert data["image"]["mediaType"] == "image/png"
    assert data["image"]["size"] == len(_PNG)
    assert store.get(data["image"]["id"]).content == _PNG


def test_png_passes_data_as_json_not_as_code() -> None:
    """标签里带引号也不能被拼进脚本——那是注入点。"""
    store = InMemoryArtifactStore()
    tool, seen = png_tool(
        store, SandboxResult(0, "chart.png", "", (SandboxFile("chart.png", _PNG),))
    )
    hostile = 'a" ; import os; os.system("x") #'

    asyncio.run(
        tool.ainvoke(  # type: ignore[attr-defined]
            png_request(title=hostile, points=[{"label": hostile, "value": 1}])
        )
    )

    script, data = seen[0]
    assert script is PNG_SCRIPT
    assert hostile not in script
    assert json.loads(data)["points"][0]["label"] == hostile


def test_png_without_a_sandbox_fails_loudly() -> None:
    """静默降级成 json 更糟：模型以为出了图，用户只看到一张表。"""
    tool = chart_tool()  # 没给 png，等于服务端没开沙箱

    with pytest.raises(BusinessError):
        asyncio.run(tool.ainvoke(png_request()))


def test_png_reports_a_failed_sandbox_with_the_stderr() -> None:
    store = InMemoryArtifactStore()
    tool, _ = png_tool(store, SandboxResult(1, "", "ModuleNotFoundError: matplotlib"))

    with pytest.raises(BusinessError) as caught:
        asyncio.run(tool.ainvoke(png_request()))  # type: ignore[attr-defined]

    assert "matplotlib" in str(caught.value)


def test_png_without_the_expected_file_says_what_to_check() -> None:
    """脚本“成功”了却没产出文件，是最容易被当成成功的一种失败。"""
    store = InMemoryArtifactStore()
    tool, _ = png_tool(store, SandboxResult(0, "ok", ""))

    with pytest.raises(BusinessError) as caught:
        asyncio.run(tool.ainvoke(png_request()))  # type: ignore[attr-defined]

    assert "sandbox.Dockerfile" in caught.value.hint
