"""请求级身份：让工具知道「这轮是谁在问」，而不用让模型自己填 user_id。

为什么用 ContextVar 而不是把 user_id 塞进工具参数：user_id 由客户端提供（不是鉴权），
如果它出现在工具签名里，模型就有机会改写它——那就成了「模型可以冒用别的用户」。
ContextVar 由路由在请求入口设置，工具只读，模型改不了。

并发的正确性靠 ContextVar 本身：每个请求有自己的 context 拷贝，不会串。
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar, Token

__all__ = ["ANONYMOUS", "current_user", "use_user"]

#: 没有身份时的桶。预热池、单测、CLI 都落在这里。
ANONYMOUS = ""

_user: ContextVar[str] = ContextVar("autoparts_user", default=ANONYMOUS)


def current_user() -> str:
    return _user.get()


@contextmanager
def use_user(user_id: str | None) -> Iterator[None]:
    """在请求范围内绑定身份。退出时恢复——漏恢复会让下一个请求顶着他的名字跑。"""
    token: Token[str] = _user.set(user_id or ANONYMOUS)
    try:
        yield
    finally:
        _user.reset(token)
