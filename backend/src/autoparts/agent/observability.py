"""埋点出口：一条结构化事件 + 一个计时代替手写日志。

为什么单独一个模块，而不是继续在业务里写 ``logger.info("xx=%s", n)``：

- **字段要能被聚合**。``logger.info("memory.inject", characters=12)`` 出来的是一行
  带字段的 JSON，采集侧可以直接按 ``event`` 分组、对 ``characters`` 求分布；
  而 ``logger.info("memory injected: %s", 12)`` 只能靠正则在文本里捞。
- **计时是同一个形状**。``@measured("skills.read")`` 统一记 ``duration_ms`` 与 ``ok``，
  不用每个函数自己 ``perf_counter`` 起两次、还要记得异常路径也记一笔。

Langfuse 是**可选**的：没有 ``LANGFUSE_PUBLIC_KEY`` / ``LANGFUSE_SECRET_KEY``，或者
没装 ``langfuse`` 包，就返回空列表、只留日志——埋点不能变成启动依赖。
"""

from __future__ import annotations

import importlib
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from functools import wraps
from typing import Any, TypeVar

from ..shared.log import get_logger

__all__ = ["event", "langfuse_callbacks", "measured", "timed"]

logger = get_logger(__name__)

F = TypeVar("F", bound=Callable[..., Any])

#: structlog 自动补齐的字段，业务侧传进来会被覆盖/报重复，所以直接丢掉。
_RESERVED = frozenset({"event", "level", "logger", "timestamp", "request_id"})


def event(name: str, **fields: Any) -> None:
    """记一条带字段的事件。``name`` 用 ``域.动作`` 的形式（``memory.inject``）。

    字段名用英文小写（``characters``/``duration_ms``）而不是中文：字段名会进指标
    标签，采集侧对非 ASCII 的标签名支持并不统一。
    """
    payload = {key: value for key, value in fields.items() if key not in _RESERVED}
    logger.info(name, **payload)


@contextmanager
def timed(name: str) -> Iterator[None]:
    """给一段代码计时，退出时无论成败都记一条。配合 ``with`` 用。"""
    started = time.perf_counter()
    ok = False
    try:
        yield
        ok = True
    finally:
        event(name, duration_ms=int((time.perf_counter() - started) * 1000), ok=ok)


def measured(name: str) -> Callable[[F], F]:
    """给函数计时（同步/异步都认），记 ``duration_ms`` 与 ``ok``。

    异常照常抛出去：埋点只观察，不改变控制流。
    """

    def decorate(fn: F) -> F:
        if _is_async(fn):

            @wraps(fn)
            async def async_wrapper(*args: Any, **kwargs: Any) -> Any:
                started = time.perf_counter()
                ok = False
                try:
                    result = await fn(*args, **kwargs)
                    ok = True
                    return result
                finally:
                    event(
                        name,
                        duration_ms=int((time.perf_counter() - started) * 1000),
                        ok=ok,
                    )

            return async_wrapper  # type: ignore[return-value]

        @wraps(fn)
        def wrapper(*args: Any, **kwargs: Any) -> Any:
            started = time.perf_counter()
            ok = False
            try:
                result = fn(*args, **kwargs)
                ok = True
                return result
            finally:
                event(name, duration_ms=int((time.perf_counter() - started) * 1000), ok=ok)

        return wrapper  # type: ignore[return-value]

    return decorate


def _is_async(fn: Callable[..., Any]) -> bool:
    import inspect

    return inspect.iscoroutinefunction(fn)


def langfuse_callbacks(settings: Any = None) -> list[Any]:
    """按配置造 Langfuse 回调；没配或没装包就返回空列表。

    只做「把回调挂到图上」这一件事：模型/工具/中间件不用知道追踪存在。

    构造签名在 langfuse 2 与 3+ 之间断过一次，两个分支都必须兼容：

    - 2.x：``CallbackHandler(public_key=, secret_key=, host=)``；
    - 3+/5.x：``CallbackHandler(public_key=)``，secret 与 host 只能从**进程环境变量**读。

    只写一种写法的话，另一种版本的包会直接抛 ``TypeError`` 被下面兜住——
    于是「配了 key、装了包、追踪依然是空的」，而日志里只有一句 warning。
    """
    resolved = settings
    if resolved is None:
        from ..settings import get_settings

        resolved = get_settings()

    public = resolved.langfuse_public_key
    secret = resolved.langfuse_secret_key
    if not public or not secret:
        return []

    try:
        # 用 import_module 而不是 import 语句：包是可选依赖，装了没装都要能启动
        handler_cls = importlib.import_module("langfuse.langchain").CallbackHandler
    except (ImportError, AttributeError):
        # 配了 key 却没装包：说出来，否则「追踪没数据」会被当成 Langfuse 服务的问题
        logger.warning("配了 LANGFUSE_* 但未安装 langfuse 包，追踪关闭：pip install langfuse")
        return []

    try:
        handler = _build_handler(
            handler_cls, resolved, public.get_secret_value(), secret.get_secret_value()
        )
    except Exception as exc:  # 配置错/网络初始化失败都不该拦住对话
        logger.warning("Langfuse 回调初始化失败，追踪关闭：%s", exc)
        return []
    logger.info("langfuse 追踪已启用：host=%s", resolved.langfuse_host)
    return [handler]


def _build_handler(handler_cls: Any, settings: Any, public: str, secret: str) -> Any:
    """按实际签名选一种构造方式，见 ``langfuse_callbacks`` 的 docstring。"""
    import inspect

    host = str(settings.langfuse_host or "")
    if "secret_key" in inspect.signature(handler_cls.__init__).parameters:
        return handler_cls(public_key=public, secret_key=secret, host=host)

    # 3+/5.x：handler 只收 public_key，secret 与 host 由 client 单例提供。
    # 所以先建 client——``Langfuse(...)`` 会把实例注册到它自己的全局表里，
    # handler 再按 public_key 取回它。不能去写 os.environ：本项目配置只走 settings。
    client_cls = importlib.import_module("langfuse").Langfuse
    client_cls(public_key=public, secret_key=secret, host=host)
    return handler_cls(public_key=public)
