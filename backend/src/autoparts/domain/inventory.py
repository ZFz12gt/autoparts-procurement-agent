"""库存实体。

汽车件的库存判断不是「有多少」，而是「够不够撑到下一批到货」：
安全库存、批次可追溯（召回时要能定位到具体批次）、库位（拣货路径）三者缺一不可。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, replace

from .errors import DomainError
from .validation import require_id, require_int, require_text

__all__ = ["CategoryStock", "Inventory", "StockOverview"]

#: 库位：A-01-03 / B-2-1 / A1-B2 这类分段编码，允许 1~4 段
_LOCATION = re.compile(r"^[A-Z0-9]{1,4}(-[A-Z0-9]{1,4}){1,3}$")

#: 批次号：召回追溯的最小单位，必须可打印且足够长，不允许「无批次」
_BATCH_NO = re.compile(r"^[A-Z0-9][A-Z0-9\-]{3,31}$")

#: 单个库位的库存上限。超过它几乎一定是数量填错了单位（个 / 箱 / 托盘）。
MAX_QUANTITY = 1_000_000


@dataclass(frozen=True, slots=True)
class Inventory:
    """某零部件在某库位、某批次的库存快照。"""

    id: int
    part_id: int
    part_name: str
    quantity: int
    safe_stock: int
    warehouse_location: str
    batch_no: str

    def __post_init__(self) -> None:
        object.__setattr__(self, "id", require_id("库存 id", self.id))
        object.__setattr__(self, "part_id", require_id("part_id", self.part_id))
        object.__setattr__(
            self, "part_name", require_text("零部件名称", self.part_name, max_length=64)
        )
        object.__setattr__(
            self,
            "quantity",
            require_int("库存数量", self.quantity, minimum=0, maximum=MAX_QUANTITY),
        )
        object.__setattr__(
            self,
            "safe_stock",
            require_int("安全库存", self.safe_stock, minimum=0, maximum=MAX_QUANTITY),
        )
        object.__setattr__(
            self, "warehouse_location", self._check_location(self.warehouse_location)
        )
        object.__setattr__(self, "batch_no", self._check_batch(self.batch_no))

    # ---------- 校验 helper ----------
    @staticmethod
    def _check_location(value: object) -> str:
        text = require_text("库位", value, max_length=32).upper()
        if not _LOCATION.match(text):
            raise DomainError(f"库位格式应为 A-01-03 这样的分段编码，收到 {text!r}")
        return text

    @staticmethod
    def _check_batch(value: object) -> str:
        text = require_text("批次号", value, max_length=32).upper()
        if not _BATCH_NO.match(text):
            raise DomainError(f"批次号格式应为大写字母数字组合（可含 -，4~32 位），收到 {text!r}")
        return text

    # ---------- 派生 ----------
    @property
    def is_below_safe(self) -> bool:
        """低于安全库存即为预警项。等于安全库存不算预警，避免常年挂着一堆噪声。"""
        return self.quantity < self.safe_stock

    @property
    def shortage(self) -> int:
        """距安全库存还差多少；未低于安全库存时返回 0。"""
        return max(0, self.safe_stock - self.quantity)

    # ---------- 出入库 ----------
    def with_inbound(self, quantity: int) -> Inventory:
        """入库：返回新快照，不原地改。"""
        delta = require_int("入库数量", quantity, minimum=1, maximum=MAX_QUANTITY)
        return replace(self, quantity=self.quantity + delta)

    def with_outbound(self, quantity: int) -> Inventory:
        """出库：不允许出成负库存。

        负库存在系统里等于「账实不符」，事后对不清；宁可当场拦住让业务先查实物。
        """
        delta = require_int("出库数量", quantity, minimum=1, maximum=MAX_QUANTITY)
        if delta > self.quantity:
            raise DomainError(
                f"出库数量 {delta} 超过当前库存 {self.quantity}"
                f"（{self.part_name} @ {self.batch_no}）"
            )
        return replace(self, quantity=self.quantity - delta)


@dataclass(frozen=True, slots=True)
class CategoryStock:
    """按分类聚合后的一行。全库盘点用它，而不是逐零部件返回上万行。"""

    category: str
    parts: int
    quantity: int
    below_safe: int
    shortage: int


@dataclass(frozen=True, slots=True)
class StockOverview:
    """全库总览：分类明细 + 全局合计。

    数据量一过万，逐零部件返回就是几 MB 的信封，模型读不完、我们也传不动；
    而「仓库整体什么情况」这个问题本来要的就是分类级别的答案。
    """

    total_parts: int
    total_quantity: int
    below_safe: int
    total_shortage: int
    by_category: tuple[CategoryStock, ...]
