"""待办清单：校验规则与「写进图状态」的那条链路。"""

from __future__ import annotations

import json
from typing import Any

import pytest
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command

from autoparts.agent.harness.todos import (
    MAX_TODOS,
    TodoItem,
    TodoStatus,
    normalize_todos,
    todo_tool,
)
from autoparts.agent.runtime import build_agent
from autoparts.shared.errors import ParamError
from fakes import ScriptedChatModel


def items(*pairs: tuple[str, TodoStatus]) -> list[TodoItem]:
    return [TodoItem(content=content, status=status) for content, status in pairs]


# ---------------------------------------------------------------- 归一


def test_normal_order_is_kept_as_is() -> None:
    result = normalize_todos(
        items(
            ("查低库存件", TodoStatus.COMPLETED),
            ("按供应商比价", TodoStatus.IN_PROGRESS),
            ("生成报告", TodoStatus.PENDING),
        )
    )

    assert [item["status"] for item in result] == ["completed", "in_progress", "pending"]
    assert result[0]["content"] == "查低库存件"


def test_duplicates_are_merged_instead_of_erroring() -> None:
    """模型常常整份重写清单：重复项直接合并，为它打断计划不划算。"""
    result = normalize_todos(
        items(("查库存", TodoStatus.PENDING), ("查库存", TodoStatus.PENDING))
    )

    assert len(result) == 1


def test_empty_list_is_rejected() -> None:
    with pytest.raises(ParamError) as excinfo:
        normalize_todos([])

    assert excinfo.value.to_dict()["hint"]


def test_blank_content_is_rejected() -> None:
    with pytest.raises(ParamError):
        normalize_todos(items(("   ", TodoStatus.PENDING)))


def test_too_many_items_are_rejected() -> None:
    with pytest.raises(ParamError) as excinfo:
        normalize_todos([TodoItem(content=f"步骤 {i}") for i in range(MAX_TODOS + 1)])

    assert "上限" in excinfo.value.message


def test_overlong_content_is_rejected() -> None:
    with pytest.raises(ParamError) as excinfo:
        normalize_todos(items(("查" * 81, TodoStatus.PENDING)))

    assert "待办是一行标题" in str(excinfo.value.to_dict()["hint"])


def test_two_in_progress_items_are_rejected() -> None:
    """两条同时进行，进度条就算不出「当前第几步」。"""
    with pytest.raises(ParamError) as excinfo:
        normalize_todos(
            items(("查库存", TodoStatus.IN_PROGRESS), ("比价", TodoStatus.IN_PROGRESS))
        )

    assert "只应有一条" in str(excinfo.value.to_dict()["hint"])


def test_content_is_trimmed() -> None:
    result = normalize_todos(items(("  查库存  ", TodoStatus.PENDING)))

    assert result[0]["content"] == "查库存"


# ---------------------------------------------------------------- 工具


def _call(tool_args: dict[str, Any]) -> Command:
    tool = todo_tool()
    result = tool.invoke(
        {"name": "write_todos", "args": tool_args, "id": "c1", "type": "tool_call"}
    )
    assert isinstance(result, Command)
    return result


def test_tool_writes_state_and_answers_the_tool_call() -> None:
    """Command 里必须带 ToolMessage：否则 LangGraph 直接拒图（每个 tool_call 都要有回复）。"""
    command = _call({"todos": [{"content": "查库存", "status": "in_progress"}]})

    update = command.update
    assert update["todos"] == [{"content": "查库存", "status": "in_progress"}]
    message = update["messages"][0]
    assert isinstance(message, ToolMessage)
    assert message.tool_call_id == "c1"
    assert "0/1" in str(message.content)


def test_tool_counts_completed_items() -> None:
    command = _call(
        {
            "todos": [
                {"content": "查库存", "status": "completed"},
                {"content": "比价", "status": "completed"},
                {"content": "出报告", "status": "pending"},
            ]
        }
    )

    assert "2/3" in str(command.update["messages"][0].content)


# ---------------------------------------------------------------- 在真图里


def test_todos_land_in_graph_state() -> None:
    """端到端的一小步：工具写的字段必须真的进了 state，前端才有东西可渲染。"""
    model = ScriptedChatModel(
        responses=[
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "name": "write_todos",
                        "args": {"todos": [{"content": "查低库存", "status": "in_progress"}]},
                        "id": "c1",
                        "type": "tool_call",
                    }
                ],
            ),
            AIMessage(content="开始查了"),
        ]
    )
    runtime = build_agent(
        [todo_tool()], model=model, prompt="测试", checkpointer=InMemorySaver()
    )

    import asyncio

    state = asyncio.run(
        runtime.graph.ainvoke(
            {"messages": [HumanMessage("帮我分析低库存")]},
            config={"configurable": {"thread_id": "t1"}},
        )
    )

    assert state["todos"] == [{"content": "查低库存", "status": "in_progress"}]
    assert state["messages"][-1].content == "开始查了"


def test_tool_payload_is_json_serializable_for_sse() -> None:
    """SSE 那一帧是 JSON：中文不能被转义成 \\uXXXX（前端和 curl 都要能直接读）。"""
    command = _call({"todos": [{"content": "查库存", "status": "completed"}]})

    assert "查库存" in json.dumps(command.update["todos"], ensure_ascii=False)
