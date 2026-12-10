"""补全表单工具的单测。

规则很窄但必须硬：字段名不合法、enum 没选项、问太多字段——这些如果放行，
前端要么渲染出空白控件，要么弹出一份问卷把用户吓跑。
"""

from __future__ import annotations

import json
from typing import Any

import pytest

from autoparts.agent.harness.forms import (
    MAX_FIELDS,
    FieldSpec,
    build_form,
    form_tool,
    interaction_tools,
    parse_fields,
)
from autoparts.shared.errors import ParamError


def spec(**overrides: Any) -> FieldSpec:
    base: dict[str, Any] = {"name": "quantity", "label": "数量", "kind": "number"}
    return FieldSpec(**{**base, **overrides})


def test_minimal_form_is_accepted() -> None:
    form = build_form("下单还缺数量", [spec()])

    assert form["kind"] == "form"
    assert form["reason"] == "下单还缺数量"
    assert form["fields"][0]["name"] == "quantity"
    assert form["fields"][0]["required"] is True


def test_field_order_is_kept() -> None:
    """先问最关键的：顺序是模型有意排的，不能被悄悄排序。"""
    fields = [
        spec(name="supplier_id", label="供应商", kind="text"),
        spec(name="quantity", label="数量"),
    ]

    form = build_form("缺两个字段", fields)

    assert [item["name"] for item in form["fields"]] == ["supplier_id", "quantity"]


def test_enum_field_keeps_its_options() -> None:
    form = build_form(
        "请选择付款方式",
        [spec(name="payment", label="付款方式", kind="enum", options=["现结", "月结"])],
    )

    assert form["fields"][0]["options"] == ["现结", "月结"]


@pytest.mark.parametrize(
    ("fields", "expected"),
    [
        ([], "至少要有一个字段"),
        ([spec(name="Qty")], "snake_case"),
        ([spec(name="2qty")], "snake_case"),
        ([spec(name="quantity"), spec(name="quantity")], "重复"),
        ([spec(label="  ")], "label 不能为空"),
        ([spec(kind="enum", options=["只有一个"])], "两个选项"),
        ([spec(kind="text", options=["多余"])], "只能用于 kind=enum"),
        ([spec(name=f"f{index}") for index in range(MAX_FIELDS + 1)], "最多问"),
    ],
)
def test_invalid_definitions_are_rejected(fields: list[FieldSpec], expected: str) -> None:
    with pytest.raises(ParamError) as excinfo:
        parse_fields(fields)

    # 具体问题在 hint 里：message 是给人看的一句话，hint 才是「哪里错了」
    assert expected in str(excinfo.value.to_dict()["hint"])


def test_all_problems_are_reported_at_once() -> None:
    """一次报全：让模型改一轮就够，不要逼它来回五次。"""
    with pytest.raises(ParamError) as excinfo:
        parse_fields([spec(name="Bad"), spec(name="2bad")])

    hint = excinfo.value.to_dict()["hint"]
    assert hint.count("name") >= 2


def test_reason_is_required() -> None:
    """问用户话总得有个理由：没理由的表单会被当成系统 bug。"""
    with pytest.raises(ParamError):
        build_form("   ", [spec()])


def test_tool_returns_an_envelope_with_the_form() -> None:
    tool = form_tool()

    raw = tool.invoke(
        {
            "reason": "下单缺数量",
            "fields": [{"name": "quantity", "label": "数量", "kind": "number"}],
        }
    )
    payload = json.loads(raw)

    assert payload["ok"] is True
    assert payload["data"]["kind"] == "form"
    assert payload["data"]["fields"][0]["label"] == "数量"


def test_tool_rejects_a_bad_definition_with_a_hint() -> None:
    tool = form_tool()

    with pytest.raises(ParamError) as excinfo:
        tool.invoke({"reason": "缺字段", "fields": [{"name": "Bad", "label": "x"}]})

    # 具体原因在 hint 里，模型照着它改一次就能过
    assert "snake_case" in str(excinfo.value.to_dict()["hint"])


def test_tool_description_discourages_guessing() -> None:
    """提示词层面的防线：工具描述必须明说「不要猜」。"""
    description = form_tool().description

    assert "不要猜" in description


def test_interaction_tools_do_not_need_the_erp() -> None:
    """MCP 挂了也要能问用户要字段——所以这些工具是本进程自带的。"""
    tools = interaction_tools()

    assert [tool.name for tool in tools] == ["ask_missing_fields", "render_chart"]


def test_tool_is_not_on_the_approval_list() -> None:
    """问字段不产生副作用，不该弹审批。"""
    from autoparts.agent.harness.approval import is_write_tool

    assert is_write_tool("ask_missing_fields") is False
