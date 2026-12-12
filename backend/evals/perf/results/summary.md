# 长会话膨胀：修复前后实测

环境：真模型（DeepSeek）+ 真 MongoDB 7 + 真 MCP 工具链，同一句提问逐轮连问。
脚本：`backend/evals/perf/growth_bench.py`，原始数据：`before.csv` / `after.csv`。

## 修复前（10 轮，会话在第 9 轮报废）

| 指标 | 第 1 轮 | 第 8 轮 |
| --- | --- | --- |
| state 消息数 | 6 | 102 |
| 其中 AI 消息 | 2 | 45 |
| 同一句提问出现次数 | 1 | 36 |
| 会话存储里真实条数 | 2 | 16 |
| 单轮最大 prompt | 6 条 / 2,474 字 | 102 条 / 28,551 字 |
| 单轮 input tokens | 17,343 | 46,014 |
| 单轮耗时 | 4.55 s | 7.50 s |
| checkpoint 累计落库 | 80 KB | 5,589 KB |
| state 序列化体积 | 4.7 KB | 74.2 KB |

第 9 轮起每轮直接返回 `模型调用次数超过上限（50 次）`，耗时 0.06 s，刷新不恢复。
前 8 轮累计 input tokens 233,279 / output 4,543。

## 修复后（25 轮，未触上限）

| 指标 | 第 1 轮 | 第 8 轮 | 第 25 轮 |
| --- | --- | --- | --- |
| state 消息数 | 6 | 20 | 54（= 2N+4） |
| 同一句提问出现次数 | 1 | 8 | 25（= 轮数） |
| 单轮最大 prompt | 6 条 / 2,488 字 | 20 条 / 6,588 字 | 54 条 / 17,211 字 |
| 单轮 input tokens | 17,361 | 22,167 | 34,308 |
| 单轮耗时 | 3.94 s | 3.80 s | 4.11 s |
| checkpoint 累计落库 | 80 KB | 1,617 KB | 12,175 KB |

## 同轮次对比（前 8 轮）

| 指标 | 修复前 | 修复后 | 变化 |
| --- | --- | --- | --- |
| state 消息数 | 102 | 20 | −80% |
| 单轮 prompt 字符 | 28,551 | 6,588 | −77% |
| 累计 input tokens | 233,279 | 158,282 | −32% |
| checkpoint 累计落库 | 5,589 KB | 1,617 KB | −71% |
| 平均单轮耗时 | 7.71 s | 4.33 s | −44% |
| 会话寿命 | 第 9 轮报废 | 25 轮无报错 | — |

state 增长：修复前二次（第 N 轮约 N² 条，实测 102 条对应真实历史 16 条），
修复后线性（2N+4）。

## 改了什么

1. `api/routers/chat.py`：图输入前置 `RemoveMessage(id=REMOVE_ALL_MESSAGES)`，先清空再写
   「历史 + 本轮」。存储重建出来的消息没有 id，`add_messages` 只按 id 去重，所以原来的
   「历史当新消息追加」每次都成功，历史被整份叠加。
2. `agent/harness/limits.py`：`_turn_messages()` 只取最后一条 `HumanMessage` 之后的消息，
   模型/工具计数从「会话累计」变成「本轮累计」。原实现数 state 里全部 AIMessage，
   聊到第 9 轮第一次调用前就已超 50。
3. 三个回归测试（无修复时全红，有修复时全绿）：
   `test_previous_turns_do_not_eat_the_budget`、
   `test_previous_tool_calls_do_not_eat_the_budget`、
   `test_repeated_turns_do_not_duplicate_history`（用 `RebuildingStore` 复现 Mongo 读路径）。
