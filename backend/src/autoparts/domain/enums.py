"""领域枚举。

取值与 ERP 的线上取值一一对应（供应商状态 0/1、信用等级 A~D），
转换入口只有 ``from_erp``：外部数据进来必须过一遍，非法值当场炸，
不允许「悄悄降级成默认值」——那会让脏数据一路游到 Agent 的结论里。
"""

from __future__ import annotations

from enum import IntEnum, StrEnum
from typing import Self

from .errors import DomainError

__all__ = ["BrandLevel", "CreditRating", "PartCategory", "SupplierStatus"]


class SupplierStatus(IntEnum):
    """供应商合作状态（与 ERP 的 0/1 对齐）。"""

    INACTIVE = 0
    ACTIVE = 1

    @classmethod
    def from_erp(cls, value: object) -> Self:
        invalid = DomainError(
            f"供应商状态取值非法：{value!r}，只接受 0（停用）或 1（启用）"
        )
        # 不接受 float：int(1.5) 会静默截断成 1，把一个脏数据变成「已启用」
        if isinstance(value, bool):
            raise invalid
        if isinstance(value, int):
            candidate = value
        elif isinstance(value, str) and value.strip().lstrip("+-").isdigit():
            candidate = int(value.strip())
        else:
            raise invalid
        if candidate not in (0, 1):
            raise invalid
        return cls(candidate)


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
