"""长期记忆：跨会话记住稳定的偏好和事实。

记什么、不记什么，是这个模块唯一重要的事：
- **记**：稳定偏好（「下单默认现结」「优先曼牌」）、长期约束（「供应商 4 号不要再用了」）；
- **不记**：一次性的业务数据（库存数量、订单金额）。它们会过期，记下来就是给未来埋雷。

所以写入走一个显式工具（``remember``），提示词里明说只记稳定事实；读取则是自动的：
每轮开始按提问做一次关键词召回，命中的记忆注入上下文。

**记忆必须按用户隔离**。这不是「优化」而是底线：记忆里放的是「这个人偏好什么」，
混在一起就是 A 的偏好被用在 B 的采购决策上。所以每个方法都带 ``user_id``，
值来自请求级 ContextVar（见 ``request_scope``），模型改不了。

召回用字符二元组（bigram）重叠打分，不用向量：
- 中文没有空格，按词切要先有分词器；二元组不需要，且对「刹车片/刹车总泵」这种共享前缀很敏感；
- 记忆总量有上限（每用户几百条），线性打分是微秒级；
- 不用向量库就不用管 embedding 模型、维度、冷启动——这些在面试里加分，在生产里是负担。
真到几万条再换，那时也该先问「为什么要记这么多」。
"""

from __future__ import annotations

import re
import time
import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any, Protocol

from langchain_core.tools import BaseTool, tool
from pymongo import DESCENDING
from pymongo.collection import Collection
from pymongo.errors import PyMongoError

from ..shared.errors import ParamError
from ..shared.log import get_logger
from .request_scope import ANONYMOUS, current_user

__all__ = [
    "DEFAULT_MAX_RECORDS",
    "InMemoryMemoryStore",
    "MemoryRecord",
    "MemoryStore",
    "MongoMemoryStore",
    "bigrams",
    "format_memories",
    "memory_tools",
]

logger = get_logger(__name__)

#: 一条记忆最长多少字。记忆越长越像日志，而日志该进数据库不该进上下文。
MAX_LENGTH = 200

#: 每个用户最多存多少条。超了淘汰最旧的。
DEFAULT_MAX_RECORDS = 200

#: 注入上下文最多几条。多了会把真正的问题挤到后面去。
RECALL_LIMIT = 3


def bigrams(text: str) -> set[str]:
    """字符二元组。去空白后两两相邻切片，用于中英文都成立的重叠打分。"""
    cleaned = re.sub(r"\s+", "", text)
    if len(cleaned) < 2:
        return {cleaned} if cleaned else set()
    return {cleaned[index : index + 2] for index in range(len(cleaned) - 1)}


@dataclass(frozen=True, slots=True)
class MemoryRecord:
    id: str
    text: str
    created_at: float = field(default_factory=time.time)

    def line(self) -> str:
        return f"- {self.text}"


class MemoryStore(Protocol):
    """同步接口：两个实现都是「一次小读写」，做成 async 只会让每个调用点多一层 await。

    所有方法都带 ``user_id``——隔离靠签名强制，而不是靠调用点记得传。
    """

    def remember(self, text: str, *, user_id: str = ANONYMOUS) -> MemoryRecord: ...

    def recall(
        self, query: str, *, user_id: str = ANONYMOUS, limit: int = RECALL_LIMIT
    ) -> tuple[MemoryRecord, ...]: ...

    def all(self, *, user_id: str = ANONYMOUS) -> tuple[MemoryRecord, ...]: ...


def _score(
    needle: set[str], records: Sequence[MemoryRecord], limit: int
) -> tuple[MemoryRecord, ...]:
    """按二元组重叠打分取前 limit 条。两个实现共用，保证打分口径只有一份。"""
    if not needle:
        return ()
    scored: list[tuple[int, MemoryRecord]] = []
    for record in records:
        overlap = len(needle & bigrams(record.text))
        if overlap > 0:
            scored.append((overlap, record))
    # 分数相同按新旧：新记忆更可能反映当前偏好
    scored.sort(key=lambda item: (-item[0], -item[1].created_at))
    return tuple(record for _, record in scored[:limit])


class InMemoryMemoryStore:
    """进程内实现。重启即忘——演示够用，生产该用 ``MongoMemoryStore``。"""

    def __init__(self, *, max_records: int = DEFAULT_MAX_RECORDS) -> None:
        if max_records < 1:
            raise ParamError(f"max_records 必须 >= 1，收到 {max_records}")
        self._records: dict[str, list[MemoryRecord]] = {}
        self._max = max_records

    def remember(self, text: str, *, user_id: str = ANONYMOUS) -> MemoryRecord:
        cleaned = _clean(text)
        bucket = self._records.setdefault(user_id, [])
        for record in bucket:
            if record.text == cleaned:  # 同一句话记两次没有意义
                return record

        record = MemoryRecord(id=uuid.uuid4().hex, text=cleaned)
        bucket.append(record)
        # 淘汰最旧的：记忆的价值随时间衰减，最新写进来的通常最相关
        del bucket[: max(0, len(bucket) - self._max)]
        return record

    def recall(
        self, query: str, *, user_id: str = ANONYMOUS, limit: int = RECALL_LIMIT
    ) -> tuple[MemoryRecord, ...]:
        return _score(bigrams(query), self._records.get(user_id, ()), limit)

    def all(self, *, user_id: str = ANONYMOUS) -> tuple[MemoryRecord, ...]:
        return tuple(self._records.get(user_id, ()))


class MongoMemoryStore:
    """MongoDB 实现：重启不丢，且天然按用户隔离。

    为什么不复用会话那张表：会话是「这一次聊了什么」，记忆是「这个人长期偏好什么」。
    两者的生命周期、保留策略、读写频率完全不同，混在一张表里，清历史就会顺手清掉偏好。

    写失败**不吞**：调用方（工具 / 中间件）各自决定怎么处理。召回失败吞掉返回空——
    记忆是增强，不是主流程，读不到就当没有。
    """

    def __init__(
        self, collection: Collection[dict[str, Any]], *, max_records: int = DEFAULT_MAX_RECORDS
    ) -> None:
        if max_records < 1:
            raise ParamError(f"max_records 必须 >= 1，收到 {max_records}")
        self._col = collection
        self._max = max_records

    def remember(self, text: str, *, user_id: str = ANONYMOUS) -> MemoryRecord:
        cleaned = _clean(text)
        doc = self._col.find_one_and_update(
            {"user_id": user_id, "text": cleaned},
            {"$setOnInsert": {"text": cleaned, "created_at": time.time()}},
            upsert=True,
            return_document=True,
        )
        record = _from_doc(doc) if doc else MemoryRecord(id=uuid.uuid4().hex, text=cleaned)
        self._trim(user_id)
        return record

    def recall(
        self, query: str, *, user_id: str = ANONYMOUS, limit: int = RECALL_LIMIT
    ) -> tuple[MemoryRecord, ...]:
        try:
            records = self.all(user_id=user_id)
        except PyMongoError as exc:  # 记忆是增强：读不到就当没有，不要让整轮对话挂掉
            logger.warning("记忆召回失败，按空处理：%s", exc)
            return ()
        return _score(bigrams(query), records, limit)

    def all(self, *, user_id: str = ANONYMOUS) -> tuple[MemoryRecord, ...]:
        cursor = (
            self._col.find({"user_id": user_id})
            .sort("created_at", DESCENDING)
            .limit(self._max)
        )
        return tuple(_from_doc(doc) for doc in cursor)

    def _trim(self, user_id: str) -> None:
        """把超出上限的旧记录删掉。算一次 skip 比「读全量再删」省一半流量。"""
        stale = [
            doc["_id"]
            for doc in self._col.find({"user_id": user_id}, {"_id": 1})
            .sort("created_at", DESCENDING)
            .skip(self._max)
        ]
        if stale:
            self._col.delete_many({"_id": {"$in": stale}})


def _clean(text: str) -> str:
    cleaned = text.strip()
    if not cleaned:
        raise ParamError("记忆内容不能为空", hint="写成一句稳定的事实，例如「下单默认现结」")
    if len(cleaned) > MAX_LENGTH:
        raise ParamError(
            f"记忆太长了（{len(cleaned)} 字）",
            hint=f"压到 {MAX_LENGTH} 字以内，只留结论，不要贴原始数据",
        )
    return cleaned


def _from_doc(doc: dict[str, Any]) -> MemoryRecord:
    return MemoryRecord(
        id=str(doc.get("_id", "")),
        text=str(doc.get("text", "")),
        created_at=float(doc.get("created_at") or 0.0),
    )


def memory_tools(store: MemoryStore) -> list[BaseTool]:
    """两个显式入口：记住一条、按需翻一下已有的。

    读取本来每轮会自动召回一次；``read_memory`` 是给「用户问『你还记得我说过什么吗』」
    这类提问用的——自动召回按本轮提问匹配，问「你还记得吗」时它匹配不到任何东西。

    用户身份取自 ContextVar 而不是工具参数：它一旦出现在签名里，模型就有机会改写它，
    那就成了「模型可以冒用别人的记忆」。
    """

    @tool("remember")
    def remember(text: str) -> str:
        """记住用户的一条稳定偏好或长期约束（例如「下单默认现结」）。

        只在用户明确表达长期偏好时使用：库存数量、订单金额这类会变的数据不要记——
        记下来就会过期，之后每一轮都在引用错的数字。
        """
        try:
            record = store.remember(text, user_id=current_user())
        except ParamError as exc:
            return f"没记住：{exc.to_dict().get('hint') or exc.message}"
        except PyMongoError as exc:
            logger.warning("记忆写入失败：%s", exc)
            return "没记住：记忆存储暂时不可用，稍后再试"
        return f"已记住：{record.text}"

    @tool("read_memory")
    def read_memory(query: str = "", limit: int = RECALL_LIMIT) -> str:
        """翻一下长期记忆里的内容（用户问「之前说过什么」「我的偏好吗」时用）。

        不传 query 就按最近写入的顺序列；传了 query 就按关键词召回。
        """
        if limit < 1 or limit > 20:
            raise ParamError(
                f"limit 必须在 1..20 之间（收到 {limit}）",
                hint="一般用 3~5 条就够，多了会挤占上下文",
            )
        user_id = current_user()
        if query.strip():
            records = store.recall(query, user_id=user_id, limit=limit)
        else:
            records = tuple(reversed(store.all(user_id=user_id)))[:limit]
        if not records:
            return "（还没有记住任何偏好）"
        return format_memories(records)

    return [remember, read_memory]


def format_memories(records: Sequence[MemoryRecord]) -> str:
    return "\n".join(record.line() for record in records)
