"""待办清单的测试。

为什么值得单独测：todos 是**给用户看的进度条**，它错了不会让对话失败，只会让界面
出现一条空白待办、两条同时「进行中」、或者进度从 3/5 跳回 1/5。这类错误没人报 bug，
用户只会觉得这东西不太可信。所以每条规则都钉一个用例。
"""

from __future__ import annotations

import pytest
from langgraph.types import Command

from autoparts.agent.harness.todos import (
    MAX_TODOS,
    TodoItem,
    TodoStatus,
    build_plan,
    normalize_todos,
    todo_tool,
)
from autoparts.shared.errors import ParamError


def items(*pairs: tuple[str, str]) -> list[TodoItem]:
    return [TodoItem(content=text, status=TodoStatus(status)) for text, status in pairs]


# ---------------------------------------------------------------- 归一规则


def test_normalize_keeps_order_and_writes_plain_strings() -> None:
    """状态必须是纯字符串：写进 state 后要能被 SSE 直接序列化。"""
    result = normalize_todos(
        items(("查库存", "completed"), ("算缺口", "in_progress"), ("出报告", "pending"))
    )

    assert result == [
        {"content": "查库存", "status": "completed"},
        {"content": "算缺口", "status": "in_progress"},
        {"content": "出报告", "status": "pending"},
    ]


def test_empty_list_is_rejected() -> None:
    """空清单会让面板原地清空再重建，且说明模型根本没打算分步。"""
    with pytest.raises(ParamError, match="待办列表为空"):
        normalize_todos([])


def test_too_many_todos_is_rejected() -> None:
    with pytest.raises(ParamError, match="待办过多"):
        normalize_todos([TodoItem(content=f"第{i}步") for i in range(MAX_TODOS + 1)])


def test_blank_content_is_rejected() -> None:
    with pytest.raises(ParamError, match="内容为空"):
        normalize_todos([TodoItem(content="   ")])


def test_overlong_content_is_rejected() -> None:
    """待办是一行标题：80 字以上说明模型把正文写进来了。"""
    with pytest.raises(ParamError, match="待办过长"):
        normalize_todos([TodoItem(content="查" * 81)])


def test_duplicate_content_is_merged_not_rejected() -> None:
    """模型常整体重写清单，重复项会让进度看起来倒退；合并比报错更划算。"""
    result = normalize_todos(items(("查库存", "completed"), ("查库存", "pending")))

    assert len(result) == 1
    assert result[0]["status"] == "completed"


def test_two_running_items_are_rejected() -> None:
    """两条 in_progress 时进度条算不出「当前第几步」。"""
    with pytest.raises(ParamError, match="进行中"):
        normalize_todos(items(("查库存", "in_progress"), ("算缺口", "in_progress")))


def test_content_is_stripped() -> None:
    assert normalize_todos([TodoItem(content="  查库存  ")])[0]["content"] == "查库存"


# ---------------------------------------------------------------- 工具契约


def test_tool_name_is_write_todos() -> None:
    assert todo_tool().name == "write_todos"


def test_tool_writes_state_and_answers_with_a_tool_message() -> None:
    """工具必须返回 ``Command``：它写的是图状态，不是回一句话。"""
    result = todo_tool().invoke(
        {
            "type": "tool_call",
            "name": "write_todos",
            "id": "call-1",
            "args": {
                "todos": [
                    {"content": "查库存", "status": "completed"},
                    {"content": "算缺口", "status": "in_progress"},
                ]
            },
            "tool_call_id": "call-1",
        }
    )

    assert isinstance(result, Command)
    assert result.update["todos"][0] == {"content": "查库存", "status": "completed"}
    # 每个 tool_call 必须有一条对应的 ToolMessage，否则图校验直接失败
    message = result.update["messages"][0]
    assert message.tool_call_id == "call-1"
    assert "1/2" in message.content


def test_tool_rejects_an_invalid_list_before_writing_state() -> None:
    """校验放在工具里而不是提示词里：模型说「我写好了」不等于真的写进去了。"""
    with pytest.raises(ParamError):
        todo_tool().invoke(
            {
                "type": "tool_call",
                "name": "write_todos",
                "id": "call-2",
                "args": {"todos": []},
                "tool_call_id": "call-2",
            }
        )


# ---------------------------------------------------------------- plan 投影


def test_build_plan_turns_todos_into_steps() -> None:
    plan = build_plan(
        [
            {"content": "查库存", "status": "completed"},
            {"content": "算缺口", "status": "in_progress"},
        ]
    )

    assert plan == {
        "steps": [
            {"id": "step-0", "content": "查库存", "status": "completed"},
            {"id": "step-1", "content": "算缺口", "status": "in_progress"},
        ],
        "current_step": "step-1",
    }


def test_build_plan_without_a_running_step_has_no_current() -> None:
    plan = build_plan([{"content": "查库存", "status": "completed"}])

    assert plan is not None
    assert plan["current_step"] is None


@pytest.mark.parametrize("todos", [None, [], [{"bad": 1}]])
def test_build_plan_returns_none_for_nothing_to_project(todos: list | None) -> None:
    assert build_plan(todos) is None
