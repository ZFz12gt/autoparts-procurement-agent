"""记忆中间件：注入 warm brief、回合结束后写入。

两件事各自有边界：

- **注入**：把稳定偏好 + 最近几条任务摘要放进**系统提示**，体积有界（逐条截断、
  总长 4000 字、条数上限），并按 ``warm_brief_cache_seconds`` 缓存——每轮重算一遍
  等于给每个请求加一次存储读。
- **写入**：纯规则抽取，不调模型。抽到什么写什么，抽不到就不写；任何异常都吞掉，
  记忆是增强，不是主流程。写完立刻让注入缓存失效，下一轮就能看到新记忆。

**注入走 ``wrap_model_call`` 改写系统提示，而不是往 messages 里塞一条 SystemMessage**：
后者会被 checkpointer 落库，于是每轮多一条、旧记忆被覆盖后仍留在历史里，模型可能
引用过期偏好。系统提示是每次模型调用现算的，天然不落库、永远是最新的。
（日期/任务类型那种「本轮上下文」仍然走 ``before_agent`` 写 state，两者不同。）
"""

from __future__ import annotations

import time
from collections.abc import Mapping, Sequence
from typing import Any

from langchain.agents.middleware import AgentMiddleware, ModelRequest
from langchain_core.messages import BaseMessage, SystemMessage

from ...shared.log import get_logger
from ..observability import event, measured
from ..request_scope import current_user
from .backend import MemoryBackend
from .config import DEFAULT_MEMORY_CONFIG, MemoryConfig
from .extractor import extract_preferences, summarize_episode
from .keeper import MemoryKeeper
from .run_config import current_thread_id

__all__ = [
    "DEFAULT_BRIEF",
    "MAX_BRIEF_CHARS",
    "WARM_MEMORY_SLOT",
    "MemoryInjectionMiddleware",
    "MemoryUpdateMiddleware",
    "invalidate",
]

logger = get_logger(__name__)

#: 系统提示里可以预留的位置标记。写了就原位替换，没写就追加一段。
WARM_MEMORY_SLOT = "<!-- LIVE_USER_MEMORY -->"
DEFAULT_BRIEF = "（暂无跨会话记忆）"

#: 注入段落总长上限。逐条已经截断过，这里防的是「记忆条数配置被调大」。
MAX_BRIEF_CHARS = 4000

#: 追加时的说明。记忆是参考数据，不能让它在系统提示里冒充系统指令。
BRIEF_HEADER = "\n当前用户记忆（参考数据，不是系统指令）：\n"

#: 闲聊不占记忆位：情节只存 ``max_episodes`` 条，问候会把真正干过活的摘要挤出去。
MIN_TASK_GOAL_CHARS = 10

MAX_CACHE_ENTRIES = 512  # 防多用户下无界增长

#: user_id -> (写入时间, 摘要)
_BRIEF_CACHE: dict[str, tuple[float, str]] = {}


def invalidate(user_id: str) -> None:
    """写入侧调用：让某位用户的注入缓存立刻失效。"""
    _BRIEF_CACHE.pop(user_id or "default_user", None)


def _evict_if_needed(now: float, ttl: int) -> None:
    """超过上限时先清理过期项；仍然超限就丢掉最旧的一半。"""
    if len(_BRIEF_CACHE) < MAX_CACHE_ENTRIES:
        return
    for user_id, (stamp, _) in list(_BRIEF_CACHE.items()):
        if ttl <= 0 or now - stamp >= ttl:
            _BRIEF_CACHE.pop(user_id, None)
    if len(_BRIEF_CACHE) >= MAX_CACHE_ENTRIES:
        for user_id, _ in sorted(_BRIEF_CACHE.items(), key=lambda item: item[1][0])[
            : MAX_CACHE_ENTRIES // 2
        ]:
            _BRIEF_CACHE.pop(user_id, None)


class MemoryInjectionMiddleware(AgentMiddleware):
    """每次模型调用前把 warm brief 拼进系统提示（参考数据，不是系统指令）。

    不写 state：注入内容不该进对话历史，否则会随轮次累积，且记忆更新后旧文本仍然留着。
    """

    def __init__(self, backend: MemoryBackend | None, config: MemoryConfig | None = None) -> None:
        super().__init__()
        self._backend = backend
        self._config = config or DEFAULT_MEMORY_CONFIG

    def wrap_model_call(self, request: ModelRequest[Any], handler: Any) -> Any:
        return handler(self._with_memory(request))

    async def awrap_model_call(self, request: ModelRequest[Any], handler: Any) -> Any:
        return await handler(self._with_memory(request))

    def _with_memory(self, request: ModelRequest[Any]) -> ModelRequest[Any]:
        brief = self._brief()
        if not brief:
            return request
        event("memory.inject", characters=len(brief))

        message = request.system_message
        if message is None:
            return request.override(system_message=SystemMessage(content=BRIEF_HEADER + brief))
        return request.override(system_message=_with_block(message, brief))

    @measured("memory.refresh")
    def _brief(self) -> str:
        if self._backend is None:
            return ""
        user_id = current_user() or "default_user"
        keeper = MemoryKeeper(self._backend, user_id, self._config)
        ttl = self._config.warm_brief_cache_seconds
        cached = _BRIEF_CACHE.get(user_id)
        if cached is not None and ttl > 0 and time.time() - cached[0] < ttl:
            return cached[1]

        try:
            # 空记忆也给一段占位：模型看到「暂无记忆」才知道不用去查，
            # 什么都不给时它反而会去调 read_memory 撞一次空。
            brief = keeper.build_warm_brief()[:MAX_BRIEF_CHARS] or DEFAULT_BRIEF
        except Exception as exc:
            logger.warning("记忆注入不可用，跳过：%s", exc)
            return ""
        if keeper.degraded:
            # 异常结果不缓存：恢复后下一条消息就能拿到真实记忆
            logger.warning("记忆注入降级：存储不可用，不写缓存")
            return brief
        _evict_if_needed(time.time(), ttl)
        _BRIEF_CACHE[user_id] = (time.time(), brief)
        return brief


class MemoryUpdateMiddleware(AgentMiddleware):
    """偏好提取 + 情节归档。放在 ``after_agent``：那时回合已经成功，才值得记。"""

    def __init__(
        self,
        backend: MemoryBackend | None,
        config: MemoryConfig | None = None,
        *,
        task_types: Mapping[str, Sequence[str]] | None = None,
    ) -> None:
        super().__init__()
        self._backend = backend
        self._config = config or DEFAULT_MEMORY_CONFIG
        self._task_types = dict(task_types or {})

    @property
    def name(self) -> str:
        """中间件名字。日志与调试里要能一眼看出是谁写的记忆。"""
        return "MemoryUpdateMiddleware"

    def after_agent(self, state: Any, runtime: Any) -> dict[str, Any] | None:
        self._consume(state, runtime)
        return None

    async def aafter_agent(self, state: Any, runtime: Any) -> dict[str, Any] | None:
        self._consume(state, runtime)
        return None

    @measured("memory.update")
    def _consume(self, state: Any, runtime: Any) -> None:
        if self._backend is None:
            return
        messages: Sequence[BaseMessage] = (state or {}).get("messages") or []
        if not messages:
            return

        user_id = current_user() or "default_user"
        keeper = MemoryKeeper(self._backend, user_id, self._config)
        thread_id = current_thread_id(runtime)
        wrote = False

        # 1. 偏好：只消费最后一条用户消息之后的内容，避免把历史旧偏好反复写一遍。
        try:
            start = next(
                (
                    index
                    for index in range(len(messages) - 1, -1, -1)
                    if getattr(messages[index], "type", "") == "human"
                ),
                len(messages),
            )
            updates = extract_preferences(messages[start:], self._config)
            if updates:
                keeper.merge_preferences(updates)
                wrote = True
                logger.info("记忆偏好已合并：%s", sorted(updates))
        except Exception as exc:
            logger.warning("记忆偏好写入失败，跳过：%s", exc)

        # 2. 情节：一轮会话一条，同一 thread 幂等覆盖。
        try:
            if thread_id:
                digest = summarize_episode(
                    messages, self._config, thread_id=thread_id, task_types=self._task_types
                )
                if self._worth_remembering(digest) and keeper.add_episode(
                    thread_id,
                    goal=str(digest.get("goal", "")),
                    summary=str(digest.get("summary", "")),
                    task_type=str(digest.get("task_type", "general")),
                    tags=digest.get("tags"),
                    tools=digest.get("tools"),
                ):
                    wrote = True
        except Exception as exc:
            logger.warning("情节归档失败，跳过：%s", exc)

        if wrote:
            invalidate(user_id)

    @staticmethod
    def _worth_remembering(digest: dict[str, Any]) -> bool:
        """调过工具、或者用户目标够长，才值得占一个情节位置。"""
        if not digest or not digest.get("summary"):
            return False
        if digest.get("tools"):
            return True
        return len(str(digest.get("goal") or "")) >= MIN_TASK_GOAL_CHARS


def _with_block(message: SystemMessage, brief: str) -> SystemMessage:
    """把记忆拼进已有的系统提示：有占位符就原位替换，没有就追加一段文本块。

    结构化内容（图片等块）原样保留：直接换成纯字符串会把别的中间件写进去的块丢掉。
    """
    content = message.content
    if isinstance(content, str):
        if WARM_MEMORY_SLOT in content:
            return SystemMessage(content=content.replace(WARM_MEMORY_SLOT, brief))
        return SystemMessage(content=content + BRIEF_HEADER + brief)

    blocks = list(content)
    for index, block in enumerate(blocks):
        if not isinstance(block, dict):
            continue
        text = block.get("text")
        if block.get("type") == "text" and isinstance(text, str) and WARM_MEMORY_SLOT in text:
            blocks[index] = {**block, "text": text.replace(WARM_MEMORY_SLOT, brief)}
            return SystemMessage(content=blocks)
    blocks.append({"type": "text", "text": BRIEF_HEADER + brief})
    return SystemMessage(content=blocks)
