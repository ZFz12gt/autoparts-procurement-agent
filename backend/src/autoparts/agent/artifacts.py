"""产物（artifact）：Agent 生成的文件，以及它们的存放与取回。

为什么要有独立一层：模型「生成一份报告」在对话里只是一句话，用户拿不到东西。
产物必须有 **id** 才能被下载、被引用、被审计（谁在什么时候下了一个文件）。

两种实现，差别只在重启之后：
- ``InMemoryArtifactStore``：FIFO 淘汰，进程一重启所有下载链接就 404（演示够用）；
- ``MongoArtifactStore``：落库，重启/多副本都不丢。

两边都**按用户隔离**：产物是「这个人生成的文件」，不按用户过滤等于让任何人列出别人的下载。
身份走 ``request_scope.current_user()`` 而不是入参——跟记忆层同一个理由：入参是模型能改的。
"""

from __future__ import annotations

import time
import uuid
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Protocol
from urllib.parse import quote

from bson import Binary
from pymongo import ASCENDING
from pymongo.collection import Collection

from ..shared.errors import BusinessError, ParamError
from .request_scope import current_user

__all__ = [
    "MAX_ARTIFACTS",
    "MAX_BYTES",
    "Artifact",
    "ArtifactStore",
    "InMemoryArtifactStore",
    "MongoArtifactStore",
]

#: 一次生成的内容上限。再大就不是「报告」而是「数据导出」，该走别的通道。
MAX_BYTES = 1_000_000

#: 保留多少个产物。满了淘汰最旧的：不设上限的缓存迟早把内存吃干净。
MAX_ARTIFACTS = 50


@dataclass(frozen=True, slots=True)
class Artifact:
    """一个可下载的文件。``content`` 只在进程内传，不会进 SSE 或信封。"""

    id: str
    filename: str
    media_type: str
    content: bytes = b""
    created_at: float = field(default_factory=time.time)
    #: 归属用户。空字符串是匿名（没设请求上下文时）
    owner: str = ""
    #: 内容长度。列表接口**不取正文**（50 份 × 1MB 全读进来没有意义），
    #: 所以大小得单独存：不能从空的 content 推，那会把大小的报成 0。
    size_bytes: int | None = None

    @property
    def size(self) -> int:
        return len(self.content) if self.size_bytes is None else self.size_bytes

    def to_payload(self) -> dict[str, object]:
        """给模型和前端看的摘要。故意**不含**内容：信封有预算，正文也不该进上下文。"""
        return {
            "id": self.id,
            "filename": self.filename,
            "mediaType": self.media_type,
            "size": self.size,
            "downloadUrl": self._url(),
        }

    def _url(self) -> str:
        """下载地址。带上归属用户，否则按用户隔离之后这个链接自己就打不开了。

        这不是鉴权（本项目里 ``user_id`` 一直是客户端提供的，见 request_scope 的说明）：
        它只是让「同一个链接」还能定位到同一个人。前端直接把``downloadUrl`` 拿去用，
        所以把参数拼在这里，前端不用改。
        """
        base = f"/api/artifacts/{self.id}"
        return f"{base}?user_id={quote(self.owner, safe='')}" if self.owner else base


class ArtifactStore(Protocol):
    """产物的存与取。形状和 ``ConversationStore`` 一致：进、出、列。"""

    def put(self, filename: str, media_type: str, content: bytes) -> Artifact: ...

    def get(self, artifact_id: str) -> Artifact: ...

    def list(self) -> list[Artifact]: ...


class InMemoryArtifactStore:
    """进程内产物库，按用户 FIFO 淘汰。

    ``get`` 找不到时抛 ``BusinessError`` 而不是返回 None：调用方只有两个（下载路由、
    前端轮询），它们都必须给出「东西没了」的明确回应，返回 None 只会让调用方多写一层判断。
    """

    def __init__(
        self,
        max_items: int = MAX_ARTIFACTS,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._max = max_items
        self._clock = clock
        self._items: deque[Artifact] = deque()

    def put(self, filename: str, media_type: str, content: bytes) -> Artifact:
        _check_content(content)
        owner = current_user()
        artifact = Artifact(
            id=_new_id(),
            filename=filename,
            media_type=media_type,
            content=content,
            created_at=self._clock(),
            owner=owner,
        )
        self._items.append(artifact)
        # 按**用户**淘汰：全局淘汰会让一个用户的热度把别人的文件删了
        mine = [item for item in self._items if item.owner == owner]
        for stale in mine[: max(0, len(mine) - self._max)]:
            self._items.remove(stale)
        return artifact

    def get(self, artifact_id: str) -> Artifact:
        owner = current_user()
        for item in self._items:
            if item.id == artifact_id and item.owner == owner:
                return item
        raise _missing(artifact_id)

    def list(self) -> list[Artifact]:
        owner = current_user()
        return [item for item in self._items if item.owner == owner]


class MongoArtifactStore:
    """MongoDB 产物库：重启不丢，多副本读到同一份。

    为什么不用 GridFS：单个产物上限 ``MAX_BYTES``（1MB），远低于文档 16MB 上限，
    直接一个 ``Binary`` 字段就够了。为「可能很大」提前上 GridFS，换来的是一套
    chunks 表与额外的读写步骤，而这里的上限是写死的。

    保留策略和内存版一致（每用户最近 ``MAX_ARTIFACTS`` 份）。为什么不像记忆那样用
    TTL 索引：TTL 是后台线程扫的，用户会看到「文件莫名其妙没了」而没有任何提示；
    按条数淘汰至少和内存版行为一样，换实现不会换语义。
    """

    def __init__(
        self,
        collection: Collection[dict[str, Any]],
        *,
        max_items: int = MAX_ARTIFACTS,
        clock: Callable[[], float] = time.time,
    ) -> None:
        if max_items < 1:
            raise ParamError(f"max_items 必须 >= 1，收到 {max_items}")
        self._col = collection
        self._max = max_items
        self._clock = clock

    def put(self, filename: str, media_type: str, content: bytes) -> Artifact:
        _check_content(content)
        artifact = Artifact(
            id=_new_id(),
            filename=filename,
            media_type=media_type,
            content=content,
            created_at=self._clock(),
            owner=current_user(),
        )
        self._col.insert_one(
            {
                "_id": artifact.id,
                "owner": artifact.owner,
                "filename": artifact.filename,
                "media_type": artifact.media_type,
                "size": artifact.size,
                "created_at": artifact.created_at,
                "content": Binary(content),
            }
        )
        self._trim(artifact.owner)
        return artifact

    def get(self, artifact_id: str) -> Artifact:
        # 按 owner 一起查：不存在和「不是你的」返回同一句话，不暴露别人的 id 是否有效
        doc = self._col.find_one({"_id": artifact_id, "owner": current_user()})
        if doc is None:
            raise _missing(artifact_id)
        return _from_doc(doc)

    def list(self) -> list[Artifact]:
        cursor = self._col.find({"owner": current_user()}, {"content": 0}).sort(
            [("created_at", ASCENDING), ("_id", ASCENDING)]
        )
        return [_from_doc(doc) for doc in cursor]

    def _trim(self, owner: str) -> None:
        """淘汰最旧的。先只取 _id：为了数个数把正文全读回来没道理。"""
        keys = [
            doc["_id"]
            for doc in self._col.find({"owner": owner}, {"_id": 1}).sort(
                [("created_at", ASCENDING), ("_id", ASCENDING)]
            )
        ]
        extra = len(keys) - self._max
        if extra > 0:
            self._col.delete_many({"_id": {"$in": keys[:extra]}})


def _check_content(content: bytes) -> None:
    """两个实现共用同一份校验：一边收一边不收，就是一边能传 2MB 一边报错。"""
    if not content:
        raise ParamError("产物内容为空", hint="生成前先确认要写的内容非空")
    if len(content) > MAX_BYTES:
        raise ParamError(
            f"产物过大（{len(content)} 字节，上限 {MAX_BYTES}）",
            hint="把内容拆成多份，或只导出用户要的那几列",
        )


def _new_id() -> str:
    return uuid.uuid4().hex[:12]


def _missing(artifact_id: str) -> BusinessError:
    return BusinessError(
        f"产物 {artifact_id} 不存在",
        hint="产物只保留最近若干份；重新生成一次即可",
    )


def _from_doc(doc: dict[str, Any]) -> Artifact:
    """文档 → Artifact。列表查询没取正文，所以大小从 ``size`` 字段读。"""
    raw = doc.get("content")
    content = bytes(raw) if raw is not None else b""
    return Artifact(
        id=doc["_id"],
        filename=doc["filename"],
        media_type=doc["media_type"],
        content=content,
        created_at=float(doc["created_at"]),
        owner=doc["owner"],
        size_bytes=None if raw is not None else int(doc.get("size") or 0),
    )
