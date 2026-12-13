"""工具入参里的复合结构。

MCP 的参数 schema 由类型注解生成，所以「订单明细」这种嵌套结构必须有类型，
否则模型只能看到一个 ``object``，然后凭感觉拼字段名。这里只放**入参**模型：
返回结构交给 ``views``（它要控制字段命名与金额格式，不需要 pydantic）。
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

__all__ = ["OrderLineInput"]


class OrderLineInput(BaseModel):
    """一行采购明细。金额不在入参里——由数量 × 单价推导，不接受外部总价。"""

    model_config = ConfigDict(extra="forbid")

    part_id: int = Field(description="零部件 ID")
    quantity: int = Field(description="采购数量（件），必须 > 0")
    unit_price: float | None = Field(
        default=None,
        description="采购单价（元）。留空则自动用零部件档案里的采购价——"
        "档案价就是标准成本，别为了填这一格先查一次件",
    )
