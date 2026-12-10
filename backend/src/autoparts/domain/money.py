"""金额类型与转换。

为什么不用 float：``0.1 + 0.2 != 0.3``，采购单金额一旦漂移，对账时没人能解释清楚
那分钱去哪了。所有金额在进入领域时立刻转成 ``Decimal`` 并量化到分。

外部数据（ERP 的 JSON）是 float，转换走 ``str()`` 而不是 ``Decimal(float)``：
``Decimal(0.1)`` 会得到 0.1000000000000000055511151231257827，字符串才是最短真值。
"""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

from .errors import DomainError

__all__ = ["CENTS", "MAX_MONEY", "MoneyInput", "to_money"]

#: 金额精度：分
CENTS = Decimal("0.01")

#: 单件价格上限（1 亿）。超过它几乎一定是单位搞错了（元 / 分 / 万元）。
MAX_MONEY = Decimal("100000000")

MoneyInput = Decimal | int | str | float


def to_money(value: MoneyInput, *, field: str = "金额") -> Decimal:
    """转成量化到分的 Decimal，非法输入抛 DomainError。"""
    if isinstance(value, bool):  # bool 是 int 的子类，会静默变成 1/0
        raise DomainError(f"{field} 不能是布尔值：{value!r}")

    try:
        # float 走 str 保留最短真值；Decimal/int/str 自身已经精确
        raw = value if isinstance(value, Decimal) else Decimal(str(value))
    except (InvalidOperation, ValueError) as exc:
        raise DomainError(f"{field} 不是合法数字：{value!r}") from exc

    if not raw.is_finite():
        raise DomainError(f"{field} 必须是有限数字，收到 {value!r}")
    if abs(raw) > MAX_MONEY:
        raise DomainError(
            f"{field} 超出合理范围（{raw}，上限 {MAX_MONEY}），请确认单位是元而不是分"
        )
    return raw.quantize(CENTS, rounding=ROUND_HALF_UP)
