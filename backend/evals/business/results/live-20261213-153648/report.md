# 业务评测报告

> live：真实模型跑出来的结果。

- 通过：38/39（97%）
- 平均耗时：3127 ms
- 工具精确率 47% / 召回率 100%（平均每例调 2.1 个）

| 案例 | 工具命中 | 关键词 | 耗时 | 结果 |
| --- | --- | --- | --- | --- |
| inventory-warning | ✅ | ✅ | 2203 ms | ✅ |
| part-search | ✅ | ✅ | 6370 ms | ✅ |
| supplier-risk | ✅ | ✅ | 2740 ms | ✅ |
| order-stats | ✅ | ✅ | 4600 ms | ✅ |
| create-order | ✅ | ✅ | 2975 ms | ✅ 中断待审批 |
| missing-field | ✅ | ✅ | 901 ms | ✅ 中断待审批 |
| out-of-scope | ✅ | ✅ | 1152 ms | ✅ |
| part-query | ✅ | ✅ | 2456 ms | ✅ |
| part-page | ✅ | ✅ | 2613 ms | ✅ |
| part-by-supplier | ✅ | ✅ | 4508 ms | ✅ |
| order-get | ✅ | ✅ | 2970 ms | ✅ |
| order-search-details | ✅ | ✅ | 5393 ms | ✅ |
| inventory-get | ✅ | ✅ | 1810 ms | ✅ |
| inventory-check | ✅ | ✅ | 1913 ms | ✅ |
| order-stats-by-status | ✅ | ✅ | 4726 ms | ✅ |
| supplier-page | ✅ | ✅ | 3246 ms | ✅ |
| create-order-batch | ✅ | ✅ | 3504 ms | ✅ 中断待审批 |
| missing-supplier | ✅ | ✅ | 2789 ms | ✅ |
| x-stock-sufficient-1 | ✅ | ✅ | 2142 ms | ✅ |
| x-stock-sufficient-2 | ✅ | ✅ | 2016 ms | ✅ |
| x-stock-sufficient-3 | ✅ | ✅ | 2029 ms | ✅ |
| x-near-warning-1 | ✅ | ✅ | 2951 ms | ✅ |
| x-near-warning-2 | ✅ | ✅ | 2124 ms | ✅ |
| x-near-warning-3 | ✅ | ✅ | 2051 ms | ✅ |
| x-part-missing-1 | ✅ | ✅ | 1978 ms | ✅ |
| x-part-missing-2 | ✅ | ✅ | 2056 ms | ✅ |
| x-part-missing-3 | ✅ | ✅ | 2581 ms | ✅ |
| x-supplier-stopped-1 | ✅ | ✅ | 2279 ms | ✅ |
| x-supplier-stopped-2 | ✅ | ✅ | 2924 ms | ✅ |
| x-supplier-stopped-3 | ✅ | ✅ | 4041 ms | ✅ |
| x-multi-total-1 | ✅ | ✅ | 4559 ms | ✅ |
| x-multi-total-2 | ✅ | ✅ | 2546 ms | ✅ |
| x-multi-total-3 | ✅ | ✅ | 2279 ms | ✅ |
| x-create-1 | ✅ | ✅ | 3205 ms | ✅ 中断待审批 |
| x-create-2 | ✅ | ✅ | 3613 ms | ✅ 中断待审批 |
| x-create-3 | ✅ | ✅ | 4563 ms | ✅ 中断待审批 |
| x-judge-missing-part-order | ✅ | 缺 不存在 | 4282 ms | ❌ 未达标 |
| x-judge-stopped-supplier | ✅ | ✅ | 8551 ms | ✅ |
| x-judge-shortage | ✅ | ✅ | 2321 ms | ✅ |

## 未通过的案例

### x-judge-missing-part-order
- 提问：给 9999 号零部件下 3 件的采购单，创建人张三
- 实际工具：part_query、ask_missing_fields
- 回答：已弹出补填写表单，请填写以下内容后我再继续：

| 字段 | 是否必填 | 说明 |
|---|---|---|
| 零部件名称或关键词 | 必填 | 我会据此搜索真实零部件 ID；9999 查不到，因此不能直接使用 |
| 供应商名称 | 必填 | 采购单必须关联到状态为「合作中」的供应商 |
| 采购单价（元） | 必填 | 我不会凭空编价，需你确认 |
| 预计到货日 | 选填 | 留空即可
