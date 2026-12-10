"""产物（artifact）：Agent 生成的文件，以及它们的存放与取回。

为什么要有独立一层：模型「生成一份报告」在对话里只是一句话，用户拿不到东西。
产物必须有 **id** 才能被下载、被引用、被审计（谁在什么时候下了一个文件）。

为什么存内存而不落盘：
- 这些文件来自一次对话，生命周期本来就跟着会话；
- 落盘就要处理清理、配额、路径穿越、并发写——这些都不是这个项目要演的东西。
代价写在 README 的已知边界里：进程重启就没了。
"""

from __future__ import annotations

import time
import uuid
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Protocol

from ..shared.errors import BusinessError, ParamError

__all__ = [
    "MAX_ARTIFACTS",
    "MAX_BYTES",
    "Artifact",
    "ArtifactStore",
    "InMemoryArtifactStore",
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
    content: bytes
    created_at: float = field(default_factory=time.time)

    @property
    def size(self) -> int:
        return len(self.content)

    def to_payload(self) -> dict[str, object]:
        """给模型和前端看的摘要。故意**不含**内容：信封有预算，正文也不该进上下文。"""
        return {
            "id": self.id,
            "filename": self.filename,
            "mediaType": self.media_type,
            "size": self.size,
            "downloadUrl": f"/api/artifacts/{self.id}",
        }


class ArtifactStore(Protocol):
    """产物的存与取。形状和 ``ConversationStore`` 一致：进、出、列。"""

    def put(self, filename: str, media_type: str, content: bytes) -> Artifact: ...

    def get(self, artifact_id: str) -> Artifact: ...

    def list(self) -> list[Artifact]: ...


class InMemoryArtifactStore:
    """进程内产物库，FIFO 淘汰。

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
        if not content:
            raise ParamError("产物内容为空", hint="生成前先确认要写的内容非空")
        if len(content) > MAX_BYTES:
            raise ParamError(
                f"产物过大（{len(content)} 字节，上限 {MAX_BYTES}）",
                hint="把内容拆成多份，或只导出用户要的那几列",
            )
        artifact = Artifact(
            id=uuid.uuid4().hex[:12],
            filename=filename,
            media_type=media_type,
            content=content,
            created_at=self._clock(),
        )
        self._items.append(artifact)
        while len(self._items) > self._max:
            self._items.popleft()
        return artifact

    def get(self, artifact_id: str) -> Artifact:
        for item in self._items:
            if item.id == artifact_id:
                return item
        raise BusinessError(
            f"产物 {artifact_id} 不存在",
            hint="产物只保留最近若干份；重新生成一次即可",
        )

    def list(self) -> list[Artifact]:
        return list(self._items)
