# 可观测性

两个脚本，看的东西不一样：

| 脚本 | 看什么 | 数据从哪来 |
|---|---|---|
| `collect.py` | 服务端实际做了什么：每轮走了哪些阶段、调了哪些工具、模型调了几次、花了多少 token、慢在哪 | `GET /api/traces` |
| `drive_cases.py` | 用户实际经历了什么：首 token 多久、整轮多久、收到哪些事件；可选把客户端记录与服务端 trace 对账 | 直接打 `/api/chat` 的 SSE |

两个都要，因为**服务端快不等于用户快**：模型吐字前的等待、SSE 缓冲、评审多跑一轮，
只体现在客户端侧。对不上就说明有一边在骗自己，所以 `--reconcile` 专门抓这种情况。

## 跑法

```bash
cd backend

# 服务在跑（mock-erp + mcp + 任意 OpenAI 兼容端点）
uv run python -m evals.observability.drive_cases --url http://127.0.0.1:8000 \
  --rounds 3 --reconcile
uv run python -m evals.observability.collect --url http://127.0.0.1:8000 \
  --out evals/observability/results/latest.json

# 没有服务也能重算：从已存的记录重新汇总，零成本
uv run python -m evals.observability.collect --file evals/observability/results/latest.json
```

`--rounds` 不是为了多跑几题，是因为**4 条样本的 p95 就是最大值**：一轮 4 条，
三轮 12 条，分位数才有意义。

## 实测（12 轮 / 真模型 `deepseek-v4.1-flash`）

服务端（`results/latest.json`，12 条 trace，9 done + 3 approval）：

| 指标 | 实测 |
|---|---|
| 整轮耗时（仅 done）p50 / p95 | 3,887 ms / 5,352 ms |
| 首 token p50 / p95 | 1,540 ms / 2,254 ms |
| **模型耗时占比 p50** | **91%** |
| 模型调用 | 18 次；input 182,756 / output 2,867 tokens |
| 单次模型调用 p50 / p95 | 1,114 ms / 2,771 ms |
| 工具失败 / 重复调用 | 0 / 0 |
| 进入评审的比例 | 75% |

客户端侧（`results/last_cases.json`，同样 12 条）：

| 指标 | 实测 |
|---|---|
| 首 token p50 / p95 | 1,635 ms / 1,969 ms |
| 整轮 p50 / p95 | 3,703 ms / 4,998 ms |
| 客户端与服务端对账问题 | 0 条 |

两组数不能直接逐项比：服务端时延只算 `done`（9 条），客户端整轮算了全部 12 条
（含 3 条停在审批的）。口径已在 `collect.py` 里写明，混着看会得出「服务端比客户端慢」
这种不存在的结论。

数据能说明的两件事：

- **慢在模型**。91% 的墙钟时间在模型上，工具失败率 0%、单次工具调用在百毫秒级。
  优化工具、加缓存、换更快的 ERP 都改不了这个数；要快只能动模型（流式首字、
  减少模型调用次数、降思考预算）。
- **首 token 与整轮的差距很大**（1.5 s vs 3.9 s）。用户看到第一个字之后还要等 2 s
  才结束，这段时间主要是第二轮模型调用（拿到工具结果后组织回答）——这正好是
  前端“逐字输出”体验存亡的地方。

## trace 字段（汇总用到的）

服务端落库的记录在 `GET /api/traces`，字段含义与读法见
[docs/OBSERVABILITY.md](../../docs/OBSERVABILITY.md)。这里只补汇总脚本额外用到的两个字段：

- `route` / `review`：路由来源（rule / model / fallback / explicit）与评审结论；
- `toolCount`：含被上限丢掉的（`MAX_TOOL_SPANS`）。

口径：`modelCalls` / `modelMs` / token 只包含**图内**的模型调用，路由器与评审在
`chat.py` 的循环里、图外发生，算在整轮 `durationMs` 里。所以 `modelTimeRatio` 是下界，不是全量。

## `collect.py` 汇总出什么

`turns` 与状态分布、时延分位（只算 `done`）、首 token 分位、模型耗时占比、
模型调用次数与 token、单次模型耗时、工具失败率、**重复调用**（同一条里同一个工具调多次）、
路由来源、进入评审的比例。

读数时记住三条：

- 时延只算 `done`：审批中断与报错回合的耗时不代表模型速度，但它们**确实花了 token**，
  所以 token 口径包含全部回合；
- `firstTokenMs` 为 `null` 不是 0：没吐字的回合不进这个分布，否则平均值会被拉低；
- `redundantToolCalls` 比总调用数有用：总数跟着轮次涨，重复数只跟着坏习惯涨。

## Langfuse

Langfuse 是**额外**一条路，不是启动依赖：配了 `LANGFUSE_*` 且装了包
（`uv sync --extra observability`）才会挂回调，没配就是空元组。
配置方式与版本坑见 [docs/OBSERVABILITY.md](../../docs/OBSERVABILITY.md#langfuse可选)。

验证有没有真的送到（只看数量，不看正文）：

```bash
curl -s -u "$LANGFUSE_PUBLIC_KEY:$LANGFUSE_SECRET_KEY" \
  "$LANGFUSE_HOST/api/public/v2/observations?limit=100" | head -c 300
```

## `results/` 里有什么

- `latest.json`：服务端 trace 汇总 + 原始记录，可用 `--file` 重算上面那张表。
- `last_cases.json`：`drive_cases` 的客户端侧结果（首 token / 整轮 / 事件序列 / 对账问题）。

这个目录在 `.gitignore` 里（每次跑都变），仓库里只留**一份样例**，用 `git add -f` 加进来。
上面两张表就是这份样例的数字，不想信文字就自己重算：

```bash
uv run python -m evals.observability.collect --file evals/observability/results/latest.json
```

提交前的两条底线：题目必须是固定的 eval 用例（`drive_cases.CASES`），不能带真实用户
提问；文件里有 `sessionId` / 题干，没有密钥与正文以外的业务数据。要比较两个版本时，
先确认两边是同一套题、同一个模型、同样跑了几轮，否则比的是噪声。
