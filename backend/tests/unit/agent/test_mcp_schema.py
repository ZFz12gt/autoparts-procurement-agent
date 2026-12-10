"""JSON Schema → pydantic 的转换测试。

这一层的失败方式很隐蔽：转换退化成 ``dict[str, Any]`` 时工具照样能调，只是模型看不到
嵌套字段的说明，开始猜字段名，最后被 MCP 端拒掉——而且那次拒绝不经过我们的信封。
所以每个分支都单独钉一遍。
"""

from __future__ import annotations

from typing import Any

import pytest
from pydantic import ValidationError

from autoparts.agent.mcp_schema import args_model_from_schema

SIMPLE: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "id": {"type": "integer", "description": "零部件 ID"},
        "ratio": {"type": "number"},
        "flag": {"type": "boolean"},
        "name": {"type": "string", "description": "品名"},
    },
    "required": ["id", "name"],
}


def test_name_is_derived_from_tool_name() -> None:
    model = args_model_from_schema("part_query", SIMPLE)

    assert model.__name__ == "PartQueryArgs"


def test_required_and_optional_fields() -> None:
    model = args_model_from_schema("part_query", SIMPLE)

    assert model.model_fields["id"].is_required()
    assert model.model_fields["name"].is_required()
    assert not model.model_fields["flag"].is_required()
    assert model.model_fields["flag"].default is None


def test_descriptions_are_carried_over() -> None:
    model = args_model_from_schema("part_query", SIMPLE)

    assert model.model_fields["id"].description == "零部件 ID"


def test_scalar_types_are_mapped() -> None:
    instance = args_model_from_schema("t", SIMPLE)(id=1, name="x", ratio=0.5, flag=True)

    assert (instance.id, instance.ratio, instance.flag) == (1, 0.5, True)


def test_unknown_fields_are_forbidden() -> None:
    model = args_model_from_schema("t", SIMPLE)

    with pytest.raises(ValidationError):
        model(id=1, name="x", 偷偷加的字段=1)


def test_wrong_type_is_rejected_before_the_call() -> None:
    model = args_model_from_schema("t", SIMPLE)

    with pytest.raises(ValidationError):
        model(id="不是数字", name="x")


def test_array_of_scalars() -> None:
    schema = {
        "type": "object",
        "properties": {"models": {"type": "array", "items": {"type": "string"}}},
        "required": ["models"],
    }
    instance = args_model_from_schema("t", schema)(models=["速腾", "A3"])

    assert instance.models == ["速腾", "A3"]


def test_array_of_objects_becomes_nested_model() -> None:
    """order_create 的明细就是这种结构：摊平成 dict 会让模型开始猜字段名。"""
    schema = {
        "type": "object",
        "properties": {
            "lines": {
                "type": "array",
                "items": {
                    "type": "object",
                    "additionalProperties": False,
                    "properties": {
                        "part_id": {"type": "integer", "description": "零部件 ID"},
                        "quantity": {"type": "integer"},
                    },
                    "required": ["part_id", "quantity"],
                },
            }
        },
        "required": ["lines"],
    }
    model = args_model_from_schema("order_create", schema)
    instance = model(lines=[{"part_id": 1, "quantity": 2}])

    assert instance.lines[0].part_id == 1
    with pytest.raises(ValidationError):
        model(lines=[{"part_id": 1, "quantity": 2, "多余": 1}])


def test_nullable_field_via_any_of() -> None:
    schema = {
        "type": "object",
        "properties": {"start": {"anyOf": [{"type": "string"}, {"type": "null"}]}},
    }
    model = args_model_from_schema("t", schema)

    assert model().start is None
    assert model(start="2026-01-01").start == "2026-01-01"


def test_multi_branch_union_falls_back_to_any() -> None:
    """「字符串或数字」这种 schema 通常是没设计好；放开交给 MCP 端校验，不猜。"""
    schema = {
        "type": "object",
        "properties": {"value": {"anyOf": [{"type": "string"}, {"type": "integer"}]}},
    }
    model = args_model_from_schema("t", schema)

    assert model(value=1).value == 1
    assert model(value="一").value == "一"


def test_unknown_type_falls_back_to_any() -> None:
    schema = {"type": "object", "properties": {"value": {"type": "mystery"}}}

    assert args_model_from_schema("t", schema)(value=object) is not None


def test_object_without_properties_is_a_free_dict() -> None:
    schema = {"type": "object", "properties": {"extra": {"type": "object"}}}

    assert args_model_from_schema("t", schema)(extra={"a": 1}).extra == {"a": 1}


def test_empty_schema_yields_empty_model() -> None:
    model = args_model_from_schema("server_info", {"type": "object", "properties": {}})

    assert model().model_dump() == {}
