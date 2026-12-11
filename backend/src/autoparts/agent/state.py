"""Agent 的图状态 schema。

单独一个模块而不是塞在中间件里：``state_schema`` 是**图**的属性，不是某个中间件的属性。
写在中间件里会有一个很隐蔽的后果——谁忘了注册那个中间件，往这些字段的写入就被静默丢弃
（这个坑踩过：``phase`` 没声明时 before_agent 的返回值直接消失，日志里只剩一串
「非法阶段迁移」）。让 ``build_agent`` 永远带上这份 schema，问题就不存在了。
"""

from __future__ import annotations

from typing import Any

from langchain.agents.middleware import AgentState

__all__ = ["HarnessState"]


class HarnessState(AgentState):
    """在框架默认状态之上，加上 Harness 自己的字段。"""

    #: 四阶段之一（planning / executing / reviewing / result）
    phase: str
    #: 阶段的展示文案，来自 harness.yaml 的 labels
    phase_label: str
    #: 待办清单，由 write_todos 工具写入（见 harness/todos.py）
    todos: list[dict[str, str]]
    #: 待办的结构化投影（steps[] + current_step），由阶段中间件在钩子里同步
    plan: dict[str, Any]
    #: 本轮到底要不要评审。路由在流开始前就判完了（可能问了模型分类器），
    #: 中间件只读它、不再自己重新判一遍，否则两套规则会给出不一致的阶段。
    will_review: bool
    #: 本轮路由结论（task_type / reason / source / review），同样是流开始前算好的。
    #: 中间件用它填写注入给模型的「本轮任务类型」——自己重判会和真实评审决策分叉。
    route_decision: dict[str, Any]
    #: 本轮最后一次评审的结论（verdict / reason / attempt / criteria）。
    #: 随 checkpoint 持久化，刷新页面后 /chat/{id}/state 还能读到。
    review_result: dict[str, Any] | None
