"""内存版会话存储。

契约（``Session`` / ``ConversationStore``）在 ``autoparts.sessions``：两份实现要共用它，
所以不能由任何一边定义。这里只有内存实现，以及给老调用点的 re-export。

内存实现要守的两条：
- **有上限**：一个 demo 进程被刷 10 万条会话就该拒，而不是把内存吃光（OOM 表现出来是
  整个服务挂掉，比 500 难查得多）。
- **时间是注入的**：测试要能断言 created/updated 的变化，不能依赖 sleep。
"""

from __future__ import annotations

import threading
from collections import OrderedDict
from collections.abc import Callable, Sequence
from datetime import datetime

from langchain_core.messages import BaseMessage

from ..sessions import (
    AsyncConversationStore,
    ConversationStore,
    DisplayMessage,
    Session,
    SessionSummary,
    display_to_dict,
    message_to_dict,
    new_session_id,
    now,
    title_from,
)
from ..shared.errors import BusinessError

__all__ = [
    "AsyncConversationStore",
    "ConversationStore",
    "InMemoryConversationStore",
    "Session",
    "SessionSummary",
    "display_to_dict",
    "message_to_dict",
]

Clock = Callable[[], datetime]


class InMemoryConversationStore:
    """进程内实现。LRU 淘汰，容量满了丢最久未更新的会话。"""

    def __init__(self, *, max_sessions: int = 200, clock: Clock = now) -> None:
        if max_sessions < 1:
            raise BusinessError(f"max_sessions 必须 >= 1，收到 {max_sessions}")
        self._max = max_sessions
        self._clock = clock
        self._sessions: OrderedDict[str, Session] = OrderedDict()
        self._lock = threading.Lock()

    def create(self, *, user_id: str = "", username: str = "") -> Session:
        with self._lock:
            stamp = self._clock()
            session = Session(
                id=new_session_id(),
                created_at=stamp,
                updated_at=stamp,
                user_id=user_id,
                username=username,
            )
            self._sessions[session.id] = session
            self._evict()
            return session

    def get(self, session_id: str) -> Session | None:
        with self._lock:
            return self._sessions.get(session_id)

    def list(self, *, limit: int = 50, user_id: str | None = None) -> tuple[SessionSummary, ...]:
        if limit < 1:
            raise BusinessError(f"limit 必须 >= 1，收到 {limit}")
        with self._lock:
            items = sorted(self._sessions.values(), key=lambda item: item.updated_at, reverse=True)
            if user_id is not None:
                items = [item for item in items if item.user_id == user_id]
            return tuple(
                SessionSummary(
                    id=session.id,
                    title=session.title,
                    turn_count=session.turn_count,
                    created_at=session.created_at,
                    updated_at=session.updated_at,
                    user_id=session.user_id,
                    username=session.username,
                )
                for session in items[:limit]
            )

    def append(
        self,
        session_id: str,
        messages: Sequence[BaseMessage],
        display: Sequence[DisplayMessage] = (),
    ) -> Session:
        with self._lock:
            session = self._sessions.get(session_id)
            if session is None:
                raise BusinessError(
                    f"会话 {session_id} 不存在",
                    hint="会话可能已过期（内存实现有上限）；开新会话继续",
                )
            session.messages.extend(messages)
            session.display.extend(display)
            session.updated_at = self._clock()
            if not session.title:
                session.title = title_from(session.messages)
            self._sessions.move_to_end(session.id)  # 刚用过的排到最后，淘汰时不会先丢它
            return session

    def delete(self, session_id: str) -> bool:
        with self._lock:
            return self._sessions.pop(session_id, None) is not None

    # ---------- 异步门面：让内存实现也满足 AsyncConversationStore ----------
    async def acreate(self, *, user_id: str = "", username: str = "") -> Session:
        return self.create(user_id=user_id, username=username)

    async def aget(self, session_id: str) -> Session | None:
        return self.get(session_id)

    async def alist(
        self, *, limit: int = 50, user_id: str | None = None
    ) -> tuple[SessionSummary, ...]:
        return self.list(limit=limit, user_id=user_id)

    async def aappend(
        self,
        session_id: str,
        messages: Sequence[BaseMessage],
        display: Sequence[DisplayMessage] = (),
    ) -> Session:
        return self.append(session_id, messages, display)

    async def adelete(self, session_id: str) -> bool:
        return self.delete(session_id)

    def _evict(self) -> None:
        while len(self._sessions) > self._max:
            self._sessions.popitem(last=False)
