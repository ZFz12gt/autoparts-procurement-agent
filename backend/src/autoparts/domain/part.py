"""零部件实体。

汽车件与通用件的关键差别：同一个功能件会装在不同车型上，采购时必须能回答
「装什么车、是不是原厂件、质保多久」。这三项不是可选描述，是采购决策依据，
所以做成必填并在不变量里守住。

两个类型而不是一个：

- ``PartDraft``：尚未入库的零部件（没有 id）。新建时 ERP 才会分配 id，
  硬塞一个占位 id 会让「这是新件还是老件」变得含糊。**字段规则由它单独拥有。**
- ``Part``：已入库的零部件 = id + 一整套已校验字段。它不重复写校验逻辑，
  而是构造一个 ``PartDraft`` 拿到归一化结果再抄回来——规则只有一份。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field, fields, replace
from decimal import Decimal

from .enums import PartCategory
from .errors import DomainError
from .money import MoneyInput, to_money
from .validation import require_id, require_int, require_text

__all__ = ["Part", "PartDraft"]

#: 内部编码：AP- 前缀 + 4 位以上数字
_PART_CODE = re.compile(r"^AP-\d{4,}$")

#: 原厂件号：大写字母数字开头，允许连字符，至少 4 位
_OEM_NUMBER = re.compile(r"^[A-Z0-9][A-Z0-9\-]{3,}$")


@dataclass(frozen=True, slots=True)
class PartDraft:
    """未入库的零部件。字段与 Part 完全一致，只少了 id。"""

    part_code: str
    oem_number: str
    name: str
    brand: str
    model: str
    applicable_models: tuple[str, ...]
    specification: str
    unit: str
    purchase_price: Decimal
    suggested_retail_price: Decimal
    stock_warning_value: int
    supplier_id: int
    category: PartCategory
    warranty_period: str
    description: str = field(default="")

    def __post_init__(self) -> None:
        object.__setattr__(self, "part_code", self._check_part_code(self.part_code))
        object.__setattr__(self, "oem_number", self._check_oem_number(self.oem_number))
        object.__setattr__(self, "name", require_text("零部件名称", self.name, max_length=64))
        object.__setattr__(self, "brand", require_text("品牌", self.brand, max_length=64))
        object.__setattr__(self, "model", require_text("型号", self.model, max_length=64))
        object.__setattr__(self, "specification", require_text("规格", self.specification))
        object.__setattr__(self, "unit", require_text("单位", self.unit, max_length=16))
        object.__setattr__(
            self, "warranty_period", require_text("质保期", self.warranty_period, max_length=32)
        )
        object.__setattr__(
            self,
            "applicable_models",
            self._normalize_models(self.applicable_models),
        )
        object.__setattr__(self, "category", PartCategory.from_erp(self.category))
        object.__setattr__(self, "description", self._normalize_description(self.description))
        object.__setattr__(self, "supplier_id", require_id("supplier_id", self.supplier_id))

        purchase = to_money(self.purchase_price, field="采购价")
        if purchase <= 0:
            raise DomainError(f"采购价必须 > 0，收到 {purchase}")
        object.__setattr__(self, "purchase_price", purchase)

        retail = to_money(self.suggested_retail_price, field="建议零售价")
        if retail < 0:
            raise DomainError(f"建议零售价必须 >= 0，收到 {retail}")
        object.__setattr__(self, "suggested_retail_price", retail)

        object.__setattr__(
            self,
            "stock_warning_value",
            require_int("库存预警值", self.stock_warning_value, minimum=0, maximum=1_000_000),
        )

    # ---------- 校验 helper ----------
    @staticmethod
    def _check_part_code(value: object) -> str:
        text = require_text("内部编码", value, max_length=32).upper()
        if not _PART_CODE.match(text):
            raise DomainError(f"内部编码格式应为 AP-数字（如 AP-1001），收到 {text!r}")
        return text

    @staticmethod
    def _check_oem_number(value: object) -> str:
        text = require_text("原厂件号", value, max_length=64).upper()
        if not _OEM_NUMBER.match(text):
            raise DomainError(
                f"原厂件号格式应为大写字母数字组合（可含 -，至少 4 位），收到 {text!r}"
            )
        return text

    @staticmethod
    def _normalize_models(value: object) -> tuple[str, ...]:
        """适用车型：去空白、去重、保持顺序。至少一条，否则采购无法确认装车范围。"""
        if isinstance(value, str):  # 单个车型允许直接传字符串
            value = (value,)
        if not isinstance(value, tuple | list):
            raise DomainError(f"适用车型必须是字符串列表，收到 {type(value).__name__}")
        cleaned: list[str] = []
        for index, item in enumerate(value):
            text = require_text(f"适用车型[{index}]", item, max_length=64)
            if text not in cleaned:
                cleaned.append(text)
        if not cleaned:
            raise DomainError("适用车型至少需要一条（如「大众速腾 1.4T 2018-2022」）")
        return tuple(cleaned)

    @staticmethod
    def _normalize_description(value: object) -> str:
        if value is None:
            return ""
        if not isinstance(value, str):
            raise DomainError(f"描述必须是字符串，收到 {type(value).__name__}")
        return value.strip()[:1000]


#: PartDraft 的字段名（顺序固定）。Part 用它把归一化结果抄回来，避免重复写校验。
_DRAFT_FIELDS: tuple[str, ...] = tuple(item.name for item in fields(PartDraft))


@dataclass(frozen=True, slots=True)
class Part:
    """已入库的零部件。值对象语义：改任一字段都意味着「另一条物料」。"""

    id: int
    part_code: str
    oem_number: str
    name: str
    brand: str
    model: str
    applicable_models: tuple[str, ...]
    specification: str
    unit: str
    purchase_price: Decimal
    suggested_retail_price: Decimal
    stock_warning_value: int
    supplier_id: int
    category: PartCategory
    warranty_period: str
    description: str = field(default="")

    def __post_init__(self) -> None:
        object.__setattr__(self, "id", require_id("零部件 id", self.id))
        draft = self.to_draft()
        for name in _DRAFT_FIELDS:
            object.__setattr__(self, name, getattr(draft, name))

    def to_draft(self) -> PartDraft:
        """取出除 id 之外的部分（同一套字段规则再校验一次，值已经归一化）。"""
        return PartDraft(**{name: getattr(self, name) for name in _DRAFT_FIELDS})

    # ---------- 派生 ----------
    def is_below_warning(self, stock: int) -> bool:
        """给定当前库存，是否低于预警值。"""
        return stock < self.stock_warning_value

    @property
    def gross_margin_rate(self) -> Decimal:
        """毛利率（%），保留一位小数。零售价为 0 时返回 0，不做除零。"""
        if self.suggested_retail_price == 0:
            return Decimal("0.0")
        margin = self.suggested_retail_price - self.purchase_price
        return (margin / self.suggested_retail_price * 100).quantize(Decimal("0.1"))

    def with_price(self, purchase_price: MoneyInput) -> Part:
        """价格调整：返回新实体，不原地改（避免共享对象被意外篡改）。"""
        return replace(self, purchase_price=to_money(purchase_price, field="采购价"))
