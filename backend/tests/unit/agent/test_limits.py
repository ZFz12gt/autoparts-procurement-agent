"""两个回归用例：单轮预算不该被会话历史吃掉。

state 是整段会话，预算却是每轮一次；数全部消息等于聊到第 N 轮时预算还没开始就被历史耗光。
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, cast

from langchain_core.messages import AIMessage, HumanMessage

from autoparts.agent.harness.limits import CallLimitMiddleware, CallLimits


def test_previous_turns_and_tool_calls_do_not_eat_the_budget() -> None:
    messages: list[Any] = []
    for _ in range(30):
        messages.extend([HumanMessage(content="旧问题"), AIMessage(content="旧回答")])
    messages.append(HumanMessage(content="这一轮"))

    CallLimitMiddleware(CallLimits(model_calls=2)).before_model({"messages": messages}, None)

    history: list[Any] = [
        SimpleNamespace(tool_calls=[{"id": str(index), "name": "x", "args": {}}])
        for index in range(30)
    ]
    history.append(HumanMessage(content="这一轮"))
    request = cast(
        Any, SimpleNamespace(tool_call={"id": "new", "name": "x"}, state={"messages": history})
    )

    assert (
        CallLimitMiddleware(CallLimits(tool_calls=2)).wrap_tool_call(request, lambda _request: "ok")
        == "ok"
    )
