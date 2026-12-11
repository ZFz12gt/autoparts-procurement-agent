"""用户记忆：偏好字典 + 情节摘要，两者按需注入系统提示。

对外只有三样东西：
- ``MemoryBackend``（存哪）—— 内存 / MongoDB 两种实现；
- ``MemoryKeeper``（怎么合并、怎么检索、注入什么）—— 唯一写合并规则的地方；
- ``memory_tools`` / 中间件（给模型和图的接口）。

本包不依赖 langchain / pymongo 的核心模块：只 import 了 ``langchain_core`` 的
消息与 tool 类型，存储用 ``MemoryBackend`` 协议，所以可以单独测。
"""

from .backend import (
    InMemoryBackend,
    MemoryBackend,
    MemoryEntry,
    MongoBackend,
    migrate_legacy_memories,
)
from .config import DEFAULT_MEMORY_CONFIG, MemoryConfig
from .extractor import extract_preferences, summarize_episode
from .keeper import STABLE_PREFERENCE_KEYS, MemoryKeeper, bigrams
from .middlewares import (
    MemoryInjectionMiddleware,
    MemoryUpdateMiddleware,
    invalidate,
)
from .namespaces import (
    EPISODIC,
    PROCEDURAL,
    SEMANTIC_KINDS,
    episodic_ns,
    org_policies_ns,
    preferences_ns,
)
from .prompts import MEMORY_USAGE_PROMPT
from .run_config import current_thread_id
from .tools import memory_tools

__all__ = [
    "DEFAULT_MEMORY_CONFIG",
    "EPISODIC",
    "MEMORY_USAGE_PROMPT",
    "PROCEDURAL",
    "SEMANTIC_KINDS",
    "STABLE_PREFERENCE_KEYS",
    "InMemoryBackend",
    "MemoryBackend",
    "MemoryConfig",
    "MemoryEntry",
    "MemoryInjectionMiddleware",
    "MemoryKeeper",
    "MemoryUpdateMiddleware",
    "MongoBackend",
    "bigrams",
    "current_thread_id",
    "episodic_ns",
    "extract_preferences",
    "invalidate",
    "memory_tools",
    "migrate_legacy_memories",
    "org_policies_ns",
    "preferences_ns",
    "summarize_episode",
]
