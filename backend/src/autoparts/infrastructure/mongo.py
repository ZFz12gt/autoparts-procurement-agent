"""MongoDB 持久化：会话、checkpoint。

为什么值得落库：
- 会话落库 → 进程重启后历史还在。内存实现重启就没了，用户会觉得「系统丢了聊天记录」。
- checkpoint 落库 → **审批能跨重启恢复**。写工具执行前会中断等人点，如果这个中断只存在
  内存里，重启后前端拿着 approvalId 回来会得到一个「找不到待审批操作」，而单子有没有
  真的创建过，谁也说不清。

为什么用同步 pymongo + to_thread，而不是 motor：
- langgraph 的 ``MongoDBSaver`` 只接受同步 ``MongoClient``（它内部用线程池）；
- 两套客户端连同一个库会让连接数、超时配置各维护一份；
- 我们的写操作都是「一条文档的小读写」，``asyncio.to_thread`` 足够，而它会真正把阻塞
  的 socket 读放到线程里，不会卡住事件循环。

降级策略跟提示词相反（见 ``app.py``）：Mongo 连不上默认**启动失败**。
理由：持久化是用户以为已经生效的承诺，静默降级成内存会让人在重启后才发现数据没了。
真要跑演示，显式设 ``STORAGE_ALLOW_LOCAL_FALLBACK=true``。
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from langchain_core.messages import AIMessage, BaseMessage, HumanMessage
from langgraph.checkpoint.mongodb import MongoDBSaver
from pymongo import ASCENDING, DESCENDING, MongoClient
from pymongo.errors import PyMongoError

from ..sessions import (
    DisplayMessage,
    DisplayToolCall,
    Session,
    SessionSummary,
    new_session_id,
    now,
    title_from,
)
from ..shared.errors import BusinessError, InfrastructureError
from ..shared.log import get_logger

__all__ = [
    "ARTIFACTS",
    "MEMORIES",
    "MongoConversationStore",
    "MongoStores",
    "ensure_indexes",
    "open_mongo",
]

logger = get_logger(__name__)

#: 集合名：和旧项目保持一致，迁移/排障时少一次翻译
SESSIONS = "conversations"
#: 长期记忆集合（每条一个用户的一句偏好）
MEMORIES = "memories"
#: 产物集合（模型生成的可下载文件）
ARTIFACTS = "artifacts"


def _to_doc(session: Session) -> dict[str, Any]:
    return {
        "_id": session.id,
        "title": session.title,
        "user_id": session.user_id,
        "username": session.username,
        "messages": [
            {"role": _role(message), "content": _text(message)} for message in session.messages
        ],
        "display": [_display_doc(item) for item in session.display],
        "created_at": session.created_at,
        "updated_at": session.updated_at,
    }


def _aware(value: datetime | None) -> datetime:
    """把从库里读回的时间补上 UTC 时区。

    Mongo 存的是 UTC 毫秒，pymongo 默认**把时区剥掉**再交出来。原样序列化成
    ``2026-12-12T15:30:00`` 之后，浏览器 ``new Date()`` 会按本地时间解释——
    23:30 的操作在侧栏显示成 15:30，差的正是一个时区。写库时是带 UTC 的，
    读回来丢掉的那份得补回去。
    """
    if value is None:
        return now()
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value


def _from_doc(doc: dict[str, Any]) -> Session:
    return Session(
        id=str(doc["_id"]),
        title=str(doc.get("title", "")),
        user_id=str(doc.get("user_id", "")),
        username=str(doc.get("username", "")),
        messages=[_message(item) for item in doc.get("messages", [])],
        display=[_display(item) for item in doc.get("display", [])],
        created_at=_aware(doc.get("created_at")),
        updated_at=_aware(doc.get("updated_at")),
    )


def _role(message: BaseMessage) -> str:
    return "assistant" if isinstance(message, AIMessage) else "user"


def _text(message: BaseMessage) -> str:
    content = message.content
    return content if isinstance(content, str) else str(content)


def _message(item: dict[str, Any]) -> BaseMessage:
    text = str(item.get("content", ""))
    if item.get("role") == "assistant":
        return AIMessage(content=text)
    return HumanMessage(content=text)


def _display_doc(message: DisplayMessage) -> dict[str, Any]:
    """界面消息 → Mongo 文档。工具卡片展平存数组，不再分级。"""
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


def _display(item: dict[str, Any]) -> DisplayMessage:
    """旧会话没有 display 字段：读出来是空列表，不报错。"""
    calls = tuple(
        DisplayToolCall(
            id=str(call.get("id", "")),
            name=str(call.get("name", "")),
            args=str(call.get("args", "")),
            preview=str(call.get("preview", "")),
            status=str(call.get("status", "ok")),
        )
        for call in item.get("tool_calls", [])
        if isinstance(call, dict)
    )
    return DisplayMessage(
        role=str(item.get("role", "assistant")),
        content=str(item.get("content", "")),
        tool_calls=calls,
    )


class MongoConversationStore:
    """会话存储的 Mongo 实现。只暴露异步接口（路由层只认这个）。"""

    def __init__(self, client: MongoClient[dict[str, Any]], db_name: str) -> None:
        self._collection = client[db_name][SESSIONS]
        self._collection.create_index([("updated_at", DESCENDING)])
        self._clock: Callable[[], datetime] = now

    # ---------- 异步门面：把阻塞的数据库调用挪到线程 ----------
    async def acreate(self, *, user_id: str = "", username: str = "") -> Session:
        return await asyncio.to_thread(self._create, user_id, username)

    async def aget(self, session_id: str) -> Session | None:
        return await asyncio.to_thread(self._get, session_id)

    async def alist(
        self, *, limit: int = 50, user_id: str | None = None
    ) -> tuple[SessionSummary, ...]:
        return await asyncio.to_thread(self._list, limit, user_id)

    async def aappend(
        self,
        session_id: str,
        messages: Sequence[BaseMessage],
        display: Sequence[DisplayMessage] = (),
    ) -> Session:
        return await asyncio.to_thread(self._append, session_id, messages, display)

    async def adelete(self, session_id: str) -> bool:
        return await asyncio.to_thread(self._delete, session_id)

    # ---------- 同步实现 ----------
    def _create(self, user_id: str = "", username: str = "") -> Session:
        stamp = self._clock()
        session = Session(
            id=new_session_id(),
            created_at=stamp,
            updated_at=stamp,
            user_id=user_id,
            username=username,
        )
        self._collection.insert_one({**_to_doc(session), "messages": []})
        return session

    def _get(self, session_id: str) -> Session | None:
        doc = self._collection.find_one({"_id": session_id})
        return None if doc is None else _from_doc(doc)

    def _list(self, limit: int, user_id: str | None = None) -> tuple[SessionSummary, ...]:
        if limit < 1:
            raise BusinessError(f"limit 必须 >= 1，收到 {limit}")
        query: dict[str, Any] = {} if user_id is None else {"user_id": user_id}
        projection = {
            "messages": 1,
            "title": 1,
            "created_at": 1,
            "updated_at": 1,
        }
        cursor = self._collection.find(query, projection)
        items = [_from_doc(doc) for doc in cursor.sort("updated_at", DESCENDING).limit(limit)]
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
            for session in items
        )

    def _append(
        self,
        session_id: str,
        messages: Sequence[BaseMessage],
        display: Sequence[DisplayMessage] = (),
    ) -> Session:
        session = self._get(session_id)
        if session is None:
            raise BusinessError(
                f"会话 {session_id} 不存在",
                hint="会话可能已被删除；开一个新会话继续",
            )
        session.messages.extend(messages)
        session.display.extend(display)
        session.updated_at = self._clock()
        if not session.title:
            session.title = title_from(session.messages)
        self._collection.update_one(
            {"_id": session_id},
            {
                "$set": {
                    "user_id": session.user_id,
                    "username": session.username,
                    "messages": [
                        {"role": _role(message), "content": _text(message)}
                        for message in session.messages
                    ],
                    "display": [_display_doc(item) for item in session.display],
                    "title": session.title,
                    "updated_at": session.updated_at,
                }
            },
        )
        return session

    def _delete(self, session_id: str) -> bool:
        return self._collection.delete_one({"_id": session_id}).deleted_count > 0


@dataclass(slots=True)
class MongoStores:
    """一次 Mongo 装配的产物：会话库 + checkpointer + 客户端（要能关）。"""

    client: MongoClient[dict[str, Any]]
    sessions: MongoConversationStore
    checkpointer: MongoDBSaver
    #: 库名。必需：``MONGO_URI`` 常常不带库名（例如 ``mongodb://mongo:27017``），
    #: 这时 ``client.get_database()`` 会抛 ConfigurationError。
    db_name: str

    def close(self) -> None:
        self.client.close()


def open_mongo(uri: str, db_name: str, *, timeout_ms: int = 3000) -> MongoStores:
    """连库并 ping 一次。

    ping 是必须的：``MongoClient`` 构造是懒连接，不 ping 就要等第一个用户请求才发现
    连不上——那时错误会出现在流里，排查成本高得多。
    """
    try:
        client: MongoClient[dict[str, Any]] = MongoClient(uri, serverSelectionTimeoutMS=timeout_ms)
        client.admin.command("ping")
    except PyMongoError as exc:
        raise InfrastructureError(
            f"连接 MongoDB 失败：{exc}",
            hint=(
                "确认 mongod 已启动且 MONGO_URI 正确；"
                "只想跑演示可设 STORAGE_ALLOW_LOCAL_FALLBACK=true"
            ),
        ) from exc

    logger.info("mongo connected: db=%s", db_name)
    return MongoStores(
        client=client,
        sessions=MongoConversationStore(client, db_name),
        checkpointer=MongoDBSaver(client, db_name=db_name),
        db_name=db_name,
    )


def ensure_indexes(stores: MongoStores) -> None:
    """建索引（幂等）。会话量小时无所谓，但「查最近 50 条」是最常见的查询。

    记忆文档按 ``namespace`` 扫描（情节摘要就是「某用户某类记忆」，一次查一批）：
    文档 `_id` 已经是「命名空间 + key」，唯一性由主键保证，不需要额外唯一索引。
    """
    db = stores.client[stores.db_name]
    db.checkpoints.create_index([("thread_id", ASCENDING)])
    db[MEMORIES].create_index([("namespace", ASCENDING), ("key", ASCENDING)])
    # 产物只按「我的、按时间排」查：「列最近的」和「淘汰最旧的」都走这一条。
    # 把 _id 带进索引是因为排序的第二键就是它：少了它，同一毫秒的两份产物
    # 每次都重新排序，顺序还会在两次调用之间变。
    db[ARTIFACTS].create_index(
        [("owner", ASCENDING), ("created_at", ASCENDING), ("_id", ASCENDING)]
    )
