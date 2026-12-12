"""按规模生成的假 ERP 数据。

真实汽配店的 ERP 里是 2000～50000 个 SKU。20 条数据上分页、预警、统计全都怎么写都对，
也就看不出任何规模相关的问题，所以默认按 2000 个零部件 / 800 张订单生成，
``MOCK_ERP_PARTS`` / ``MOCK_ERP_ORDERS`` 可改（测试、压测各取所需）。

生成的部分**一律高于安全库存**：低于安全库存的永远是 ``seed.py`` 里那 3 条，
评测里的 ``must_mention=("3",)`` 因此与规模无关，换规模不用改断言。
"""

from __future__ import annotations

import os
import random
from datetime import datetime, timedelta
from typing import Any

__all__ = [
    "INVENTORY_SCALE",
    "ORDERS_SCALE",
    "PARTS_SCALE",
    "gen_inventory",
    "gen_orders",
    "gen_parts",
]

PARTS_SCALE = int(os.environ.get("MOCK_ERP_PARTS", "2000"))
ORDERS_SCALE = int(os.environ.get("MOCK_ERP_ORDERS", "800"))
INVENTORY_SCALE = PARTS_SCALE

#: 固定种子：同一台机器上每次启动拿到的是同一份目录数据，压测数字才可比
SEED = 20260101

#: 只能出 ``domain.enums.PartCategory`` 里的六个值：领域层对本字段是硬校验，
#: 多一个分类会让整页零部件的读取报 system 错误（数据没发生，工具先报错）。
_CATALOG: dict[str, tuple[str, ...]] = {
    "滤清系统": ("机油滤清器", "空气滤清器", "空调滤清器", "燃油滤清器", "变速箱油滤网"),
    "制动系统": (
        "前刹车片",
        "后刹车片",
        "前刹车盘",
        "后刹车盘",
        "刹车总泵",
        "制动分泵",
        "刹车软管",
    ),
    "点火系统": ("火花塞", "点火线圈", "曲轴位置传感器", "凸轮轴传感器", "高压点火线"),
    "传动系统": ("正时皮带", "正时张紧轮", "离合器片", "离合器压盘", "半轴防尘套", "变速箱滤网"),
    "悬挂系统": (
        "前减震器",
        "后减震器",
        "平衡杆胶套",
        "下摆臂",
        "球头",
        "减震顶胶",
        "转向拉杆",
        "方向机总成",
        "转向节",
    ),
    "电气系统": (
        "蓄电池",
        "发电机",
        "起动机",
        "氧传感器",
        "雨刮电机",
        "喇叭",
        "水泵",
        "节温器",
        "散热器风扇",
    ),
}

_BRANDS = (
    "博世",
    "曼牌",
    "采埃孚",
    "马勒",
    "NGK",
    "电装",
    "萨克斯",
    "盖茨",
    "天合",
    "法雷奥",
    "SKF",
)
_MODELS = (
    "大众速腾 1.4T",
    "大众朗逸 1.6L",
    "大众迈腾 2.0T",
    "丰田卡罗拉 1.8L",
    "本田思域 1.5T",
    "日产轩逸 1.6L",
    "别克英朗 1.5L",
    "福特福克斯 1.6L",
    "奥迪A4L 2.0T",
    "宝马320Li 2.0T",
)
_UNITS = ("个", "套", "片", "根", "瓶", "块", "只")
_SPECS = ("标准型", "加强型", "加厚型", "原厂规格", "左右通用", "高温型", "长寿命型")
_WAREHOUSES = ("A", "B", "C", "D", "E", "F")


def gen_parts(count: int, *, start_id: int = 21) -> list[dict[str, Any]]:
    """生成 ``count`` 个零部件，id 从 ``start_id`` 起（避开 seed.py 的手工数据）。"""
    rng = random.Random(SEED)
    parts: list[dict[str, Any]] = []
    for offset in range(count):
        part_id = start_id + offset
        category = rng.choice(list(_CATALOG))
        name = rng.choice(_CATALOG[category])
        purchase = round(rng.uniform(18, 900), 2)
        model = rng.choice(_MODELS)
        parts.append(
            {
                "id": part_id,
                "partCode": f"AP-{2000 + part_id}",
                "oemNumber": f"{rng.randint(10**9, 10**10 - 1)}{rng.choice('ABCDEFG')}",
                "name": name,
                "brand": rng.choice(_BRANDS),
                "model": f"{rng.randint(1000, 9999)}",
                "applicableModels": [model, rng.choice(_MODELS)],
                "specification": rng.choice(_SPECS),
                "unit": rng.choice(_UNITS),
                "purchasePrice": purchase,
                "suggestedRetailPrice": round(purchase * rng.uniform(1.6, 2.4), 2),
                "stockWarningValue": rng.randint(5, 60),
                "supplierId": rng.randint(1, 6),
                "category": category,
                "warrantyPeriod": rng.choice(("12个月/2万公里", "24个月/4万公里", "18个月")),
                "description": f"{model} 用{name}（{rng.choice(_SPECS)}）",
            }
        )
    return parts


def gen_inventory(parts: list[dict[str, Any]], *, start_id: int = 21) -> list[dict[str, Any]]:
    """每个零部件一条库存记录。数量一律 **≥ 安全库存**，预警条数不受规模影响。"""
    rng = random.Random(SEED + 1)
    rows: list[dict[str, Any]] = []
    for offset, part in enumerate(parts):
        safe = int(part["stockWarningValue"])
        rows.append(
            {
                "id": start_id + offset,
                "partId": int(part["id"]),
                "partName": part["name"],
                "quantity": safe + rng.randint(1, safe * 3),
                "safeStock": safe,
                "warehouseLocation": (
                    f"{rng.choice(_WAREHOUSES)}-{rng.randint(1, 20):02d}-{rng.randint(1, 8):02d}"
                ),
                "batchNo": (datetime(2026, 1, 1) + timedelta(days=rng.randint(0, 180))).strftime(
                    "B%Y%m%d-"
                )
                + f"{rng.randint(1, 99):02d}",
            }
        )
    return rows


def gen_orders(count: int, part_ids: list[int], *, start_id: int = 4) -> list[dict[str, Any]]:
    """生成 ``count`` 张采购订单，时间铺满最近一年（统计类问题才有跨度）。"""
    rng = random.Random(SEED + 2)
    base = datetime(2026, 1, 8, 9, 0, 0)
    orders: list[dict[str, Any]] = []
    for offset in range(count):
        order_id = start_id + offset
        created = base + timedelta(days=offset, minutes=rng.randint(0, 600))
        detail = [
            {
                "partId": int(rng.choice(part_ids)),
                "quantity": rng.randint(1, 20),
                "unitPrice": round(rng.uniform(20, 900), 2),
            }
            for _ in range(rng.randint(1, 3))
        ]
        orders.append(
            {
                "id": order_id,
                "orderNumber": f"PO{created:%Y%m%d}{order_id:04d}",
                "orderDetail": detail,
                "status": rng.choices((0, 1, 2, 3, 4), weights=(3, 2, 2, 5, 1))[0],
                "createBy": rng.choice(("张伟", "李芳", "王强", "赵敏", "陈刚")),
                "createTime": created.strftime("%Y-%m-%d %H:%M:%S"),
                "expectedArrivalDate": (created + timedelta(days=rng.randint(3, 30))).strftime(
                    "%Y-%m-%d"
                ),
            }
        )
    return orders
