"""记忆存储后端：命名空间 + 键值 + 扫描。

为什么记忆层不直接吃 ``MongoMemoryStore`` 那种「一条偏好一行」的表：
一个用户的记忆其实是三类东西——偏好字典、显式备注、情节摘要。它们的读写方式不同
（偏好整份覆盖、备注按 key 去重、情节按线程幂等），用一张扁平表存，合并逻辑就会
从 keeper 漏到每个调用点。这里只提供最小的 ``get/put/search/delete``，把「怎么合并」
留在 keeper 一处。

两种实现：
- ``InMemoryBackend``：进程内，重启即忘，演示与单测用；
- ``MongoBackend``：落 MongoDB，重启不丢，且天然按命名空间（含用户 ID）隔离。
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass
from typing import Any, Protocol

from ...shared.log import get_logger
from .namespaces import PREFERENCES_KEY, preferences_ns

__all__ = [
    "InMemoryBackend",
    "MemoryBackend",
    "MemoryEntry",
    "MongoBackend",
    "migrate_legacy_memories",
]

logger = get_logger(__name__)

Namespace = tuple[str, ...]


@dataclass(frozen=True, slots=True)
class MemoryEntry:
    """一条记忆文档。``key`` 在命名空间内唯一。"""

    namespace: Namespace
    key: str
    value: Any


class MemoryBackend(Protocol):
    """记忆存储的最小接口。同步：都是「一条文档的小读写」，异步只会多一层 await。"""

    def get(self, namespace: Namespace, key: str) -> MemoryEntry | None: ...

    def put(self, namespace: Namespace, key: str, value: Any) -> None: ...

    def search(self, namespace: Namespace, *, limit: int = 100) -> list[MemoryEntry]: ...

    def delete(self, namespace: Namespace, key: str) -> None: ...


class InMemoryBackend:
    """进程内实现。"""

    def __init__(self) -> None:
        self._docs: dict[Namespace, dict[str, Any]] = {}

    def get(self, namespace: Namespace, key: str) -> MemoryEntry | None:
        bucket = self._docs.get(tuple(namespace))
        if bucket is None or key not in bucket:
            return None
        return MemoryEntry(tuple(namespace), key, bucket[key])

    def put(self, namespace: Namespace, key: str, value: Any) -> None:
        self._docs.setdefault(tuple(namespace), {})[key] = value

    def search(self, namespace: Namespace, *, limit: int = 100) -> list[MemoryEntry]:
        bucket = self._docs.get(tuple(namespace)) or {}
        items = list(bucket.items())[:limit]
        return [MemoryEntry(tuple(namespace), key, value) for key, value in items]

    def delete(self, namespace: Namespace, key: str) -> None:
        bucket = self._docs.get(tuple(namespace))
        if bucket is not None:
            bucket.pop(key, None)


def _doc_id(namespace: Namespace, key: str) -> str:
    """文档主键：命名空间 + key。用户 ID 在命名空间里，所以天然隔离。"""
    return "/".join(namespace) + "|" + key


class MongoBackend:
    """MongoDB 实现。文档结构：

    {_id, namespace: [..], key, value, updated_at}
    """

    def __init__(self, collection: Any) -> None:
        self._col = collection

    def get(self, namespace: Namespace, key: str) -> MemoryEntry | None:
        doc = self._col.find_one({"_id": _doc_id(namespace, key)})
        return _entry_of(doc) if doc else None

    def put(self, namespace: Namespace, key: str, value: Any) -> None:
        self._col.update_one(
            {"_id": _doc_id(namespace, key)},
            {
                "$set": {
                    "namespace": list(namespace),
                    "key": key,
                    "value": value,
                    "updated_at": time.time(),
                }
            },
            upsert=True,
        )

    def search(self, namespace: Namespace, *, limit: int = 100) -> list[MemoryEntry]:
        cursor = self._col.find({"namespace": list(namespace)}).limit(limit)
        return [entry for entry in (_entry_of(doc) for doc in cursor) if entry is not None]

    def delete(self, namespace: Namespace, key: str) -> None:
        self._col.delete_one({"_id": _doc_id(namespace, key)})


def _entry_of(doc: Any) -> MemoryEntry | None:
    if not isinstance(doc, dict):
        return None
    namespace = tuple(str(part) for part in (doc.get("namespace") or ()))
    key = str(doc.get("key") or "")
    if not namespace or not key:
        return None
    return MemoryEntry(namespace, key, doc.get("value"))


# ---------------------------------------------------------------- 旧数据迁移

_LEGACY_FILTER: dict[str, Any] = {"text": {"$exists": True}, "namespace": {"$exists": False}}


def migrate_legacy_memories(collection: Any, *, limit: int = 20) -> int:
    """把「一条偏好一行」的旧记忆并进偏好字典的 notes，返回迁移条数。

    旧版把每条记忆存成 ``{user_id, text, created_at}``。新版按文档存（偏好 + 情节），
    不迁移的话用户会**静默丢掉**以前记过的东西——这正是「记忆」最不能接受的行为。
    迁移是幂等的：已存在同内容的 note 不会重复写入。
    """
    try:
        legacy = list(collection.find(_LEGACY_FILTER))
    except Exception as exc:  # 记忆是增强：迁移失败记 WARNING，不拦住启动
        logger.warning("旧记忆迁移失败（读取）：%s", exc)
        return 0

    migrated = 0
    for doc in legacy:
        user_id = str(doc.get("user_id") or "")
        text = str(doc.get("text") or "").strip()
        namespace = preferences_ns(user_id)
        if text:
            existing = collection.find_one({"_id": _doc_id(namespace, PREFERENCES_KEY)})
            value = dict((existing or {}).get("value") or {})
            notes = [note for note in (value.get("notes") or []) if isinstance(note, dict)]
            if not any(note.get("content") == text for note in notes):
                notes.insert(
                    0,
                    {
                        "key": _slug(text),
                        "content": text,
                        "kind": "semantic",
                        "created_at": str(doc.get("created_at") or ""),
                    },
                )
                value["notes"] = notes[:limit]
                collection.update_one(
                    {"_id": _doc_id(namespace, PREFERENCES_KEY)},
                    {
                        "$set": {
                            "namespace": list(namespace),
                            "key": PREFERENCES_KEY,
                            "value": value,
                            "updated_at": time.time(),
                        }
                    },
                    upsert=True,
                )
                migrated += 1
        collection.delete_one({"_id": doc.get("_id")})
    if migrated:
        logger.info("旧记忆已迁移：%s 条", migrated)
    return migrated


def _slug(text: str, limit: int = 40) -> str:
    safe = re.sub(r"\s+", "_", (text or "").strip())
    return safe[:limit].strip("_") or "note"
