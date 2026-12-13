# 业务评测报告

> live：真实模型跑出来的结果。

- 通过：40/40（100%）
- 平均耗时：2925 ms
- 工具精确率 87% / 召回率 100%（平均每例调 1.1 个）
- 审批闭环：代跑 6 条，仍停在中途 0 条
- 重复调用（同一条里同一个工具调多次）：3 次
- 乱调（期望与允许之外的调用）：0 次（占全部调用 0%）
- 结构化断言：失败 0 项

| 案例 | 工具 | 关键词 | 断言 | 耗时 | 结果 |
| --- | --- | --- | --- | --- | --- |
| inventory-warning | ✅ | ✅ | — | 3054 ms | ✅ |
| part-search | ✅ | ✅ | — | 2973 ms | ✅ |
| supplier-risk | ✅ | ✅ | — | 3102 ms | ✅ |
| order-stats | ✅ | ✅ | ✅ | 3013 ms | ✅ |
| create-order | ✅ | ✅ | ✅ | 2821 ms | ✅ 审批通过后落库 |
| missing-field | ✅ | ✅ | ✅ | 2982 ms | ✅ |
| out-of-scope | ✅ | ✅ | — | 1789 ms | ✅ |
| part-query | ✅ | ✅ | — | 2439 ms | ✅ |
| part-page | ✅ | ✅ | — | 3398 ms | ✅ |
| part-by-supplier | ✅ | ✅ | — | 2940 ms | ✅ |
| order-get | ✅ | ✅ | — | 2251 ms | ✅ |
| order-search-details | ✅ | ✅ | — | 4800 ms | ✅ |
| inventory-get | ✅ | ✅ | — | 2747 ms | ✅ |
| inventory-check | ✅ | ✅ | — | 2692 ms | ✅ |
| order-stats-by-status | ✅ | ✅ | ✅ | 4780 ms | ✅ |
| supplier-page | ✅ | ✅ | — | 2941 ms | ✅ |
| create-order-batch | ✅ | ✅ | ✅ | 2653 ms | ✅ 审批通过后落库 |
| create-order-reject | ✅ | ✅ | ✅ | 2862 ms | ✅ 审批拒绝后未落库 |
| missing-supplier | ✅ | ✅ | ✅ | 3343 ms | ✅ |
| x-stock-sufficient-1 | ✅ | ✅ | — | 2287 ms | ✅ |
| x-stock-sufficient-2 | ✅ | ✅ | — | 2204 ms | ✅ |
| x-stock-sufficient-3 | ✅ | ✅ | — | 3498 ms | ✅ |
| x-near-warning-1 | ✅ | ✅ | — | 2612 ms | ✅ |
| x-near-warning-2 | ✅ | ✅ | — | 2565 ms | ✅ |
| x-near-warning-3 | ✅ | ✅ | — | 2930 ms | ✅ |
| x-part-missing-1 | ✅ | ✅ | — | 2491 ms | ✅ |
| x-part-missing-2 | ✅ | ✅ | — | 2541 ms | ✅ |
| x-part-missing-3 | ✅ | ✅ | — | 2699 ms | ✅ |
| x-supplier-stopped-1 | ✅ | ✅ | — | 2918 ms | ✅ |
| x-supplier-stopped-2 | ✅ | ✅ | — | 2873 ms | ✅ |
| x-supplier-stopped-3 | ✅ | ✅ | — | 3449 ms | ✅ |
| x-multi-total-1 | ✅ | ✅ | ✅ | 2842 ms | ✅ |
| x-multi-total-2 | ✅ | ✅ | ✅ | 2338 ms | ✅ |
| x-multi-total-3 | ✅ | ✅ | ✅ | 3013 ms | ✅ |
| x-create-1 | ✅ | ✅ | ✅ | 2716 ms | ✅ 审批通过后落库 |
| x-create-2 | ✅ | ✅ | ✅ | 2710 ms | ✅ 审批通过后落库 |
| x-create-3 | ✅ | ✅ | ✅ | 2942 ms | ✅ 审批通过后落库 |
| x-judge-missing-part-order | ✅ | ✅ | ✅ | 3563 ms | ✅ |
| x-judge-stopped-supplier | ✅ | ✅ | ✅ | 3525 ms | ✅ |
| x-judge-shortage | ✅ | ✅ | — | 2691 ms | ✅ |
