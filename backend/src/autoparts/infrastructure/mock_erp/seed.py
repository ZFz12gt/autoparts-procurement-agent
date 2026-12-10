"""演示用假 ERP 的种子数据（汽车零部件，全部虚构）。

数据不是随便凑的，三类情况刻意造出来了，否则演示时看不到该有的判断：
- 3 条库存低于安全库存（id 9 / 16 / 20）——预警功能才有东西可报；
- 1 家信用 C 级供应商 + 1 家已停用供应商——风险提示才有对象；
- 1 张待审核、1 张已审核、1 张已收货的订单——状态机与分析才有区分度。
"""

from __future__ import annotations

from typing import Any

__all__ = ["INVENTORY", "ORDERS", "PARTS", "SUPPLIERS"]


def _part(
    part_id: int,
    part_code: str,
    oem_number: str,
    name: str,
    brand: str,
    model: str,
    applicable_models: list[str],
    specification: str,
    unit: str,
    purchase_price: str,
    suggested_retail_price: str,
    stock_warning_value: int,
    supplier_id: int,
    category: str,
    warranty_period: str,
    description: str,
) -> dict[str, Any]:
    return {
        "id": part_id,
        "partCode": part_code,
        "oemNumber": oem_number,
        "name": name,
        "brand": brand,
        "model": model,
        "applicableModels": applicable_models,
        "specification": specification,
        "unit": unit,
        "purchasePrice": float(purchase_price),
        "suggestedRetailPrice": float(suggested_retail_price),
        "stockWarningValue": stock_warning_value,
        "supplierId": supplier_id,
        "category": category,
        "warrantyPeriod": warranty_period,
        "description": description,
    }


#: 20 个零部件，覆盖 6 个分类
PARTS: list[dict[str, Any]] = [
    _part(1, "AP-1001", "06L115562B", "机油滤清器", "曼牌", "W712/95",
          ["大众速腾 1.4T 2018-2022", "奥迪A3 1.4T 2018-2021"], "M20x1.5", "个",
          "25.50", "58.00", 50, 2, "滤清系统", "12个月/2万公里", "EA211 发动机常用保养件"),
    _part(2, "AP-1002", "1K0129620D", "空气滤清器", "马勒", "LX1780",
          ["大众速腾 1.4T 2018-2022"], "长282mm", "个",
          "38.00", "79.00", 40, 2, "滤清系统", "12个月/2万公里", "纸质滤芯"),
    _part(3, "AP-1003", "1K1819653B", "空调滤清器", "博世", "0986AF5001",
          ["大众速腾 1.4T", "大众迈腾 2.0T"], "带活性炭", "个",
          "42.00", "88.00", 30, 1, "滤清系统", "12个月/2万公里", "活性炭除味型"),
    _part(4, "AP-1004", "06K127177E", "燃油滤清器", "曼牌", "WK6008",
          ["大众途观 2.0T 2017-2023"], "高压", "个",
          "118.00", "228.00", 20, 2, "滤清系统", "12个月/2万公里", "缸内直喷高压滤"),
    _part(5, "AP-1005", "09G325429A", "变速箱油滤网", "采埃孚", "1087.298.368",
          ["大众朗逸 1.6L"], "6AT", "个",
          "96.00", "188.00", 15, 3, "滤清系统", "12个月/2万公里", "6AT 变速箱保养件"),
    _part(6, "AP-2001", "1K0698151E", "前刹车片", "泰明顿", "TX0402",
          ["大众速腾 1.4T", "大众朗逸 1.6L"], "陶瓷/前轮", "套",
          "168.00", "328.00", 30, 4, "制动系统", "12个月/2万公里", "低粉尘陶瓷配方"),
    _part(7, "AP-2002", "1K0698451E", "后刹车片", "泰明顿", "TX0403",
          ["大众速腾 1.4T", "大众朗逸 1.6L"], "陶瓷/后轮", "套",
          "138.00", "268.00", 30, 4, "制动系统", "12个月/2万公里", "低粉尘陶瓷配方"),
    _part(8, "AP-2003", "1K0615301AA", "前刹车盘", "天合", "DF6022",
          ["大众速腾 1.4T"], "直径288mm", "片",
          "215.00", "398.00", 20, 5, "制动系统", "24个月/4万公里", "通风打孔盘"),
    _part(9, "AP-2004", "1K0614019E", "刹车总泵", "博世", "0204W81002",
          ["大众速腾 1.4T"], "直径22mm", "个",
          "385.00", "690.00", 8, 1, "制动系统", "24个月/4万公里", "制动主缸"),
    _part(10, "AP-2005", "DOT4LV", "制动液", "博世", "DOT4LV",
          ["通用"], "DOT4 1L", "瓶",
          "45.00", "88.00", 40, 1, "制动系统", "36个月", "低粘度制动液"),
    _part(11, "AP-3001", "06H905601A", "火花塞", "博世", "FR5KPP332S",
          ["大众途观 2.0T", "大众迈腾 2.0T"], "双铂金", "个",
          "32.00", "68.00", 60, 1, "点火系统", "12个月/2万公里", "双铂金长寿命"),
    _part(12, "AP-3002", "06E905115E", "点火线圈", "博世", "0221604106",
          ["大众途观 2.0T", "大众迈腾 2.0T"], "红头", "个",
          "245.00", "458.00", 20, 1, "点火系统", "24个月/4万公里", "红头线圈"),
    _part(13, "AP-3003", "06A906433G", "曲轴位置传感器", "博世", "0261210174",
          ["大众速腾 1.4T"], "霍尔式", "个",
          "168.00", "318.00", 10, 1, "点火系统", "24个月/4万公里", "霍尔式曲轴位置传感器"),
    _part(14, "AP-4001", "06B109119A", "正时皮带", "盖茨", "CT1028",
          ["大众朗逸 1.6L", "大众速腾 1.4T"], "齿数150", "根",
          "138.00", "268.00", 25, 3, "传动系统", "24个月/4万公里", "HNBR 材质"),
    _part(15, "AP-4002", "06B109243G", "正时张紧轮", "盖茨", "T43107",
          ["大众朗逸 1.6L", "大众速腾 1.4T"], "金属轮体", "个",
          "96.00", "188.00", 25, 3, "传动系统", "24个月/4万公里", "与正时皮带配套更换"),
    _part(16, "AP-4003", "06K141017A", "离合器片", "采埃孚", "622320700",
          ["大众速腾 1.4T"], "干式双离合", "套",
          "620.00", "1180.00", 8, 3, "传动系统", "24个月/4万公里", "DSG 干式离合"),
    _part(17, "AP-4004", "1K0498203A", "半轴防尘套", "SKF", "VKJP8012",
          ["大众朗逸 1.6L"], "橡胶", "个",
          "55.00", "118.00", 30, 5, "传动系统", "12个月/2万公里", "含卡箍"),
    _part(18, "AP-5001", "1K0413031BC", "前减震器", "萨克斯", "315617000001",
          ["大众速腾 1.4T"], "气压式", "个",
          "480.00", "880.00", 10, 5, "悬挂系统", "24个月/4万公里", "气压减震"),
    _part(19, "AP-5002", "1K0411315B", "平衡杆胶套", "萨克斯", "802097",
          ["大众速腾 1.4T"], "橡胶", "个",
          "28.00", "58.00", 40, 5, "悬挂系统", "12个月/2万公里", "前稳定杆衬套"),
    _part(20, "AP-6001", "000915105DE", "蓄电池", "瓦尔塔", "VA0DIN60L",
          ["通用"], "12V/60Ah", "块",
          "420.00", "780.00", 6, 6, "电气系统", "18个月", "免维护铅酸蓄电池"),
]

#: 6 家供应商：含 1 家 C 级信用、1 家已停用
SUPPLIERS: list[dict[str, Any]] = [
    {"id": 1, "name": "博世汽车部件", "status": 1, "creditRating": "A",
     "contactPerson": "张伟", "phone": "13800000001",
     "supplyCapacity": "月供 5000 件", "brandLevel": "原厂件", "leadTimeDays": 7},
    {"id": 2, "name": "曼牌滤清器", "status": 1, "creditRating": "A",
     "contactPerson": "李芳", "phone": "13800000002",
     "supplyCapacity": "月供 8000 件", "brandLevel": "品牌件", "leadTimeDays": 5},
    {"id": 3, "name": "采埃孚传动", "status": 1, "creditRating": "B",
     "contactPerson": "王强", "phone": "13800000003",
     "supplyCapacity": "月供 3000 套", "brandLevel": "原厂件", "leadTimeDays": 12},
    {"id": 4, "name": "泰明顿制动", "status": 1, "creditRating": "C",
     "contactPerson": "赵敏", "phone": "13800000004",
     "supplyCapacity": "月供 2000 套", "brandLevel": "品牌件", "leadTimeDays": 18},
    {"id": 5, "name": "天合底盘", "status": 1, "creditRating": "B",
     "contactPerson": "陈刚", "phone": "13800000005",
     "supplyCapacity": "月供 1500 件", "brandLevel": "品牌件", "leadTimeDays": 25},
    {"id": 6, "name": "恒达汽配贸易", "status": 0, "creditRating": "D",
     "contactPerson": "刘洋", "phone": "13800000006",
     "supplyCapacity": "月供 1000 件", "brandLevel": "副厂件", "leadTimeDays": 45},
]


def _stock(
    inventory_id: int,
    part_id: int,
    part_name: str,
    quantity: int,
    safe_stock: int,
    location: str,
    batch_no: str,
) -> dict[str, Any]:
    return {
        "id": inventory_id,
        "partId": part_id,
        "partName": part_name,
        "quantity": quantity,
        "safeStock": safe_stock,
        "warehouseLocation": location,
        "batchNo": batch_no,
    }


#: 20 条库存；id 9 / 16 / 20 低于安全库存
INVENTORY: list[dict[str, Any]] = [
    _stock(1, 1, "机油滤清器", 120, 50, "A-01-03", "B20260315-01"),
    _stock(2, 2, "空气滤清器", 45, 40, "A-01-04", "B20260315-02"),
    _stock(3, 3, "空调滤清器", 45, 30, "A-02-01", "B20260310-01"),
    _stock(4, 4, "燃油滤清器", 26, 20, "A-02-02", "B20260310-02"),
    _stock(5, 5, "变速箱油滤网", 24, 15, "A-02-03", "B20260301-01"),
    _stock(6, 6, "前刹车片", 56, 30, "B-01-01", "B20260228-01"),
    _stock(7, 7, "后刹车片", 41, 30, "B-01-02", "B20260228-02"),
    _stock(8, 8, "前刹车盘", 22, 20, "B-01-03", "B20260220-01"),
    _stock(9, 9, "刹车总泵", 3, 8, "B-02-01", "B20260215-01"),
    _stock(10, 10, "制动液", 88, 40, "B-02-02", "B20260215-02"),
    _stock(11, 11, "火花塞", 210, 60, "C-01-01", "B20260320-01"),
    _stock(12, 12, "点火线圈", 31, 20, "C-01-02", "B20260320-02"),
    _stock(13, 13, "曲轴位置传感器", 14, 10, "C-01-03", "B20260318-01"),
    _stock(14, 14, "正时皮带", 30, 25, "D-01-01", "B20260305-01"),
    _stock(15, 15, "正时张紧轮", 28, 25, "D-01-02", "B20260305-02"),
    _stock(16, 16, "离合器片", 5, 8, "D-02-01", "B20260225-01"),
    _stock(17, 17, "半轴防尘套", 62, 30, "D-02-02", "B20260225-02"),
    _stock(18, 18, "前减震器", 11, 10, "E-01-01", "B20260210-01"),
    _stock(19, 19, "平衡杆胶套", 95, 40, "E-01-02", "B20260210-02"),
    _stock(20, 20, "蓄电池", 2, 6, "F-01-01", "B20260120-01"),
]

#: 3 张订单：待审核 / 已审核 / 已收货
ORDERS: list[dict[str, Any]] = [
    {"id": 1, "orderNumber": "PO20260101001",
     "orderDetail": [{"partId": 1, "quantity": 10, "unitPrice": 25.5}],
     "status": 1, "createBy": "张伟",
     "createTime": "2026-01-01 09:00:00", "expectedArrivalDate": "2026-01-10"},
    {"id": 2, "orderNumber": "PO20260101002",
     "orderDetail": [
         {"partId": 6, "quantity": 4, "unitPrice": 168.0},
         {"partId": 7, "quantity": 4, "unitPrice": 138.0},
     ],
     "status": 3, "createBy": "李芳",
     "createTime": "2026-01-05 10:30:00", "expectedArrivalDate": "2026-01-15"},
    {"id": 3, "orderNumber": "PO20260101003",
     "orderDetail": [{"partId": 11, "quantity": 20, "unitPrice": 32.0}],
     "status": 0, "createBy": "王强",
     "createTime": "2026-01-08 14:00:00", "expectedArrivalDate": "2026-01-18"},
]
