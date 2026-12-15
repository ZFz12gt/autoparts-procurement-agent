# ERP 对接说明

这份文件回答一个问题：**把假 ERP 换成真 ERP，要改哪里、改多少。**

先明确一件事：`infrastructure/mock_erp/` 不是契约。它只是为了在没有真实 ERP 时也能把
「查询 → 分析 → 审批 → 下单」跑通。真正的契约在 `infrastructure/erp/` 四个仓储 + `mappers.py`
里——它们是唯一知道 ERP 字段名长什么样的地方。`domain/` 完全不认识 HTTP 和字段名。

## 当前对接的是哪 24 个端点

| 仓储 | 端点 | 用途 |
| --- | --- | --- |
| part | `GET /api/parts/get/{id}` | 单点查询 |
| | `GET /api/parts/search?name=` | 关键词检索 |
| | `GET /api/parts/page` | 分页（先筛后分页） |
| | `GET /api/parts/by-supplier/{id}` | 某供应商供的件 |
| | `POST /api/parts/create` | 建档（写，走审批） |
| supplier | `GET /api/suppliers/get/{id}` | 单点 |
| | `GET /api/suppliers/search?name=` | 按名字查 |
| | `GET /api/suppliers/page` | 分页 |
| | `POST /api/suppliers/create` | 建档（写） |
| | `POST /api/suppliers/status/{id}` | 停用/启用（写） |
| inventory | `GET /api/inventory/get/{id}` | 单条 |
| | `GET /api/inventory/page` | 分页 |
| | `GET /api/inventory/check` | 全库盘点（逐行汇总） |
| | `GET /api/inventory/overview` | 全库总览（按分类聚合，固定 6 行） |
| | `GET /api/inventory/warning` | 低于安全库存的批次 |
| | `POST /api/inventory/inbound` | 入库（写） |
| | `POST /api/inventory/outbound` | 出库（写） |
| order | `GET /api/orders/get/{id}` | 单张 |
| | `GET /api/orders/page` | 分页（含日期范围与状态筛选） |
| | `GET /api/orders/details` | 明细 |
| | `GET /api/orders/statistics` | 按状态/日期汇总 |
| | `POST /api/orders/create` | 下单（写，走审批） |
| | `POST /api/orders/update/{id}` | 改单（写） |
| | `POST /api/orders/status/{id}` | 状态流转（写） |

23 个 MCP 业务工具都落在这 24 个 ERP 调用上，工具层不认识字段名。

## 字段对照

ERP 的字段名只在 `mappers.py` 出现一次。换 ERP 时**按下表改映射，别改领域实体**。

### 零部件 `to_part`

| ERP 字段 | 领域字段 `Part` | 类型/取值 |
| --- | --- | --- |
| `id` | `id` | int |
| `partCode` | `part_code` | str，内部编码（AP-xxxx） |
| `oemNumber` | `oem_number` | str，原厂件号 |
| `name` | `name` | str |
| `brand` / `model` | `brand` / `model` | str |
| `applicableModels` | `applicable_models` | list[str] → tuple |
| `specification` / `unit` | `specification` / `unit` | str |
| `purchasePrice` / `suggestedRetailPrice` | 同名 | 金额，入站转 `Decimal` |
| `stockWarningValue` | `stock_warning_value` | int |
| `supplierId` | `supplier_id` | int |
| `category` | `category` | 枚举 `PartCategory`，只接受 6 个中文分类 |
| `warrantyPeriod` | `warranty_period` | str |
| `description` | `description` | 可缺省 |

`PartCategory` 取值：滤清系统 / 制动系统 / 点火系统 / 传动系统 / 悬挂系统 / 电气系统。
**多一个分类会让整页零部件的读取报 system 错误**——这是有意为之，分类一旦发散，
按分类聚合的统计就碎成一片。

### 供应商 `to_supplier`

| ERP 字段 | 领域字段 `Supplier` | 类型/取值 |
| --- | --- | --- |
| `id` / `name` | 同名 | int / str |
| `status` | `status` | 枚举 `SupplierStatus`：0=停用 1=合作中 |
| `creditRating` | `credit_rating` | 枚举 `CreditRating`：A/B/C/D |
| `contactPerson` / `phone` | 同名 | str |
| `supplyCapacity` | `supply_capacity` | str（如「月供 5000 件」） |
| `brandLevel` | `brand_level` | 枚举 `BrandLevel`：原厂件/品牌件/副厂件 |
| `leadTimeDays` | `lead_time_days` | int，0~120 |

### 库存 `to_inventory`

| ERP 字段 | 领域字段 `Inventory` | 说明 |
| --- | --- | --- |
| `id` | `id` | 库存记录 ID（不是零部件 ID） |
| `partId` / `partName` | `part_id` / `part_name` | 同一零部件可有多批次 |
| `quantity` | `quantity` | 非负整数 |
| `safeStock` | `safe_stock` | 非负整数；`quantity < safe_stock` 即预警 |
| `warehouseLocation` / `batchNo` | 同名 | str |

### 订单 `to_order`

| ERP 字段 | 领域字段 `PurchaseOrder` | 说明 |
| --- | --- | --- |
| `id` / `orderNumber` | `id` / `order_number` | 订单号唯一，重复即 409 |
| `orderDetail[]` | `details` | 每项 `partId` / `quantity` / `unitPrice` |
| `status` | `status` | 0 待审核 → 1 已审核 → 2 已发货 → 3 已收货 → 4 已完成，只能前进 |
| `createBy` / `createTime` | `create_by` / `create_time` | 时间入站是 `yyyy-MM-dd HH:mm:ss` 字符串 |
| `expectedArrivalDate` | `expected_arrival_date` | `yyyy-MM-dd`，可缺省 |

## 换成真 ERP 要改的文件

按顺序，越靠后越不该动：

| # | 文件 | 改什么 |
| --- | --- | --- |
| 1 | `infrastructure/erp/mappers.py` | 字段名、金额格式、时间格式、枚举取值 |
| 2 | `infrastructure/erp/*_repository.py` | 端点路径、分页参数名、筛选参数名 |
| 3 | `infrastructure/erp/client.py` | 鉴权头、错误码到 `error_type` 的归类 |
| 4 | `settings.py`（`erp_base_url` / `erp_timeout_seconds` / `erp_max_retries`） | 环境变量 |
| — | `domain/`、`mcp/tools/`、`agent/`、前端 | **不用动** |

第 4 行之后（`domain/`、`mcp/`、`agent/`、前端）不用动，是分层契约兜住的
（`import-linter` 4 条规则在 CI 里跑）。
如果你发现改真 ERP 时必须动 `domain/`，那说明这次对接暴露了领域模型的缺口，
应该先补领域，而不是把 ERP 的字段名放进领域层。

## 已知差异与风险

这些是假 ERP 没有、真 ERP 会有的东西。接的时候逐条过：

| 风险 | 现在的样子 | 真 ERP 上要处理 |
| --- | --- | --- |
| 分页从 0 还是 1 开始 | 假 ERP 从 1 开始 | 多数国产 ERP 从 1，部分中间件从 0：改 `_page` 与仓储的 `current` 换算 |
| 金额精度 | 响应是 float，入站转 `Decimal` | 有的 ERP 返回字符串、有的返回「分」为单位的整数：改 `_money` |
| 时间格式 | `yyyy-MM-dd HH:mm:ss` | 有的用 ISO8601 带时区、有的用毫秒时间戳：改 `_to_datetime` |
| 状态值域 | 订单 0~4、供应商 0/1 | 供应商状态有的用 `"ACTIVE"` 字符串、有的用 1/2：改 `from_erp` |
| 鉴权 | 无 | 改 `client.py` 加头；令牌过期要重试一次而不是把 401 当业务错误 |
| 限流 | 无 | `erp_max_retries` 现在是网络错误重试，限流要退避（429）后重试 |
| 全表扫 | `inventory_check` 不带参数走 `/api/inventory/overview`，只拿回 6 行分类汇总 | 真 ERP 上这个汇总要下推到数据库（索引/物化视图）；没有汇总接口就必须在仓储里翻页聚合，别把上万行拉回进程 |
| 写操作的幂等 | 订单号重复返回 409 | 真 ERP 可能不查重：需要客户端生成幂等键，否则超时重试会下两张单 |

最后一条最值得先确认：**下单接口有没有幂等保证**。没有的话，一次超时重试就是两张真实采购单。
