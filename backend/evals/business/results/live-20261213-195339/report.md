# 业务评测报告

> live：真实模型跑出来的结果。

- 通过：40/40（100%）
- 平均耗时：3365 ms
- 工具精确率 56% / 召回率 100%（平均每例调 1.8 个）
- 审批闭环：代跑 6 条，仍停在中途 0 条
- 重复调用（同一条里同一个工具调多次）：3 次
- 乱调（期望与允许之外的调用）：4 次（占全部调用 6%）
- 结构化断言：失败 0 项

| 案例 | 工具 | 关键词 | 断言 | 耗时 | 结果 |
| --- | --- | --- | --- | --- | --- |
| inventory-warning | ✅ | ✅ | — | 2570 ms | ✅ |
| part-search | ✅ | ✅ | — | 2669 ms | ✅ |
| supplier-risk | ✅ | ✅ | — | 3359 ms | ✅ |
| order-stats | ✅ | ✅ | ✅ | 3000 ms | ✅ |
| create-order | ✅（乱调 1） | ✅ | ✅ | 5557 ms | ✅ 审批通过后落库 |
| missing-field | ✅ | ✅ | ✅ | 3031 ms | ✅ |
| out-of-scope | ✅ | ✅ | — | 1318 ms | ✅ |
| part-query | ✅ | ✅ | — | 2880 ms | ✅ |
| part-page | ✅ | ✅ | — | 2875 ms | ✅ |
| part-by-supplier | ✅ | ✅ | — | 3309 ms | ✅ |
| order-get | ✅ | ✅ | — | 1979 ms | ✅ |
| order-search-details | ✅（乱调 1） | ✅ | — | 6885 ms | ✅ |
| inventory-get | ✅ | ✅ | — | 2150 ms | ✅ |
| inventory-check | ✅ | ✅ | — | 2420 ms | ✅ |
| order-stats-by-status | ✅ | ✅ | ✅ | 2685 ms | ✅ |
| supplier-page | ✅ | ✅ | — | 2885 ms | ✅ |
| create-order-batch | ✅ | ✅ | ✅ | 5826 ms | ✅ 审批通过后落库 |
| create-order-reject | ✅ | ✅ | ✅ | 6164 ms | ✅ 审批拒绝后未落库 |
| missing-supplier | ✅ | ✅ | ✅ | 4582 ms | ✅ |
| x-stock-sufficient-1 | ✅ | ✅ | — | 2598 ms | ✅ |
| x-stock-sufficient-2 | ✅ | ✅ | — | 2397 ms | ✅ |
| x-stock-sufficient-3 | ✅ | ✅ | — | 2118 ms | ✅ |
| x-near-warning-1 | ✅ | ✅ | — | 3054 ms | ✅ |
| x-near-warning-2 | ✅ | ✅ | — | 2680 ms | ✅ |
| x-near-warning-3 | ✅ | ✅ | — | 1960 ms | ✅ |
| x-part-missing-1 | ✅ | ✅ | — | 1947 ms | ✅ |
| x-part-missing-2 | ✅（乱调 1） | ✅ | — | 3973 ms | ✅ |
| x-part-missing-3 | ✅ | ✅ | — | 2251 ms | ✅ |
| x-supplier-stopped-1 | ✅ | ✅ | — | 2879 ms | ✅ |
| x-supplier-stopped-2 | ✅ | ✅ | — | 2722 ms | ✅ |
| x-supplier-stopped-3 | ✅ | ✅ | — | 4238 ms | ✅ |
| x-multi-total-1 | ✅ | ✅ | ✅ | 2852 ms | ✅ |
| x-multi-total-2 | ✅ | ✅ | ✅ | 2675 ms | ✅ |
| x-multi-total-3 | ✅ | ✅ | ✅ | 2490 ms | ✅ |
| x-create-1 | ✅ | ✅ | ✅ | 6035 ms | ✅ 审批通过后落库 |
| x-create-2 | ✅ | ✅ | ✅ | 5456 ms | ✅ 审批通过后落库 |
| x-create-3 | ✅ | ✅ | ✅ | 6325 ms | ✅ 审批通过后落库 |
| x-judge-missing-part-order | ✅（乱调 1） | ✅ | ✅ | 4487 ms | ✅ |
| x-judge-stopped-supplier | ✅ | ✅ | ✅ | 2400 ms | ✅ |
| x-judge-shortage | ✅ | ✅ | — | 2902 ms | ✅ |
