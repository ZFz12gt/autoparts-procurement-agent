"""缺字段补全：把「你少给了什么」变成一张表单。

模型最容易犯的错不是答错，而是**猜**。用户说「给刹车片下单」，模型就开始编数量、编供应商、
编单价——一路编到写操作，最后审批人看到一张全是错的单子。

所以在写操作之前加一道：模型发现关键字段缺失时必须调这个工具，交回一张表单，
前端渲染成输入框。数据从哪来的问题随之消失——是用户填的。

工具只负责**描述**要什么，不负责收集：收集是前端的事，把交互塞进工具返回值里，
等于让 MCP 层知道前端长什么样。返回值是一段结构化 JSON，前端认 ``kind: "form"``。
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from typing import Any, Literal

from langchain_core.tools import BaseTool, tool
from pydantic import BaseModel, Field

from ...shared.envelope import ToolResult, serialize
from ...shared.errors import ParamError
from ..artifacts import ArtifactStore
from ..charts import ChartRunner, chart_tool
from .order_info import order_info_tool

__all__ = ["FieldSpec", "build_form", "form_tool", "interaction_tools", "parse_fields"]

#: 字段名要能直接当表单 name 用：小写字母开头，只含小写字母/数字/下划线。
_NAME = re.compile(r"^[a-z][a-z0-9_]{0,31}$")

#: 一张表单最多问几个字段。超过这个数，用户看到的是一份问卷，不是一次对话。
MAX_FIELDS = 6

#: ``kind=enum`` 最多给几个选项。下拉框里塞 56 个「品牌+车型+价格」的长串，
#: 既选不动（每项都要拉到底），也会把工具返回撑过展示预算。
#: 候选真的很多时，正确做法是改用 text 控件 + 在 hint 里给例子（让用户输编码）。
MAX_OPTIONS = 12

_FIELD_KINDS = ("text", "number", "date", "enum")


class FieldSpec(BaseModel):
    """一个待补字段。校验在这里做，工具函数就只剩拼装。"""

    name: str = Field(description="字段名，如 quantity")
    label: str = Field(description="给用户看的标题，如「数量」")
    kind: Literal["text", "number", "date", "enum"] = Field(
        default="text", description="控件类型：文本框/数字/日期/下拉"
    )
    required: bool = Field(default=True, description="是否必填")
    options: list[str] = Field(default_factory=list, description="kind=enum 时的可选项")
    example: str | None = Field(default=None, description="示例值，帮助用户理解格式")
    hint: str | None = Field(default=None, description="为什么需要它")

    def to_payload(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "label": self.label,
            "kind": self.kind,
            "required": self.required,
            "options": list(self.options),
            "example": self.example,
            "hint": self.hint,
        }


def parse_fields(fields: Sequence[FieldSpec]) -> list[FieldSpec]:
    """校验字段列表。一次报全所有问题——让模型改一轮就够了。"""
    problems: list[str] = []
    if not fields:
        problems.append("至少要有一个字段")
    if len(fields) > MAX_FIELDS:
        problems.append(f"一次最多问 {MAX_FIELDS} 个字段（现在是 {len(fields)} 个）")

    seen: set[str] = set()
    for index, spec in enumerate(fields):
        where = f"fields[{index}]"
        if not _NAME.match(spec.name):
            problems.append(f"{where}.name 必须是 snake_case（收到 {spec.name!r}）")
        if spec.name in seen:
            problems.append(f"{where}.name 重复：{spec.name}")
        seen.add(spec.name)
        if not spec.label.strip():
            problems.append(f"{where}.label 不能为空")
        if spec.kind == "enum" and len([item for item in spec.options if item.strip()]) < 2:
            problems.append(f"{where}.options 在 kind=enum 时至少要有两个选项")
        if spec.kind == "enum" and len(spec.options) > MAX_OPTIONS:
            problems.append(
                f"{where}.options 最多 {MAX_OPTIONS} 项（现在是 {len(spec.options)} 项）；"
                "候选更多时改用 kind=text，把几个例子写进 hint 让用户输名称或编码"
            )
        if spec.kind != "enum" and spec.options:
            problems.append(f"{where}.options 只能用于 kind=enum")

    if problems:
        raise ParamError(
            "补全表单的定义不合法",
            hint="；".join(problems),
        )
    return list(fields)


def build_form(reason: str, fields: Sequence[FieldSpec]) -> dict[str, Any]:
    """拼成给前端的数据。字段顺序即提问顺序：先问最关键的。"""
    if not reason.strip():
        raise ParamError("必须说明为什么要补字段", hint="写成一句人话，如「下单还缺数量和供应商」")
    checked = parse_fields(fields)
    return {
        "kind": "form",
        "reason": reason.strip(),
        "fields": [spec.to_payload() for spec in checked],
    }


def interaction_tools(
    *,
    artifacts: ArtifactStore | None = None,
    png: ChartRunner | None = None,
) -> list[BaseTool]:
    """本进程自带的交互工具（不走 MCP）。

    它们不碰 ERP，只负责和用户来回：表单、订单补字段、图表。放在 agent 侧而不是
    MCP 侧，是因为它们描述的是**界面**要什么，而 MCP 工具描述的是**数据**有什么。

    注意 ``request_order_info`` 会中断（等用户回答才继续），所以它只能挂在有
    checkpointer 的图上——生产路径与测试路径都满足这一点。

    ``png`` 给了才支持 ``render_chart(format="png")``：出图要 Sandbox 在那里，
    而这个模块不该知道沙箱是怎么装配的。
    """
    return [
        form_tool(),
        order_info_tool(),
        chart_tool(artifacts=artifacts, png=png),
    ]


class FieldInput(BaseModel):
    """工具入参里的一个字段。定义在模块级——嵌套在函数里会让 pydantic 解析不到类型
    （``from __future__ import annotations`` 把注解变成字符串，运行时才去查名字）。"""

    name: str = Field(description="字段名，snake_case，如 quantity")
    label: str = Field(description="给用户看的标题，如「数量」")
    kind: Literal["text", "number", "date", "enum"] = Field(default="text", description="控件类型")
    required: bool = Field(default=True, description="是否必填")
    options: list[str] = Field(default_factory=list, description="kind=enum 时的可选项")
    example: str | None = Field(default=None, description="示例值")
    hint: str | None = Field(default=None, description="为什么需要它")


class FormInput(BaseModel):
    reason: str = Field(description="为什么要问这些字段，一句人话")
    fields: list[FieldInput] = Field(description="要用户补的字段，最多 6 个")


def form_tool() -> BaseTool:
    """造一个 ask_missing_fields 工具。每次调用新建，避免跨进程共享可变状态。"""

    @tool("ask_missing_fields", args_schema=FormInput)
    def ask_missing_fields(reason: str, fields: list[FieldInput]) -> str:
        """用户要**建单/改单**而关键字段没给全时，弹一张待填表单。

        **不要猜**：数量、供应商、订单号这些字段缺失时用它问，而不是编一个看起来合理的值。
        表单会直接渲染给用户，用户填完再继续。只问真正缺的字段（最多 6 个）。

        不属于写操作的问题**不要调它**：查询、统计、分析类问题直接回答，
        哪怕信息不全也该先把能答的答了、再问一句缺什么——弹表单只会让用户以为在办业务。
        """
        form = build_form(reason, [FieldSpec(**item.model_dump()) for item in fields])
        return serialize(ToolResult.success(form))

    return ask_missing_fields
