"""供应商实体。

采购 Agent 里「能不能下这家」永远不是单纯的价格题：信用等级差、交期长、
只有副厂件，这三件事决定的不是这一单便宜多少，而是产线会不会停。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, fields

from .enums import BrandLevel, CreditRating, SupplierStatus
from .errors import DomainError
from .validation import require_id, require_int, require_text

__all__ = ["MAX_LEAD_TIME_DAYS", "Supplier", "SupplierDraft"]

#: 电话：手机号或座机，允许 + - ( ) 空格分隔。不做号段校验——这不是运营商系统。
_PHONE = re.compile(r"^\+?[0-9][0-9\-() ]{5,24}$")

#: 交期上限（天）。超过一个季度基本等于「不供货」，别让它在排序里混着。
MAX_LEAD_TIME_DAYS = 120


@dataclass(frozen=True, slots=True)
class SupplierDraft:
    """未入库的供应商。字段与 Supplier 完全一致，只少了 id（由 ERP 分配）。

    同 PartDraft：字段规则只在这里写一次，Supplier 构造时借它拿归一化结果。
    """

    name: str
    status: SupplierStatus = SupplierStatus.ACTIVE
    credit_rating: CreditRating = CreditRating.B
    contact_person: str = "待补充"
    phone: str = "0000000"
    supply_capacity: str = "待评估"
    brand_level: BrandLevel = BrandLevel.BRAND
    lead_time_days: int = 7

    def __post_init__(self) -> None:
        object.__setattr__(self, "name", require_text("供应商名称", self.name, max_length=100))
        object.__setattr__(self, "status", SupplierStatus.from_erp(self.status))
        object.__setattr__(self, "credit_rating", CreditRating.from_erp(self.credit_rating))
        object.__setattr__(
            self, "contact_person", require_text("联系人", self.contact_person, max_length=50)
        )
        object.__setattr__(self, "phone", self._check_phone(self.phone))
        object.__setattr__(
            self, "supply_capacity", require_text("供货能力", self.supply_capacity, max_length=100)
        )
        object.__setattr__(self, "brand_level", BrandLevel.from_erp(self.brand_level))
        object.__setattr__(
            self,
            "lead_time_days",
            require_int("交货周期", self.lead_time_days, minimum=0, maximum=MAX_LEAD_TIME_DAYS),
        )

    @staticmethod
    def _check_phone(value: object) -> str:
        text = require_text("联系电话", value, max_length=32)
        if not _PHONE.match(text):
            raise DomainError(f"联系电话格式非法：{text!r}")
        return text


#: SupplierDraft 的字段名（顺序固定）。Supplier 用它把归一化结果抄回来。
_DRAFT_FIELDS: tuple[str, ...] = tuple(item.name for item in fields(SupplierDraft))


@dataclass(frozen=True, slots=True)
class Supplier:
    """供应商。值对象语义，与 Part 一致。"""

    id: int
    name: str
    status: SupplierStatus
    credit_rating: CreditRating
    contact_person: str
    phone: str
    supply_capacity: str
    brand_level: BrandLevel
    lead_time_days: int

    def __post_init__(self) -> None:
        object.__setattr__(self, "id", require_id("供应商 id", self.id))
        draft = self.to_draft()
        for name in _DRAFT_FIELDS:
            object.__setattr__(self, name, getattr(draft, name))

    def to_draft(self) -> SupplierDraft:
        return SupplierDraft(**{name: getattr(self, name) for name in _DRAFT_FIELDS})

    # ---------- 派生 ----------
    @property
    def is_active(self) -> bool:
        return self.status is SupplierStatus.ACTIVE

    @property
    def is_high_risk(self) -> bool:
        """高风险：信用 C/D。停用供应商由 ``is_active`` 单独判断，不混在这一层。"""
        return self.credit_rating.is_high_risk

    @property
    def is_slow(self) -> bool:
        """交期超过 30 天，需要提前备货，不能按常规节奏下补货单。"""
        return self.lead_time_days > 30

    @property
    def needs_confirmation(self) -> bool:
        """下单前是否必须人工确认：停用、高风险、交期长，任一命中即为真。"""
        return not self.is_active or self.is_high_risk or self.is_slow
