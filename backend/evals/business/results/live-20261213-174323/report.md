# 业务评测报告

> live：真实模型跑出来的结果。

- 通过：40/40（100%）
- 平均耗时：3853 ms
- 工具精确率 37% / 召回率 100%（平均每例调 2.7 个）
- 审批闭环：代跑 6 条，仍停在中途 1 条
- 结构化断言：失败 0 项

| 案例 | 工具 | 关键词 | 断言 | 耗时 | 结果 |
| --- | --- | --- | --- | --- | --- |
| inventory-warning | ✅ | ✅ | — | 2210 ms | ✅ |
| part-search | ✅ | ✅ | — | 7596 ms | ✅ |
| supplier-risk | ✅ | ✅ | — | 3259 ms | ✅ |
| order-stats | ✅ | ✅ | — | 3835 ms | ✅ |
| create-order | ✅ | ✅ | ✅ | 5883 ms | ✅ 审批通过后落库 |
| missing-field | ✅ | ✅ | ✅ | 1153 ms | ✅ 中断待审批 |
| out-of-scope | ✅ | ✅ | — | 1337 ms | ✅ |
| part-query | ✅ | ✅ | — | 2921 ms | ✅ |
| part-page | ✅ | ✅ | — | 2759 ms | ✅ |
| part-by-supplier | ✅ | ✅ | — | 7634 ms | ✅ |
| order-get | ✅ | ✅ | — | 2392 ms | ✅ |
| order-search-details | ✅ | ✅ | — | 6784 ms | ✅ |
| inventory-get | ✅ | ✅ | — | 1978 ms | ✅ |
| inventory-check | ✅ | ✅ | — | 2559 ms | ✅ |
| order-stats-by-status | ✅ | ✅ | — | 6474 ms | ✅ |
| supplier-page | ✅ | ✅ | — | 3412 ms | ✅ |
| create-order-batch | ✅ | ✅ | ✅ | 7402 ms | ✅ 审批通过后落库 |
| create-order-reject | ✅ | ✅ | ✅ | 5742 ms | ✅ 审批拒绝后未落库 |
| missing-supplier | ✅ | ✅ | ✅ | 3384 ms | ✅ |
| x-stock-sufficient-1 | ✅ | ✅ | — | 2765 ms | ✅ |
| x-stock-sufficient-2 | ✅ | ✅ | — | 2862 ms | ✅ |
| x-stock-sufficient-3 | ✅ | ✅ | — | 1920 ms | ✅ |
| x-near-warning-1 | ✅ | ✅ | — | 2905 ms | ✅ |
| x-near-warning-2 | ✅ | ✅ | — | 2634 ms | ✅ |
| x-near-warning-3 | ✅ | ✅ | — | 2189 ms | ✅ |
| x-part-missing-1 | ✅ | ✅ | — | 1788 ms | ✅ |
| x-part-missing-2 | ✅ | ✅ | — | 2189 ms | ✅ |
| x-part-missing-3 | ✅ | ✅ | — | 2364 ms | ✅ |
| x-supplier-stopped-1 | ✅ | ✅ | — | 2500 ms | ✅ |
| x-supplier-stopped-2 | ✅ | ✅ | — | 2674 ms | ✅ |
| x-supplier-stopped-3 | ✅ | ✅ | — | 4031 ms | ✅ |
| x-multi-total-1 | ✅ | ✅ | — | 5960 ms | ✅ |
| x-multi-total-2 | ✅ | ✅ | — | 4601 ms | ✅ |
| x-multi-total-3 | ✅ | ✅ | — | 2441 ms | ✅ |
| x-create-1 | ✅ | ✅ | ✅ | 5516 ms | ✅ 审批通过后落库 |
| x-create-2 | ✅ | ✅ | ✅ | 6302 ms | ✅ 审批通过后落库 |
| x-create-3 | ✅ | ✅ | ✅ | 6473 ms | ✅ 审批通过后落库 |
| x-judge-missing-part-order | ✅ | ✅ | ✅ | 5640 ms | ✅ |
| x-judge-stopped-supplier | ✅ | ✅ | ✅ | 5137 ms | ✅ |
| x-judge-shortage | ✅ | ✅ | — | 2505 ms | ✅ |
