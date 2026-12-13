# 业务评测报告

> live：真实模型跑出来的结果。

- 通过：40/40（100%）
- 平均耗时：2780 ms
- 工具精确率 83% / 召回率 100%（平均每例调 1.2 个）
- 审批闭环：代跑 6 条，仍停在中途 0 条
- 重复调用（同一条里同一个工具调多次）：6 次
- 乱调（期望与允许之外的调用）：1 次（占全部调用 2%）
- 结构化断言：失败 0 项

| 案例 | 工具 | 关键词 | 断言 | 耗时 | 结果 |
| --- | --- | --- | --- | --- | --- |
| inventory-warning | ✅ | ✅ | — | 2816 ms | ✅ |
| part-search | ✅ | ✅ | — | 2590 ms | ✅ |
| supplier-risk | ✅ | ✅ | — | 2598 ms | ✅ |
| order-stats | ✅ | ✅ | ✅ | 2675 ms | ✅ |
| create-order | ✅ | ✅ | ✅ | 2133 ms | ✅ 审批通过后落库 |
| missing-field | ✅ | ✅ | ✅ | 3226 ms | ✅ |
| out-of-scope | ✅ | ✅ | — | 1364 ms | ✅ |
| part-query | ✅ | ✅ | — | 2494 ms | ✅ |
| part-page | ✅ | ✅ | — | 3624 ms | ✅ |
| part-by-supplier | ✅ | ✅ | — | 3155 ms | ✅ |
| order-get | ✅ | ✅ | — | 2658 ms | ✅ |
| order-search-details | ✅ | ✅ | — | 5138 ms | ✅ |
| inventory-get | ✅ | ✅ | — | 2259 ms | ✅ |
| inventory-check | ✅ | ✅ | — | 2657 ms | ✅ |
| order-stats-by-status | ✅ | ✅ | ✅ | 2897 ms | ✅ |
| supplier-page | ✅ | ✅ | — | 3094 ms | ✅ |
| create-order-batch | ✅ | ✅ | ✅ | 2856 ms | ✅ 审批通过后落库 |
| create-order-reject | ✅ | ✅ | ✅ | 3256 ms | ✅ 审批拒绝后未落库 |
| missing-supplier | ✅ | ✅ | ✅ | 3287 ms | ✅ |
| x-stock-sufficient-1 | ✅ | ✅ | — | 2747 ms | ✅ |
| x-stock-sufficient-2 | ✅ | ✅ | — | 2529 ms | ✅ |
| x-stock-sufficient-3 | ✅ | ✅ | — | 2797 ms | ✅ |
| x-near-warning-1 | ✅ | ✅ | — | 2700 ms | ✅ |
| x-near-warning-2 | ✅ | ✅ | — | 2494 ms | ✅ |
| x-near-warning-3 | ✅ | ✅ | — | 2155 ms | ✅ |
| x-part-missing-1 | ✅ | ✅ | — | 2126 ms | ✅ |
| x-part-missing-2 | ✅ | ✅ | — | 2155 ms | ✅ |
| x-part-missing-3 | ✅ | ✅ | — | 2319 ms | ✅ |
| x-supplier-stopped-1 | ✅ | ✅ | — | 2229 ms | ✅ |
| x-supplier-stopped-2 | ✅ | ✅ | — | 2643 ms | ✅ |
| x-supplier-stopped-3 | ✅ | ✅ | — | 2664 ms | ✅ |
| x-multi-total-1 | ✅ | ✅ | ✅ | 2855 ms | ✅ |
| x-multi-total-2 | ✅ | ✅ | ✅ | 2674 ms | ✅ |
| x-multi-total-3 | ✅ | ✅ | ✅ | 2499 ms | ✅ |
| x-create-1 | ✅ | ✅ | ✅ | 2382 ms | ✅ 审批通过后落库 |
| x-create-2 | ✅ | ✅ | ✅ | 3382 ms | ✅ 审批通过后落库 |
| x-create-3 | ✅ | ✅ | ✅ | 2870 ms | ✅ 审批通过后落库 |
| x-judge-missing-part-order | ✅ | ✅ | ✅ | 2369 ms | ✅ |
| x-judge-stopped-supplier | ✅（乱调 1） | ✅ | ✅ | 5603 ms | ✅ |
| x-judge-shortage | ✅ | ✅ | — | 2218 ms | ✅ |
