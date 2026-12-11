"""会话与存储契约。

放在包根而不是 ``api/`` 或 ``infrastructure/`` 里：两边的实现都要用它（内存实现、
Mongo 实现），谁也不能依赖谁——``api`` 是入站层，``infrastructure`` 在它下面，
让前者定义模型、后者反向 import 就是分层倒置（import-linter 会直接报错）。
"""

from __future__ import annotations

import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Protocol

from langchain_core.messages import AIMessage, BaseMessage, HumanMessage

__all__ = [
    "AsyncConversationStore",
    "ConversationStore",
    "DisplayMessage",
    "DisplayToolCall",
    "Session",
    "SessionSummary",
    "display_to_dict",
    "message_to_dict",
    "new_session_id",
    "now",
    "title_from",
]

Clock = Callable[[], datetime]


def now() -> datetime:
    return datetime.now(UTC)


def new_session_id() -> str:
    return uuid.uuid4().hex


@dataclass(frozen=True, slots=True)
class DisplayToolCall:
    """界面历史里的一张工具卡片。只存给人看的：名字、参数摘要、结果摘要、成败。"""

    id: str
    name: str
    args: str = ""
    preview: str = ""
    status: str = "ok"


@dataclass(frozen=True, slots=True)
class DisplayMessage:
    """界面历史的一条。与 ``Session.messages`` 分开存，两边用途不同：

    - ``messages`` 是**下一次对话的上下文**，只留提问与最终回答；
    - ``display`` 是**给前端还原的对话**，含工具卡片。

    为什么不能合成一份：工具调用与结果已经在图里发生过一次，再当上下文喂回去只会
    白花预算，而且模型会看到一堆它自己刚调用过的记录。
    """

    role: str
    content: str
    tool_calls: tuple[DisplayToolCall, ...] = ()


@dataclass(slots=True)
class Session:
    """一个会话。``messages`` 就是喂给 Agent 的 history。"""

    id: str
    messages: list[BaseMessage] = field(default_factory=list)
    #: 给前端的历史（含工具卡片）。旧会话没有这个字段，读出来就是空。
    display: list[DisplayMessage] = field(default_factory=list)
    created_at: datetime = field(default_factory=now)
    updated_at: datetime = field(default_factory=now)
    title: str = ""
    #: 会话归属。空串表示「不区分用户」——单机演示时前端不传，行为跟以前一样。
    user_id: str = ""
    username: str = ""

    @property
    def turn_count(self) -> int:
        """用户问了几次（不是消息条数——工具消息也算条数，会让人误以为聊了很久）。"""
        return sum(1 for message in self.messages if isinstance(message, HumanMessage))


@dataclass(frozen=True, slots=True)
class SessionSummary:
    """列表项：不带完整消息，避免历史列表把上下文撑爆。"""

    id: str
    title: str
    turn_count: int
    created_at: datetime
    updated_at: datetime
    user_id: str = ""
    username: str = ""


class ConversationStore(Protocol):
    """同步接口：内存实现是纯计算，做成 async 只会让每个调用点多一层 await。"""

    def create(self, *, user_id: str = "", username: str = "") -> Session: ...

    def get(self, session_id: str) -> Session | None: ...

    def list(
        self, *, limit: int = 50, user_id: str | None = None
    ) -> tuple[SessionSummary, ...]: ...

    def append(
        self,
        session_id: str,
        messages: Sequence[BaseMessage],
        display: Sequence[DisplayMessage] = (),
    ) -> Session: ...

    def delete(self, session_id: str) -> bool: ...


class AsyncConversationStore(Protocol):
    """路由层用的异步接口。

    为什么两套都在：内存实现是纯计算，同步最省事（单测也不必写 await）；MongoDB 是网络
    I/O，同步会把事件循环卡住。于是上层只依赖异步协议，内存实现用 ``async def`` 包一层
    同步逻辑——调用方不必关心背后是哪种存储。
    """

    async def acreate(self, *, user_id: str = "", username: str = "") -> Session: ...

    async def aget(self, session_id: str) -> Session | None: ...

    async def alist(
        self, *, limit: int = 50, user_id: str | None = None
    ) -> tuple[SessionSummary, ...]: ...

    async def aappend(
        self,
        session_id: str,
        messages: Sequence[BaseMessage],
        display: Sequence[DisplayMessage] = (),
    ) -> Session: ...

    async def adelete(self, session_id: str) -> bool: ...


def title_from(messages: Sequence[BaseMessage]) -> str:
    """用第一句提问当标题：列表里显示 UUID 等于没有列表。"""
    for message in messages:
        if isinstance(message, HumanMessage) and isinstance(message.content, str):
            return message.content.strip()[:40]
    return ""


def message_to_dict(message: BaseMessage) -> dict[str, object]:
    """会话消息 → 前端能直接渲染的结构。"""
    role = "assistant" if isinstance(message, AIMessage) else "user"
    content = message.content
    text = content if isinstance(content, str) else str(content)
    return {"role": role, "content": text}


def display_to_dict(message: DisplayMessage) -> dict[str, object]:
    """界面消息 → HTTP 结构。工具卡片整份下发（前端不做增量合并）。"""
    return {
        "role": message.role,
        "content": message.content,
        "tool_calls": [
            {
                "id": call.id,
                "name": call.name,
                "args": call.args,
                "preview": call.preview,
                "status": call.status,
            }
            for call in message.tool_calls
        ],
    }
