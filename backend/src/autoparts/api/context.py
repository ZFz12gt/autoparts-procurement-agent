"""应用级依赖容器。

为什么要有它：工具列表、提示词、会话存储这些东西是**进程级**的（启动一次、服务整个
生命周期），不是请求级的。塞进 app.state 里裸着用，每个路由都要写一遍
``getattr(request.app.state, "tools", [])``——少一个默认值就是一次 AttributeError 变 500。

所以启动时装配成一个不可变对象，路由通过依赖注入拿：拿不到就是「应用没起来」，
而不是「某个字段是 None」。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Annotated, Any

from fastapi import Depends, Request
from langchain_core.tools import BaseTool

from ..agent.artifacts import ArtifactStore
from ..agent.harness.config import HarnessConfig
from ..agent.harness.review_gate import ReviewGate
from ..agent.harness.router import Classifier
from ..agent.memory import MemoryBackend
from ..agent.runtime import AgentRuntime
from ..agent.skills import Skill
from ..agent.tracing import TraceStore
from ..shared.errors import InfrastructureError
from .session import AsyncConversationStore
from .turn_lock import TurnLocks

__all__ = ["AppContext", "get_context"]


@dataclass(frozen=True, slots=True)
class AppContext:
    """一次进程启动的产物。工具为空表示降级模式（MCP 不可用），不是错误。"""

    tools: tuple[BaseTool, ...]
    prompt: str
    store: AsyncConversationStore
    agent: AgentRuntime
    harness: HarnessConfig
    memory: MemoryBackend
    artifacts: ArtifactStore
    traces: TraceStore
    skills: tuple[Skill, ...] = ()
    #: 追踪回调（Langfuse）。空元组 = 不追踪，行为与没有这个能力时一致。
    callbacks: tuple[Any, ...] = ()
    reviewer: ReviewGate | None = None
    #: 混合路由的分类器；None 表示只用本地规则
    classifier: Classifier | None = None
    #: 同一用户的回合互斥。必须跨请求共享：建在中间件/请求对象上等于每个回合各锁一把。
    turn_locks: TurnLocks = field(default_factory=TurnLocks)

    @property
    def tools_ready(self) -> bool:
        return bool(self.tools)


def get_context(request: Request) -> AppContext:
    context = getattr(request.app.state, "context", None)
    if not isinstance(context, AppContext):  # pragma: no cover - 只在 lifespan 未执行时
        raise InfrastructureError(
            "应用尚未初始化完成",
            hint="lifespan 没跑完就被请求了：确认启动日志里没有异常",
        )
    return context


AppContextDep = Annotated[AppContext, Depends(get_context)]
