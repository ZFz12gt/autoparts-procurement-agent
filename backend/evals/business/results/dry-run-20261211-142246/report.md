# 业务评测报告

> dry-run：用脚本化模型重放期望调用，验证评测管线本身，不代表模型质量。

- 通过：36/36（100%）
- 平均耗时：9 ms
- 工具精确率 100% / 召回率 100%（平均每例调 1.0 个）

| 案例 | 工具命中 | 关键词 | 耗时 | 结果 |
| --- | --- | --- | --- | --- |
| inventory-warning | ✅ | ✅ | 63 ms | ✅ |
| part-search | ✅ | ✅ | 11 ms | ✅ |
| supplier-risk | ✅ | ✅ | 8 ms | ✅ |
| order-stats | ✅ | ✅ | 12 ms | ✅ |
| create-order | ✅ | ✅ | 4 ms | ✅ 中断待审批 |
| missing-field | ✅ | ✅ | 5 ms | ✅ |
| out-of-scope | ✅ | ✅ | 3 ms | ✅ |
| part-query | ✅ | ✅ | 7 ms | ✅ |
| part-page | ✅ | ✅ | 15 ms | ✅ |
| part-by-supplier | ✅ | ✅ | 11 ms | ✅ |
| order-get | ✅ | ✅ | 6 ms | ✅ |
| order-search-details | ✅ | ✅ | 6 ms | ✅ |
| inventory-get | ✅ | ✅ | 5 ms | ✅ |
| inventory-check | ✅ | ✅ | 9 ms | ✅ |
| order-stats-by-status | ✅ | ✅ | 8 ms | ✅ |
| supplier-page | ✅ | ✅ | 13 ms | ✅ |
| create-order-batch | ✅ | ✅ | 3 ms | ✅ 中断待审批 |
| missing-supplier | ✅ | ✅ | 5 ms | ✅ |
| x-stock-sufficient-1 | ✅ | ✅ | 10 ms | ✅ |
| x-stock-sufficient-2 | ✅ | ✅ | 6 ms | ✅ |
| x-stock-sufficient-3 | ✅ | ✅ | 8 ms | ✅ |
| x-near-warning-1 | ✅ | ✅ | 10 ms | ✅ |
| x-near-warning-2 | ✅ | ✅ | 6 ms | ✅ |
| x-near-warning-3 | ✅ | ✅ | 5 ms | ✅ |
| x-part-missing-1 | ✅ | ✅ | 5 ms | ✅ |
| x-part-missing-2 | ✅ | ✅ | 5 ms | ✅ |
| x-part-missing-3 | ✅ | ✅ | 7 ms | ✅ |
| x-supplier-stopped-1 | ✅ | ✅ | 6 ms | ✅ |
| x-supplier-stopped-2 | ✅ | ✅ | 6 ms | ✅ |
| x-supplier-stopped-3 | ✅ | ✅ | 8 ms | ✅ |
| x-multi-total-1 | ✅ | ✅ | 10 ms | ✅ |
| x-multi-total-2 | ✅ | ✅ | 11 ms | ✅ |
| x-multi-total-3 | ✅ | ✅ | 9 ms | ✅ |
| x-create-1 | ✅ | ✅ | 3 ms | ✅ 中断待审批 |
| x-create-2 | ✅ | ✅ | 3 ms | ✅ 中断待审批 |
| x-create-3 | ✅ | ✅ | 3 ms | ✅ 中断待审批 |
