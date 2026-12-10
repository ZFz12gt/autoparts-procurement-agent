"""会话状态：一轮对话的消息列表 + 一点点元信息。

为什么先放一个 Protocol 再给内存实现：会话迟早要落库（重启不丢、多实例共享），但现在
加 Mongo 只会让 C24 这个「应用能起来」的提交变成一次数据库接入。先把边界画出来，
换实现时上层不用改——这是「可替换」和「过度设计」之间那条线。

内存实现要守的两条：
- **有上限**：一个 demo 进程被刷 10 万条会话就该拒，而不是把内存吃光（OOM 表现出来是
  整个服务挂掉，比 500 难查得多）。
- **时间是注入的**：测试要能断言 created/updated 的变化，不能依赖 sleep。
"""

from __future__ import annotations

import threading
import uuid
from collections import OrderedDict
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Protocol

from langchain_core.messages import AIMessage, BaseMessage, HumanMessage

from ..shared.errors import BusinessError

__all__ = [
    "AsyncConversationStore",
    "ConversationStore",
    "InMemoryConversationStore",
    "Session",
    "SessionSummary",
    "message_to_dict",
]

Clock = Callable[[], datetime]


def _now() -> datetime:
    return datetime.now(UTC)


@dataclass(slots=True)
class Session:
    """一个会话。``messages`` 就是喂给 Agent 的 history。"""

    id: str
    messages: list[BaseMessage] = field(default_factory=list)
    created_at: datetime = field(default_factory=_now)
    updated_at: datetime = field(default_factory=_now)
    title: str = ""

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


class ConversationStore(Protocol):
    def create(self) -> Session: ...

    def get(self, session_id: str) -> Session | None: ...

    def list(self, *, limit: int = 50) -> tuple[SessionSummary, ...]: ...

    def append(self, session_id: str, messages: Sequence[BaseMessage]) -> Session: ...

    def delete(self, session_id: str) -> bool: ...


class AsyncConversationStore(Protocol):
    """路由层用的异步接口。

    为什么两套都在：内存实现是纯计算，同步最省事（单测也不必写 await）；MongoDB 是网络
    I/O，同步会把事件循环卡住。于是上层只依赖异步协议，内存实现用 ``async def`` 包一层
    同步逻辑——调用方不必关心背后是哪种存储。
    """

    async def acreate(self) -> Session: ...

    async def aget(self, session_id: str) -> Session | None: ...

    async def alist(self, *, limit: int = 50) -> tuple[SessionSummary, ...]: ...

    async def aappend(self, session_id: str, messages: Sequence[BaseMessage]) -> Session: ...

    async def adelete(self, session_id: str) -> bool: ...


class InMemoryConversationStore:
    """进程内实现。LRU 淘汰，容量满了丢最久未更新的会话。"""

    def __init__(self, *, max_sessions: int = 200, clock: Clock = _now) -> None:
        if max_sessions < 1:
            raise BusinessError(f"max_sessions 必须 >= 1，收到 {max_sessions}")
        self._max = max_sessions
        self._clock = clock
        self._sessions: OrderedDict[str, Session] = OrderedDict()
        self._lock = threading.Lock()

    def create(self) -> Session:
        with self._lock:
            now = self._clock()
            session = Session(id=uuid.uuid4().hex, created_at=now, updated_at=now)
            self._sessions[session.id] = session
            self._evict()
            return session

    def get(self, session_id: str) -> Session | None:
        with self._lock:
            return self._sessions.get(session_id)

    def list(self, *, limit: int = 50) -> tuple[SessionSummary, ...]:
        if limit < 1:
            raise BusinessError(f"limit 必须 >= 1，收到 {limit}")
        with self._lock:
            items = sorted(self._sessions.values(), key=lambda item: item.updated_at, reverse=True)
            return tuple(
                SessionSummary(
                    id=session.id,
                    title=session.title,
                    turn_count=session.turn_count,
                    created_at=session.created_at,
                    updated_at=session.updated_at,
                )
                for session in items[:limit]
            )

    def append(self, session_id: str, messages: Sequence[BaseMessage]) -> Session:
        with self._lock:
            session = self._sessions.get(session_id)
            if session is None:
                raise BusinessError(
                    f"会话 {session_id} 不存在",
                    hint="会话可能已过期（内存实现有上限）；开新会话继续",
                )
            session.messages.extend(messages)
            session.updated_at = self._clock()
            if not session.title:
                session.title = _title_from(session.messages)
            self._sessions.move_to_end(session.id)  # 刚用过的排到最后，淘汰时不会先丢它
            return session

    def delete(self, session_id: str) -> bool:
        with self._lock:
            return self._sessions.pop(session_id, None) is not None

    # ---------- 异步门面：让内存实现也满足 AsyncConversationStore ----------
    async def acreate(self) -> Session:
        return self.create()

    async def aget(self, session_id: str) -> Session | None:
        return self.get(session_id)

    async def alist(self, *, limit: int = 50) -> tuple[SessionSummary, ...]:
        return self.list(limit=limit)

    async def aappend(self, session_id: str, messages: Sequence[BaseMessage]) -> Session:
        return self.append(session_id, messages)

    async def adelete(self, session_id: str) -> bool:
        return self.delete(session_id)

    def _evict(self) -> None:
        while len(self._sessions) > self._max:
            self._sessions.popitem(last=False)


def _title_from(messages: Sequence[BaseMessage]) -> str:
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
