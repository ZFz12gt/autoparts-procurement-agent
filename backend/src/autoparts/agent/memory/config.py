"""记忆参数。

只依赖标准库：记忆层要能在没有 pymongo / langchain 的环境里单独测。

参数全部来自 ``Settings``（也就是环境变量），走一处配置：
改 ``MEMORY_MAX_EPISODES`` 这种环境变量就能调，不需要改代码、也不会出现
「一半参数在 yaml、一半在 env」的双份真相。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:  # pragma: no cover - 只为类型检查，运行时不 import
    from ...settings import Settings

__all__ = ["DEFAULT_MEMORY_CONFIG", "MemoryConfig"]


@dataclass(frozen=True, slots=True)
class MemoryConfig:
    """记忆参数。每一项都对应一个有默认值、可被环境变量覆盖的旋钮。"""

    # --- 注入（warm 段落）---
    warm_episode_days: int = 7
    max_warm_episodes: int = 5
    warm_brief_chars: int = 160
    warm_brief_cache_seconds: int = 60

    # --- 写入 ---
    episode_summary_chars: int = 400
    max_episodes: int = 200
    max_notes: int = 20
    max_recent_queries: int = 5
    max_recent_suppliers: int = 10

    # --- 工具 ---
    retrieval_k: int = 5
    tools_enabled: bool = True
    #: 单条 remember 的内容上限。记忆越长越像日志，日志该进数据库不该进上下文。
    max_note_chars: int = 200

    @classmethod
    def from_settings(cls, settings: Settings) -> MemoryConfig:
        return cls(
            warm_episode_days=settings.memory_warm_episode_days,
            max_warm_episodes=settings.memory_max_warm_episodes,
            warm_brief_chars=settings.memory_warm_brief_chars,
            warm_brief_cache_seconds=settings.memory_warm_cache_seconds,
            episode_summary_chars=settings.memory_episode_summary_chars,
            max_episodes=settings.memory_max_episodes,
            max_recent_queries=settings.memory_max_recent_queries,
            max_recent_suppliers=settings.memory_max_recent_suppliers,
            retrieval_k=settings.memory_retrieval_k,
            tools_enabled=settings.memory_tools_enabled,
            max_note_chars=settings.memory_max_note_chars,
        )


DEFAULT_MEMORY_CONFIG = MemoryConfig()
