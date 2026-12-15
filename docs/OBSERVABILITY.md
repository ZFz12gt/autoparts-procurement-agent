# 可观测性

## 一条 trace 里有什么

每个回合（一次 `POST /api/chat`，或一次审批恢复）结束时会写一条记录：

```json
{
  "traceId": "faeb9bab9901",
  "sessionId": "77c0d9d5...",
  "question": "按状态汇总一下采购金额，并说明统计口径",
  "status": "done",
  "phases": ["planning", "executing", "reviewing", "result"],
  "tools": [{"name": "order_statistics", "durationMs": 13, "ok": true, "errorType": null}],
  "toolCount": 1,
  "attempts": 1,
  "durationMs": 4983,
  "firstTokenMs": 1540,
  "modelCalls": 2,
  "inputTokens": 20516,
  "outputTokens": 561,
  "modelMs": 3485,
  "modelTimeRatio": 0.699,
  "models": [
    {
      "name": "ChatDeepSeek",
      "model": "deepseek-v4.1-flash",
      "durationMs": 777,
      "inputTokens": 10166,
      "outputTokens": 22,
      "ok": true
    },
    {
      "name": "ChatDeepSeek",
      "model": "deepseek-v4.1-flash",
      "durationMs": 2708,
      "inputTokens": 10350,
      "outputTokens": 539,
      "ok": true
    }
  ]
}
```

`modelCalls` 是 2：先决定调哪个工具，再拿着工具结果作答。`modelMs` 是两条之和
（777 + 2708 = 3485），`modelTimeRatio` = 3485 ÷ 4983 = 70%。

- `status`：`done` / `approval`（停在审批）/ `error` / `no_answer`
- `attempts`：评审打回重跑了几次；`review` 字段在评审发生时才有
- `tools[].durationMs`：按 `run_id` 配对 start/end，同名工具在一轮里被调多次也不会错位
- 被中间件兜底拦下的工具没有 end 事件，但同样会记一条 `ok: false` 的 span
- `firstTokenMs`：第一个 token 发出去的时刻。没吐过字（停在审批、纯报错）就是 `null`，不是 0
- `modelCalls` / `inputTokens` / `outputTokens` / `modelMs`：只算**图内**的模型调用。
  路由器与评审在图的循环外发生，不进这几栏（它们的耗时算在 `durationMs` 里）
- `modelTimeRatio` = `modelMs ÷ durationMs`。**读 trace 先看这一个数**

## 开关

`harness.yaml` 的 `observability.trace_phase_transitions`（默认 `true`）决定要不要落 trace：
关掉后请求路径上一次写入都不做，`/api/traces` 查不到记录，但阶段、答案、`done` 帧完全不变。
排查线上问题时临时止血用，不用改代码重发版。写坏了（非布尔）会降级回默认值并打 ERROR 日志。

## 怎么查

```bash
curl 'http://localhost:8000/api/traces?session_id=<id>&limit=20'
```

服务端同时会打一行结构化日志（`logger=autoparts.agent.tracing`，`event` 以 `trace ` 开头），
接 Loki/ELK 后按 `traceId` 搜即可。

## 存在哪

| 配置 | 存储 | 重启后 |
|---|---|---|
| 无 `MONGO_URI` | 进程内环形缓冲（200 条） | 丢 |
| 有 `MONGO_URI` | MongoDB `harness_traces` 集合 | 留 |

## 慢在哪：先看模型耗时占比

只记工具耗时的 trace 会给人一个错误结论：工具都很快，所以没得优化。实测 12 轮真模型，
`modelTimeRatio` 的中位数是 **0.91**——九成时间在等模型。

| 情形 | 读法 |
|---|---|
| `modelTimeRatio` 高（>0.7） | 慢在模型。工具失败率、工具耗时、ERP 接口都不用查；要动就动模型调用次数与思考预算 |
| 低，且某工具 `durationMs` 高 | 慢在工具或它背后的 ERP 接口 |
| 低，工具也不慢 | 慢在流程：评审打回（看 `attempts`）、阶段切换 |
| `firstTokenMs` 接近 `durationMs` | 用户相当于「等完才看到字」，流式白做了 |

前三行按顺序判断慢在哪一层，第一个命中的就是原因；第四行是独立的体感问题，与前三行并行看。

## Langfuse（可选）

本地这条 trace 已经够排查，Langfuse 是**额外**的一条路：放进它的 UI 里跨会话看。

```bash
cd backend
uv sync --extra observability   # langfuse 不在主依赖里
# .env: LANGFUSE_PUBLIC_KEY / LANGFUSE_SECRET_KEY / LANGFUSE_HOST
```

配齐后启动日志会打 `langfuse 追踪已启用：host=...`；没配置或没装包就是空元组，对话照常。

两个已经踩过的坑：

- **装了包但没配齐**：`LANGFUSE_HOST` 少了，客户端就退回默认云端地址，数据发去了别处；
- **版本签名不一样**：2.x 的 `CallbackHandler` 收 `secret_key` / `host` 参数，3+/5.x 只收
  `public_key`，其余由 client 单例提供。只写一种写法，换个版本就会抛 `TypeError` 被兜住——
  表现是「key 配了、包装了、追踪一直是空的」，日志里只有一句 warning。

## 一次真实的排障过程

> 「用户说点批准以后没反应。」

1. `GET /api/traces?session_id=X` → 最后一条 `status: "approval"`，说明流停在等审批；
2. 再查会话 → 提问已落库，回答没有；
3. 结论：不是卡在模型，而是审批请求没到后端（前端 `approvalId` 过期，被 409 挡了）。

没有 trace 时只能翻日志猜，有 trace 时这是三步。

## 客户端侧：用户到底等了多久

服务端的 trace 只说明「我们这边发生了什么」。用户体感还取决于首 token 之前的等待与
SSE 的节奏，所以另有一条客户端视角的采集：

```bash
cd backend
uv run python -m evals.observability.drive_cases --rounds 3 --reconcile
uv run python -m evals.observability.collect --url http://127.0.0.1:8000 \
  --out evals/observability/results/latest.json
```

`drive_cases` 跑四条固定用例（寒暄 / 单工具 / 多工具分析 / 写操作触发审批），边收流边记
时间戳：首 token 时延、整轮时延、事件序列，落到 `results/last_cases.json`。
`--rounds` 是因为四条样本的 p95 就是最大值，跑三轮分位数才有意义。

`--reconcile` 会把客户端记录和服务端 trace 按 sessionId 对上，只报对不上的三种情况：
服务端没落 trace、状态不一致、工具数不一致。对不上就说明有一边在骗自己——
`done.toolCalls` 在评审重跑后只报最后一次尝试就是被它对出来的。

`collect` 汇总服务端的 trace：时延与首 token 分位、模型耗时占比、模型调用与 token、
工具失败率与重复调用。完整字段与读数边界见
[`backend/evals/observability/README.md`](../backend/evals/observability/README.md)。

两组数不能逐项比：服务端时延只算 `done`，客户端整轮算了全部（含停在审批的那几条）。
口径混着看会得出「服务端比客户端慢」这种不存在的结论。
