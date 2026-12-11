"""长期记忆：跨会话记住稳定的偏好和事实。

记什么、不记什么，是这个模块唯一重要的事：
- **记**：稳定偏好（「下单默认现结」「优先曼牌」）、长期约束（「供应商 4 号不要再用了」）；
- **不记**：一次性的业务数据（库存数量、订单金额）。它们会过期，记下来就是给未来埋雷。

所以写入走一个显式工具（``remember``），提示词里明说只记稳定事实；读取则是自动的：
每轮开始按提问做一次关键词召回，命中的记忆注入上下文。

召回用字符二元组（bigram）重叠打分，不用向量：
- 中文没有空格，按词切要先有分词器；二元组不需要，且对「刹车片/刹车总泵」这种共享前缀很敏感；
- 记忆总量有上限（几百条），线性打分是微秒级；
- 不用向量库就不用管 embedding 模型、维度、冷启动——这些在面试里加分，在生产里是负担。
真到几万条再换，那时也该先问「为什么要记这么多」。
"""

from __future__ import annotations

import re
import time
import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Protocol

from langchain_core.tools import BaseTool, tool

from ..shared.errors import ParamError

__all__ = [
    "InMemoryMemoryStore",
    "MemoryRecord",
    "MemoryStore",
    "bigrams",
    "memory_tools",
]

#: 一条记忆最长多少字。记忆越长越像日志，而日志该进数据库不该进上下文。
MAX_LENGTH = 200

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
    """同步接口：内存实现是纯计算，做成 async 只会让每个调用点多一层 await。"""

    def remember(self, text: str) -> MemoryRecord: ...

    def recall(self, query: str, *, limit: int = RECALL_LIMIT) -> tuple[MemoryRecord, ...]: ...

    def all(self) -> tuple[MemoryRecord, ...]: ...


class InMemoryMemoryStore:
    """进程内实现。重启即忘——面试演示够用，生产该换持久化存储。"""

    def __init__(self, *, max_records: int = 200) -> None:
        self._records: list[MemoryRecord] = []
        self._max = max_records

    def remember(self, text: str) -> MemoryRecord:
        cleaned = text.strip()
        if not cleaned:
            raise ParamError("记忆内容不能为空", hint="写成一句稳定的事实，例如「下单默认现结」")
        if len(cleaned) > MAX_LENGTH:
            raise ParamError(
                f"记忆太长了（{len(cleaned)} 字）",
                hint=f"压到 {MAX_LENGTH} 字以内，只留结论，不要贴原始数据",
            )

        for record in self._records:
            if record.text == cleaned:  # 同一句话记两次没有意义
                return record

        record = MemoryRecord(id=uuid.uuid4().hex, text=cleaned)
        self._records.append(record)
        if len(self._records) > self._max:
            # 淘汰最旧的：记忆的价值随时间衰减，最新写进来的通常最相关
            self._records.pop(0)
        return record

    def recall(self, query: str, *, limit: int = RECALL_LIMIT) -> tuple[MemoryRecord, ...]:
        needle = bigrams(query)
        if not needle:
            return ()

        scored: list[tuple[int, MemoryRecord]] = []
        for record in self._records:
            overlap = len(needle & bigrams(record.text))
            if overlap > 0:
                scored.append((overlap, record))

        # 分数相同按新旧：新记忆更可能反映当前偏好
        scored.sort(key=lambda item: (-item[0], -item[1].created_at))
        return tuple(record for _, record in scored[:limit])

    def all(self) -> tuple[MemoryRecord, ...]:
        return tuple(self._records)


def memory_tools(store: MemoryStore) -> list[BaseTool]:
    """两个显式入口：记住一条、按需翻一下已有的。

    读取本来每轮会自动召回一次；``read_memory`` 是给「用户问『你还记得我说过什么吗』」
    这类提问用的——自动召回按本轮提问匹配，问「你还记得吗」时它匹配不到任何东西。
    """

    @tool("remember")
    def remember(text: str) -> str:
        """记住用户的一条稳定偏好或长期约束（例如「下单默认现结」）。

        只在用户明确表达长期偏好时使用：库存数量、订单金额这类会变的数据不要记——
        记下来就会过期，之后每一轮都在引用错的数字。
        """
        try:
            record = store.remember(text)
        except ParamError as exc:
            return f"没记住：{exc.to_dict().get('hint') or exc.message}"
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
        if query.strip():
            records = store.recall(query, limit=limit)
        else:
            records = tuple(reversed(store.all()))[:limit]
        if not records:
            return "（还没有记住任何偏好）"
        return format_memories(records)

    return [remember, read_memory]


def format_memories(records: Sequence[MemoryRecord]) -> str:
    return "\n".join(record.line() for record in records)
