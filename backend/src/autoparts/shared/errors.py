"""异常体系：把「谁该负责」这件事编码进类型。

分类决定调用方的下一步动作，而不是决定日志级别：

| error_type | 含义 | 调用方该做什么 |
| --- | --- | --- |
| `param` | 参数/协议错误 | 自己改参数重试 |
| `business` | 业务规则拒绝 | 先查真实数据，换参数再试 |
| `system` | 传输/依赖故障 | 可重试一次，否则告知用户 |
| `config` | 配置缺失或非法 | 改配置，重试无效 |

约束：
1. 本模块只定义类型与映射，不记日志、不拼 HTTP 响应、不 import 信封。
2. 上层只允许在两处 `except`：协议边界（把异常转成信封）与可观测边界（记录）。
   其余层让异常自然上抛。
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, ClassVar, Literal

#: 异常分类。序列化进信封时用这个值，模型据此决定下一步。
ErrorType = Literal["param", "business", "system", "config"]

__all__ = [
    "AccessError",
    "AppError",
    "BusinessError",
    "ConfigError",
    "ErrorType",
    "InfrastructureError",
    "ParamError",
    "describe",
    "error_type_of",
    "http_status_of",
]

_MESSAGE_LIMIT = 300


class AppError(Exception):
    """所有可预期异常的基类。

    子类只需覆盖四个类属性，不需要重写 ``__init__``：
    ``code`` / ``error_type`` / ``http_status`` / ``default_hint``。
    """

    code: ClassVar[str] = "app.error"
    error_type: ClassVar[ErrorType] = "system"
    http_status: ClassVar[int] = 500
    default_hint: ClassVar[str] = ""

    def __init__(
        self,
        message: str,
        *,
        hint: str = "",
        context: Mapping[str, Any] | None = None,
    ) -> None:
        # 先把 message 截断再交给 Exception：否则 str(exc) 会把超长原文带进日志。
        self.message = message[:_MESSAGE_LIMIT]
        super().__init__(self.message)
        # 显式传入的 hint 覆盖类默认值；两者都没有时不输出该字段。
        self.hint = hint or self.default_hint
        self.context: dict[str, Any] = dict(context or {})

    def to_dict(self) -> dict[str, Any]:
        """转成可序列化结构。空字段不出现，避免信封里塞 null。"""
        payload: dict[str, Any] = {
            "code": self.code,
            "error_type": self.error_type,
            "message": self.message,
            "hint": self.hint,
            "context": self.context,
        }
        return {key: value for key, value in payload.items() if value}

    def __repr__(self) -> str:
        return f"{type(self).__name__}(code={self.code!r}, message={self.message!r})"


class ConfigError(AppError):
    """配置缺失或非法。启动即暴露，不要拖到第一次请求。"""

    code: ClassVar[str] = "config.invalid"
    error_type: ClassVar[ErrorType] = "config"
    http_status: ClassVar[int] = 500
    default_hint = "检查环境变量与配置文件，完整清单见 backend/.env.example"


class ParamError(AppError):
    """参数/协议错误：调用方自己就能修好，不需要重试网络。"""

    code: ClassVar[str] = "param.invalid"
    error_type: ClassVar[ErrorType] = "param"
    http_status: ClassVar[int] = 400
    default_hint = "按 message 指出的字段修正后重试，不要原样重发同一请求"


class BusinessError(AppError):
    """业务规则拒绝：数据不存在、状态冲突等。"""

    code: ClassVar[str] = "business.rejected"
    error_type: ClassVar[ErrorType] = "business"
    http_status: ClassVar[int] = 409
    default_hint = "先查询真实数据再操作，不要重复提交"


class AccessError(BusinessError):
    """越权访问：资源存在，但不属于当前调用方。

    单独一个类而不是用 BusinessError：两者对前端的含义不同。409 是「重试也没用，
    先查数据」，403 是「换个人来」。用 409 表示越权会让用户反复重试一个永远不会成功
    的请求。继承 BusinessError 是为了让已有的 ``except BusinessError`` 仍然接得住它。
    """

    code: ClassVar[str] = "business.forbidden"
    http_status: ClassVar[int] = 403
    default_hint = "确认会话归属；需要访问他人会话请先获得授权"


class InfrastructureError(AppError):
    """依赖故障：HTTP 超时、数据库不可用、容器创建失败等。"""

    code: ClassVar[str] = "system.unavailable"
    error_type: ClassVar[ErrorType] = "system"
    http_status: ClassVar[int] = 503
    default_hint = "可重试一次；仍失败请告知用户，不要反复重试"


def describe(exc: BaseException) -> dict[str, Any]:
    """把任意异常归一成同一结构，供协议边界的信封使用。

    未预期的异常一律按 `system` 处理：连自己都没预料到的错误，不让模型去重试改参数。
    """
    if isinstance(exc, AppError):
        return exc.to_dict()
    return {
        "code": "system.unexpected",
        "error_type": "system",
        "message": f"{type(exc).__name__}: {exc}"[:_MESSAGE_LIMIT],
        "hint": InfrastructureError.default_hint,
    }


def error_type_of(exc: BaseException) -> ErrorType:
    """取异常分类；未预期异常归入 `system`。"""
    if isinstance(exc, AppError):
        return exc.error_type
    return "system"


def http_status_of(exc: BaseException) -> int:
    """取 HTTP 状态码；`config` 类不对外暴露细节，统一 500。"""
    if isinstance(exc, AppError):
        return exc.http_status
    return 500
