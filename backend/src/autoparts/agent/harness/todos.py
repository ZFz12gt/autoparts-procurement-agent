"""计划与待办：把「我打算做几步」变成结构化状态。

为什么不能只靠模型在文字里说「我先查库存，再比价」：
- 用户看不到进度，长任务里只能干等；
- 模型自己也会漂——说了三步，做到第二步就忘了第三步；
- 前端没法渲染「哪一步做完了」。

所以待办是**图状态里的字段**（``todos``），由工具写入、由 SSE 下发、由前端渲染。
模型只在真需要多步时写它：一句话能答完的问题列三条待办，只会让界面更吵。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from enum import StrEnum
from typing import Annotated, Any

from langchain_core.messages import ToolMessage
from langchain_core.tools import BaseTool, InjectedToolCallId, tool
from langgraph.types import Command
from pydantic import BaseModel, Field

from ...shared.errors import ParamError

__all__ = [
    "MAX_TODOS",
    "TodoItem",
    "TodoStatus",
    "build_plan",
    "normalize_todos",
    "todo_tool",
]

#: 超过这个数就不是「计划」而是一份需求文档了，用户也读不完。
MAX_TODOS = 12


class TodoStatus(StrEnum):
    PENDING = "pending"
    IN_PROGRESS = "in_progress"
    COMPLETED = "completed"


class TodoItem(BaseModel):
    content: str = Field(description="要做什么，一句话，动词开头")
    status: TodoStatus = Field(
        default=TodoStatus.PENDING, description="pending/in_progress/completed"
    )


def normalize_todos(items: list[TodoItem]) -> list[dict[str, str]]:
    """校验并归一。

    规则都是「错了会让界面显示怪东西」的那些：
    - 空内容 → 界面上出现一条空白待办；
    - 超过 MAX_TODOS → 用户读不完，也没人维护；
    - 多条 in_progress → 进度条永远算不出一个可信的「当前第几步」；
    - 内容重复 → 模型常常整体重写列表，重复项会让进度看起来倒退。
    """
    if not items:
        raise ParamError("待办列表为空", hint="不需要多步时不要调用这个工具")
    if len(items) > MAX_TODOS:
        raise ParamError(
            f"待办过多（{len(items)} 条，上限 {MAX_TODOS}）",
            hint="合并成 3~6 条粗粒度的步骤：用户看的是进度，不是任务分解表",
        )

    cleaned: list[dict[str, str]] = []
    seen: set[str] = set()
    running = 0
    for item in items:
        content = item.content.strip()
        if not content:
            raise ParamError("有一条待办内容为空", hint="每条待办都要写清做什么")
        if len(content) > 80:
            raise ParamError(
                f"待办过长（{len(content)} 字）：{content[:20]}…",
                hint="待办是一行标题，细节留给回答正文",
            )
        key = content.casefold()
        if key in seen:
            continue  # 重复的直接合并，不值得为此报错打断计划
        seen.add(key)
        if item.status is TodoStatus.IN_PROGRESS:
            running += 1
        cleaned.append({"content": content, "status": item.status.value})

    if running > 1:
        raise ParamError(
            f"同时有 {running} 条待办在进行中",
            hint="同一时刻只应有一条 in_progress，其余用 pending 或 completed",
        )
    return cleaned


def build_plan(todos: Sequence[Mapping[str, str]] | None) -> dict[str, Any] | None:
    """把待办投影成结构化计划（写进 state 的 ``plan`` 字段）。

    为什么另存一份：``todos`` 是工具写的原始状态，形状会跟着工具 schema 变；
    ``plan`` 是稳定的对外形状（``steps[]`` + ``current_step``）。消费方（审计、
    评测、以后可能的前端甘特图）不必关心 write_todos 的参数长什么样。

    没有 ``created_at``：时间戳每个钩子都不同，会把「同一次计划」判成每次都变了，
    白白抬高 checkpoint 的体积。
    """
    if not todos:
        return None
    steps = [
        {
            "id": f"step-{index}",
            "content": content,
            "status": str(item.get("status", TodoStatus.PENDING)),
        }
        for index, item in enumerate(todos)
        if isinstance(item, Mapping) and (content := str(item.get("content", "")).strip())
    ]
    if not steps:
        return None
    current = next((step["id"] for step in steps if step["status"] == TodoStatus.IN_PROGRESS), None)
    return {"steps": steps, "current_step": current}


def todo_tool() -> BaseTool:
    """造一个 ``write_todos`` 工具。

    返回值是 ``Command``：工具要**写图状态**，而不是只回一句话。这也是为什么它必须带
    ``InjectedToolCallId``——LangGraph 要求每个 tool_call 都有一条对应的 ToolMessage，
    否则图的校验会直接失败（这个坑在实现时踩过一次，报错信息很明确）。
    """

    @tool("write_todos", args_schema=None)
    def write_todos(
        todos: list[TodoItem],
        tool_call_id: Annotated[str, InjectedToolCallId],
    ) -> Command[Any]:
        """把这次任务的步骤写成待办清单（用户能在界面看到进度）。

        只在确实需要多步（查询 → 分析 → 生成）时调用；每次调用提交完整的新清单，
        不要只提交变化的那一条。同一时刻只允许一条 in_progress。
        """
        normalized = normalize_todos(todos)
        done = sum(1 for item in normalized if item["status"] == "completed")
        return Command(
            update={
                "todos": normalized,
                "messages": [
                    ToolMessage(
                        content=f"待办已更新：{done}/{len(normalized)} 完成",
                        tool_call_id=tool_call_id,
                    )
                ],
            }
        )

    return write_todos
