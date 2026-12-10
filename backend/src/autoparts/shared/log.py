"""结构化日志：全链路可追踪，不靠字符串拼接。

设计约束：
1. 输出是 JSON Lines，一条日志一行，便于采集侧直接解析，不需要正则。
2. 请求上下文用 contextvars 传递：async 任务间天然隔离，不需要手动透传参数。
3. 第三方库（httpx / uvicorn / pymongo）的日志经 ProcessorFormatter 走同一套
   字段，否则排障时会看到两种格式混在一起。
4. 本模块只负责「怎么写日志」，不做埋点聚合，也不决定业务上该记什么。
"""

from __future__ import annotations

import logging
import sys
import uuid
from collections.abc import Iterator
from contextlib import contextmanager

import structlog
from structlog.typing import Processor

from .errors import ConfigError

__all__ = [
    "bind_context",
    "clear_context",
    "configure_logging",
    "get_logger",
    "new_request_id",
    "request_context",
]

#: 这些字段由处理器自动补齐，业务侧不需要也不应该手动传。
_RESERVED = frozenset({"event", "level", "logger", "timestamp", "request_id"})

#: 与 structlog 共用的预处理链。foreign_pre_chain 复用同一份，
#: 保证第三方库日志和业务日志字段完全一致。
_SHARED_PROCESSORS: list[Processor] = [
    structlog.contextvars.merge_contextvars,
    structlog.stdlib.add_log_level,
    structlog.stdlib.add_logger_name,
    structlog.processors.TimeStamper(fmt="iso", utc=True),
    structlog.processors.StackInfoRenderer(),
    structlog.processors.format_exc_info,
]


def new_request_id() -> str:
    """生成一次请求的追踪 ID。"""
    return f"req_{uuid.uuid4().hex[:16]}"


def configure_logging(level: str = "INFO", *, stream: object | None = None) -> None:
    """配置全局日志。启动时调用一次，重复调用不会叠加 handler。"""
    resolved = logging.getLevelName(level.upper())
    if not isinstance(resolved, int):
        raise ConfigError(
            f"日志级别 {level!r} 非法",
            hint="可选值：DEBUG / INFO / WARNING / ERROR",
        )

    structlog.configure(
        processors=[
            *_SHARED_PROCESSORS,
            structlog.stdlib.ProcessorFormatter.wrap_for_formatter,
        ],
        logger_factory=structlog.stdlib.LoggerFactory(),
        wrapper_class=structlog.stdlib.BoundLogger,
        cache_logger_on_first_use=True,
    )

    formatter = structlog.stdlib.ProcessorFormatter(
        processor=structlog.processors.JSONRenderer(sort_keys=True),
        foreign_pre_chain=_SHARED_PROCESSORS,
    )
    handler = logging.StreamHandler(stream or sys.stdout)  # type: ignore[arg-type]
    handler.setFormatter(formatter)

    root = logging.getLogger()
    # 先清再装：uvicorn / pytest 可能已经挂过 handler，叠加会导致一条日志打两次
    root.handlers.clear()
    root.addHandler(handler)
    root.setLevel(resolved)


def get_logger(name: str) -> structlog.stdlib.BoundLogger:
    """取一个绑定了名字的 logger。"""
    return structlog.stdlib.get_logger(name)


def bind_context(**fields: object) -> None:
    """把字段绑定到当前 async 上下文，之后所有日志自动带上。"""
    reserved = _RESERVED.intersection(fields)
    if reserved:
        raise ValueError(f"这些字段由日志层自动填充，不要手动绑定：{sorted(reserved)}")
    structlog.contextvars.bind_contextvars(**fields)


def clear_context() -> None:
    """清空当前上下文的绑定字段。

    注意：clear 之后，包含它的外层 bind 也一并失效。需要嵌套语义时用
    ``request_context``，它按 key 精确解绑。
    """
    structlog.contextvars.clear_contextvars()


@contextmanager
def request_context(
    request_id: str | None = None,
    **fields: object,
) -> Iterator[str]:
    """请求级上下文：进入时绑定 request_id，退出时精确恢复之前的状态，支持嵌套。"""
    rid = request_id or new_request_id()
    # 用 bound_contextvars 而不是 bind + unbind：后者只删 key，嵌套时会把外层的
    # request_id 一起删掉，导致「外层日志丢了追踪 ID」这种很难查的问题。
    with structlog.contextvars.bound_contextvars(request_id=rid, **fields):
        yield rid
