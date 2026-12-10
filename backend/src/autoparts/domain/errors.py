"""领域异常：不变量被违反时抛出的异常。

刻意继承 ``ValueError`` 而不是引入框架异常：
- 领域层不认识 HTTP 状态码、也不认识「参数错还是上游错」这种归责问题；
- 归责由调用方决定——工具参数校验把 ValueError 翻成 ParamError，
  ERP 返回脏数据则翻成 InfrastructureError。同一份实体，两种场景两种归责。
"""

from __future__ import annotations

__all__ = ["DomainError"]


class DomainError(ValueError):
    """领域不变量被违反。message 必须写清「哪个字段、期望什么、收到什么」。"""

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message
