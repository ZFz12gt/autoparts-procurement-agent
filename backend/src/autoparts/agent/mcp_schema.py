"""把 MCP 工具的 JSON Schema 转成 pydantic 模型。

LangChain 的工具调用需要 ``args_schema``；MCP 只给我们 JSON Schema。这层转换如果
放在「能用就行」的水平（一律 ``dict[str, Any]``），代价是模型看不到嵌套字段的说明：
``order_create`` 的明细会变成一个裸 object，它就开始猜字段名，然后被 MCP 端的校验
拒掉——而且那次拒绝是协议层错误，不经过我们的信封。

所以这里按 JSON Schema 递归生成模型：object → 模型、array → list[元素]、``X | null``
→ Optional。只支持 JSON Schema 的常用子集——需要我们主动收窄，而不是遇到不认识的
关键字就静默降级成 Any（那等于把「不认识」变成「随便传」）。
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field, create_model

__all__ = ["args_model_from_schema"]

_JSON_TYPES: dict[str, type] = {
    "string": str,
    "integer": int,
    "number": float,
    "boolean": bool,
}

#: 模型名里不能出现的字符（pydantic 对模型类名有要求）
_NAME_SAFE = str.maketrans({"-": "_", " ": "_"})


def args_model_from_schema(tool_name: str, schema: dict[str, Any]) -> type[BaseModel]:
    """按工具的 input schema 生成入参模型。"""
    return _model_for(f"{_model_name(tool_name)}Args", schema)


def _model_name(tool_name: str) -> str:
    parts = [part for part in tool_name.translate(_NAME_SAFE).split("_") if part]
    return "".join(part.capitalize() for part in parts) or "Tool"


def _model_for(model_name: str, schema: dict[str, Any]) -> type[BaseModel]:
    properties: dict[str, Any] = schema.get("properties") or {}
    required: set[str] = set(schema.get("required") or ())

    fields: dict[str, Any] = {}
    for prop_name, prop_schema in properties.items():
        annotation = _annotation(f"{model_name}{prop_name.capitalize()}", prop_schema)
        description = prop_schema.get("description", "")
        if prop_name in required:
            fields[prop_name] = (annotation, Field(..., description=description))
        else:
            default = prop_schema.get("default")
            fields[prop_name] = (annotation, Field(default, description=description))

    return create_model(
        model_name,
        __config__=ConfigDict(extra="forbid"),
        **fields,
    )


def _annotation(model_name: str, schema: dict[str, Any]) -> Any:
    """JSON Schema → Python 类型注解。"""
    if "anyOf" in schema:
        return _optional_annotation(model_name, schema["anyOf"])
    raw_type = schema.get("type") or ""
    if raw_type == "array":
        item = _annotation(f"{model_name}Item", schema.get("items") or {})
        return list[item]  # type: ignore[valid-type]
    if raw_type == "object":
        if schema.get("properties"):
            return _model_for(model_name, schema)
        return dict[str, Any]
    return _JSON_TYPES.get(str(raw_type), Any)


def _optional_annotation(model_name: str, options: list[dict[str, Any]]) -> Any:
    """``anyOf`` 只支持「一个具体类型 + null」，其余情况收敛成 Any。

    多分支联合（字符串或数字）在工具参数里通常是 schema 没设计好，
    与其猜，不如放开让 MCP 端校验。
    """
    non_null = [option for option in options if option.get("type") != "null"]
    if len(non_null) != 1 or len(non_null) == len(options):
        return Any
    return _annotation(model_name, non_null[0]) | None
