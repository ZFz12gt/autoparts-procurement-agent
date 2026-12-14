# 评测

六套，各回答一个问题。全部在 `backend/` 下跑。

| 套件 | 命令 | 回答什么 | 要真模型吗 |
|---|---|---|---|
| 业务 | `uv run python -m evals.business.run [--extended]` | 每条采购链路调的工具对不对、有没有乱调、答案有没有胡编、该写不该写（看 ERP 的流水与订单表） | 跑 dry-run 不用，跑 live 用 |
| 记忆（组件） | `uv run python -m evals.memory.bench` | 六张表：写侧精度与污染、召回与 BM25 基线、新鲜度、规模延迟、注入预算、写侧成本 | 不用 |
| 记忆（端到端） | `uv run python -m evals.memory.dialogue --live [--repeats 2]` | **有记忆 vs 没记忆**：同一个问题问两遍，算「记忆带来的增量」而不是「模型本来就会」。**默认不跑**，不加 `--live` 只打印说明 | 要（真模型，按 token 计费） |
| 技能 | `uv run python -m evals.skills.run` / `python -m evals.skills.lint` | 渐进披露省了多少、能不能挑中该读的技能、技能本身合不合规 | 预算不用，两臂对照用 |
| trace 汇总 | `uv run python -m evals.observability.collect --url http://127.0.0.1:8000` | 一段时间里失败了什么、慢在哪（模型还是工具）、路由与评审比例 | 不用 |
| 客户端驱动 | `uv run python -m evals.observability.drive_cases --reconcile` | 用户实际等了多久（首 token / 整轮）、收到哪些事件、与服务端 trace 对不对得上 | 不用 |

## 为什么要分成六套

一锅端成一个数字的话，出问题时分不清是「模型不行」还是「取数不行」还是「提示词没给到」。
拆开之后，每套的输出都能直接指向一个要改的地方：

- 业务集挂了 → 工具、提示词、路由；
- 记忆挂了 → 先看是写侧（词表/否定判断）、读侧（召回口径）、还是新鲜度（时间戳口径）：
  `evals/memory/bench.py` 六张表一一对应，读数结论见 [../../docs/MEMORY.md](../../docs/MEMORY.md)；
- 技能挑不中 → **技能描述写得不够区分**（这一套最常给出的结论就是这个）；
- 技能体检挂了 → front-matter / 入口脚本 / 参数 / 正文引用对不上（不花钱，适合进 CI）；
- trace 里某工具失败率高 → 那个工具或它背后的 ERP 接口。

trace 一栏看两个数就够：`modelTimeRatio`（高就先别改工具）与 `firstTokenMs`
（用户第一次看到字的时刻）。字段与读数边界见 [observability/README.md](observability/README.md)。

## 业务集的两档

正式集 19 条覆盖正常链路（含审批通过 2 条、审批拒绝 1 条），扩展集 18 条覆盖边界（库存
充足 / 接近预警 / 零件不存在 / 供应商已停用 / 多件汇总 / 写操作），判断题 3 条覆盖「该不该
做」。日常跑正式集，改了工具或提示词之后再跑 `--extended`——全量慢一倍，但边界与判断
才是线上翻车的地方。

写操作不再是「停在中途就算过」：评测替人点一次 approve / reject 把回合跑完，然后拿
ERP 的订单表判「恰好一张、件号数量对、拒了真没建」。判据是账，不是回答里的词。

## 没有密钥怎么跑通全链路

`evals/stub_llm.py` 是一个 OpenAI 兼容的替身模型，行为按问题关键词决定（问库存就调
`inventory_warning`，问下单就调 `order_create`）。它只用来验证「提示词 → 模型 → 工具 →
信封 → SSE → trace」这条链路是通的，**不参与任何打分**。

```bash
# 终端 1：容器里的 MCP 与假 ERP
docker compose up -d mock-erp mcp

# 终端 2：替身模型
cd backend && uv run python -m evals.stub_llm --port 8899

# 终端 3：把 API 指过去（容器里的服务名换成 127.0.0.1）
cd backend && LLM_BASE_URL=http://127.0.0.1:8899 DEEPSEEK_API_KEY=sk-stub-1234567890 \
  ERP_BASE_URL=http://127.0.0.1:8081 MCP_HOST=127.0.0.1 MCP_PORT=9000 \
  uv run python -m autoparts.api
```

它替我把三件事验过一遍，其中两件当场抓到了 bug：`llm_base_url` 没传给模型工厂
（配了网关还在打官方站点）、替身模型跨轮误判（上一轮调过工具，这一轮就再也不调）。

## 不在 CI 里跑

模型输出有噪声，一条案例偶尔翻车不该阻断合并。评测看趋势，测试看对错。
