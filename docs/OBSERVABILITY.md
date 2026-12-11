# 可观测性

## 一条 trace 里有什么

每个回合（一次 `POST /api/chat`，或一次审批恢复）结束时会写一条记录：

```json
{
  "traceId": "8f3a1c2d9e0b",
  "sessionId": "77c0d9d5...",
  "question": "哪些件缺货了",
  "status": "done",
  "phases": ["planning", "executing", "result"],
  "tools": [{"name": "inventory_warning", "durationMs": 12, "ok": true, "errorType": null}],
  "toolCount": 1,
  "attempts": 0,
  "durationMs": 1830
}
```

- `status`：`done` / `approval`（停在审批）/ `error` / `no_answer`
- `attempts`：评审打回重跑了几次；`review` 字段在评审发生时才有
- `tools[].durationMs`：按 `run_id` 配对 start/end，同名工具在一轮里被调多次也不会错位
- 被中间件兜底拦下的工具没有 end 事件，但同样会记一条 `ok: false` 的 span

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

## 为什么不接 Langfuse

接它需要三个外部条件（公网、密钥、SDK 版本对齐），而面试演示里 90% 的问题用上面这条
JSON 就能定位。真要接，接在 `TraceStore` 这一层：`asave()` 同时上报即可，其余代码不动。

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
uv run python -m evals.observability.drive_cases --reconcile
```

它跑四条固定用例（寒暄 / 单工具 / 多工具分析 / 写操作触发审批），边收流边记时间戳：
首 token 时延、整轮时延、事件序列，落到 `evals/observability/results/last_cases.json`。

`--reconcile` 会把客户端记录和服务端 trace 按 sessionId 对上，只报对不上的三种情况：
服务端没落 trace、状态不一致、工具数不一致。对不上就说明有一边在骗自己。
