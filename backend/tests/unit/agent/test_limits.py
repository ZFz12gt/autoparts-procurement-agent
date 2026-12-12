"""两个回归用例：单轮预算不该被会话历史吃掉。

`evals/perf/results/summary.md` 里那次长会话修复留下的坑，都是「把 state 跨轮持久化
当成单轮」——state 是整段会话，预算却是每轮一次。数全部消息，等于聊到第 N 轮时
预算还没开始就被历史耗光。压测数据（第 9 轮直接报废）就是这两个用例要钉住的东西。
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, cast

from langchain_core.messages import AIMessage, HumanMessage

from autoparts.agent.harness.limits import CallLimitMiddleware, CallLimits


def test_previous_turns_do_not_eat_the_budget() -> None:
    """state 跨轮持久化；数全部消息等于把整个会话的累计当成单轮预算。"""
    messages: list[Any] = []
    for _ in range(30):
        messages.extend([HumanMessage(content="旧问题"), AIMessage(content="旧回答")])
    messages.append(HumanMessage(content="这一轮"))

    CallLimitMiddleware(CallLimits(model_calls=2)).before_model({"messages": messages}, None)


def test_previous_tool_calls_do_not_eat_the_budget() -> None:
    history: list[Any] = [
        SimpleNamespace(tool_calls=[{"id": str(index), "name": "x", "args": {}}])
        for index in range(30)
    ]
    history.append(HumanMessage(content="这一轮"))
    request = cast(
        Any, SimpleNamespace(tool_call={"id": "new", "name": "x"}, state={"messages": history})
    )

    def handler(_request: Any) -> str:
        return "ok"

    assert CallLimitMiddleware(CallLimits(tool_calls=2)).wrap_tool_call(request, handler) == "ok"
