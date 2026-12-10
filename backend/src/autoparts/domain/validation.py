"""字段级校验原语。

抽出来的唯一理由是：同一个规则只写一遍，报错格式只维护一处。实体里堆
if-else 拼报错字符串，很快就会变成「每个字段的错法都不一样」。
"""

from __future__ import annotations

from .errors import DomainError

__all__ = ["require_id", "require_int", "require_text"]


def require_text(field: str, value: object, *, max_length: int = 255) -> str:
    """非空文本，去首尾空白并限长。"""
    if not isinstance(value, str):
        raise DomainError(f"{field} 必须是字符串，收到 {type(value).__name__}")
    text = value.strip()
    if not text:
        raise DomainError(f"{field} 不能为空")
    if len(text) > max_length:
        raise DomainError(f"{field} 超过 {max_length} 字符（实际 {len(text)}）")
    return text


def require_int(
    field: str,
    value: object,
    *,
    minimum: int | None = None,
    maximum: int | None = None,
) -> int:
    """整数，可按上下界校验。布尔值单独拦掉：``True`` 会被当成 1 静默放行。"""
    if isinstance(value, bool):
        raise DomainError(f"{field} 不能是布尔值：{value!r}")
    if not isinstance(value, int):
        raise DomainError(f"{field} 必须是整数，收到 {type(value).__name__}")
    if minimum is not None and value < minimum:
        raise DomainError(f"{field} 必须 >= {minimum}，收到 {value}")
    if maximum is not None and value > maximum:
        raise DomainError(f"{field} 必须 <= {maximum}，收到 {value}")
    return value


def require_id(field: str, value: object) -> int:
    """主键/外键：正整数（ERP 用 0 表示「未设置」，必须拦掉）。"""
    return require_int(field, value, minimum=1)
