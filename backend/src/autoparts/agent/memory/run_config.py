"""从运行中的图读配置（``Runtime`` 上没有 config，只有 ``get_config()`` 有）。"""

from __future__ import annotations

from typing import Any


def current_thread_id(runtime: Any = None) -> str:
    """当前会话线程 ID。拿不到就返回空串（情节摘要依赖它，空串就不写）。"""
    raw: Any = {}
    try:
        from langgraph.config import get_config

        raw = get_config()
    except (ImportError, RuntimeError):
        # 兼容直接调用中间件的单测 / 老版本
        raw = getattr(runtime, "config", {})
    configurable = raw.get("configurable") if isinstance(raw, dict) else None
    value = configurable.get("thread_id") if isinstance(configurable, dict) else None
    return str(value) if value is not None else ""
