"""领域枚举。

取值与 ERP 的线上取值一一对应（供应商状态 0/1、信用等级 A~D），
转换入口只有 ``from_erp``：外部数据进来必须过一遍，非法值当场炸，
不允许「悄悄降级成默认值」——那会让脏数据一路游到 Agent 的结论里。
"""

from __future__ import annotations

from enum import IntEnum, StrEnum
from typing import Self

from .errors import DomainError

__all__ = [
    "BrandLevel",
    "CreditRating",
    "OrderStatus",
    "PartCategory",
    "SupplierStatus",
]


def _strict_int(value: object, *, allowed: tuple[int, ...], message: str) -> int:
    """把 ERP 的整数取值收敛到白名单。

    不接受 float：``int(1.5)`` 会静默截断成 1，把一个脏数据变成合法值。
    """
    if isinstance(value, bool):
        raise DomainError(message)
    if isinstance(value, int):
        candidate = value
    elif isinstance(value, str) and value.strip().lstrip("+-").isdigit():
        candidate = int(value.strip())
    else:
        raise DomainError(message)
    if candidate not in allowed:
        raise DomainError(message)
    return candidate


class SupplierStatus(IntEnum):
    """供应商合作状态（与 ERP 的 0/1 对齐）。"""

    INACTIVE = 0
    ACTIVE = 1

    @classmethod
    def from_erp(cls, value: object) -> Self:
        return cls(
            _strict_int(
                value,
                allowed=(0, 1),
                message=f"供应商状态取值非法：{value!r}，只接受 0（停用）或 1（启用）",
            )
        )

    @property
    def label(self) -> str:
        """中文说法，用于给模型/前端展示（``str(enum)`` 会输出 1，人看不懂）。"""
        return "合作中" if self is SupplierStatus.ACTIVE else "已停用"

    @classmethod
    def from_label(cls, value: object) -> Self:
        """人话 → 状态。模型说的是「停用」，ERP 里是 0，这个翻译只该有一份。

        同时接受 0/1、以及 ``active`` / ``inactive``（英文工具链的常见输入）。
        """
        if isinstance(value, bool):
            raise DomainError(f"供应商状态取值非法：{value!r}，不要用布尔值")
        if isinstance(value, int) and value in (0, 1):
            return cls(value)
        if isinstance(value, str):
            candidate = value.strip().lower()
            for member, labels in _STATUS_LABELS.items():
                if candidate in labels:
                    return member
        allowed = "、".join(sorted({"合作中", "已停用"}))
        raise DomainError(f"供应商状态取值非法：{value!r}，只接受 {allowed}")


#: 状态的中文/英文说法。放在枚举旁边：「停用」这个词归谁定义，答案应该只有一个。
_STATUS_LABELS: dict[SupplierStatus, set[str]] = {
    SupplierStatus.ACTIVE: {"合作中", "启用", "正常", "active", "1"},
    SupplierStatus.INACTIVE: {"已停用", "停用", "终止合作", "inactive", "0"},
}


class CreditRating(StrEnum):
    """信用评级。C/D 视为高风险，采购前需人工确认。"""

    A = "A"
    B = "B"
    C = "C"
    D = "D"

    @classmethod
    def from_erp(cls, value: object) -> Self:
        if isinstance(value, str):
            candidate = value.strip().upper()
            if candidate in cls.__members__:
                return cls[candidate]
        raise DomainError(f"信用评级取值非法：{value!r}，只接受 A/B/C/D")

    @property
    def is_high_risk(self) -> bool:
        return self in (CreditRating.C, CreditRating.D)


class BrandLevel(StrEnum):
    """件的来源等级。采购价与质保差异大，必须显式区分。"""

    OEM = "原厂件"
    BRAND = "品牌件"
    AFTERMARKET = "副厂件"

    @classmethod
    def from_erp(cls, value: object) -> Self:
        if isinstance(value, str):
            candidate = value.strip()
            for member in cls:
                if member.value == candidate:
                    return member
        allowed = "、".join(member.value for member in cls)
        raise DomainError(f"件等级取值非法：{value!r}，只接受 {allowed}")


class PartCategory(StrEnum):
    """零部件分类。用于分析任务的维度聚合，取值必须收敛，否则统计结果碎成一片。"""

    FILTRATION = "滤清系统"
    BRAKING = "制动系统"
    IGNITION = "点火系统"
    TRANSMISSION = "传动系统"
    SUSPENSION = "悬挂系统"
    ELECTRICAL = "电气系统"

    @classmethod
    def from_erp(cls, value: object) -> Self:
        if isinstance(value, str):
            candidate = value.strip()
            for member in cls:
                if member.value == candidate:
                    return member
        allowed = "、".join(member.value for member in cls)
        raise DomainError(f"零部件分类取值非法：{value!r}，只接受 {allowed}")


class OrderStatus(IntEnum):
    """采购订单状态（与 ERP 的 0~4 对齐）。

    流转只能沿 ``_TRANSITIONS`` 前进：不允许跳跃（待审核直接到已完成），
    也不允许回退（已发货退回待审核）。回退意味着撤销一笔已经发生的业务，
    那是「红冲单据」而不是「改状态」，不该由这个枚举一句话带过。
    """

    PENDING = 0
    APPROVED = 1
    SHIPPED = 2
    RECEIVED = 3
    COMPLETED = 4

    @classmethod
    def from_erp(cls, value: object) -> Self:
        return cls(
            _strict_int(
                value,
                allowed=(0, 1, 2, 3, 4),
                message=f"订单状态取值非法：{value!r}，只接受 0~4",
            )
        )

    @property
    def label(self) -> str:
        return self._labels()[self]

    @classmethod
    def from_label(cls, value: object) -> Self:
        """中文/英文/数字 → 状态。模型说的是「已审核」，ERP 里是 1，翻译只做一次。"""
        if isinstance(value, bool):
            raise DomainError(f"订单状态取值非法：{value!r}，不要用布尔值")
        if isinstance(value, int):
            return cls.from_erp(value)
        if isinstance(value, str):
            candidate = value.strip()
            for member, label in cls._labels().items():
                if candidate in (label, member.name.lower(), str(member.value)):
                    return member
        allowed = "、".join(cls._labels().values())
        raise DomainError(f"订单状态取值非法：{value!r}，只接受 {allowed}")

    @property
    def is_terminal(self) -> bool:
        return not self.allowed_next

    @property
    def allowed_next(self) -> frozenset[OrderStatus]:
        """当前状态允许流转到的状态集合；终态为空集。"""
        return frozenset(_TRANSITIONS[self])

    @property
    def next_status(self) -> OrderStatus | None:
        """合法流转的下一状态；终态返回 None。"""
        transitions = self.allowed_next
        return next(iter(transitions)) if transitions else None

    @staticmethod
    def _labels() -> dict[OrderStatus, str]:
        return {
            OrderStatus.PENDING: "待审核",
            OrderStatus.APPROVED: "已审核",
            OrderStatus.SHIPPED: "已发货",
            OrderStatus.RECEIVED: "已收货",
            OrderStatus.COMPLETED: "已完成",
        }


#: 合法流转表。写成显式表而不是一堆 if-else，是为了让「加了新状态忘了配流转」变成
#: 一次 KeyError，而不是一个悄悄放行的默认分支。
_TRANSITIONS: dict[OrderStatus, set[OrderStatus]] = {
    OrderStatus.PENDING: {OrderStatus.APPROVED},
    OrderStatus.APPROVED: {OrderStatus.SHIPPED},
    OrderStatus.SHIPPED: {OrderStatus.RECEIVED},
    OrderStatus.RECEIVED: {OrderStatus.COMPLETED},
    OrderStatus.COMPLETED: set(),
}
