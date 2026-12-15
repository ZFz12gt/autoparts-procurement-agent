# 开发笔记

这里是完整细节、测试清单与运维/踩坑备注；README 只留核心内容。

## 完整能力清单

| 能力 | 说明 |
| --- | --- |
| 23 个 MCP 业务工具 | 零部件 5 / 供应商 5 / 库存 6 / 订单 7；另有 2 个不交给模型：`server_info`（排障）、`order_draft_check`（审批前预检） |
| 工具结果预算 | 超预算先压行数、再截长字符串、最后给预览；每一级都不破坏 JSON，并把**全量结果落盘**、信封里用 `artifacts` 给路径（配 `TOOL_RESULT_DUMP_DIR` 才开） |
| 四阶段 Harness | 规划 → 执行 → 审查 → 完成，阶段是**图状态**，前端进度条读它 |
| 人工审批（HITL） | 8 个写工具执行前 `interrupt`，等人批准；拒绝不抛异常，模型能向用户解释。可写子 Agent 的写操作走同一张审批卡，YAML 的 `interrupt_on.<工具>.allowed_decisions` 可按工具收窄按钮（approve/reject/edit） |
| 缺字段补全 | 必要参数缺失时返回表单规格，前端渲染输入框，用户填完再继续 |
| Rubric 评审 | 评审标准按「不可覆盖的底线 + 任务模板 + 本次勾选项」临时拼；寒暄与单一概念定义不评审；回答不达标打回重做，执行后按工具记录升级（写操作/工具失败/跨数据源/委派）；超时或报错一律放行 |
| 调用上限 | 单轮最多 30 次工具调用，超限给出可读的失败信封而不是无限循环 |
| 上下文压缩 | 超过 `SUMMARY_TRIGGER_TOKENS`（默认 48k）自动摘要旧消息、保留最近 20 条，AI/Tool 成对不拆 |
| 悬空调用补洞 | 每次模型调用前扫历史：AI 声明了 `tool_calls` 但缺工具结果时补一条「未执行」失败信封，避免 OpenAI 兼容协议直接 400（拒绝/超限/异常本来就都会写 ToolMessage，这条是给崩溃与残留兜底） |
| 长期记忆 | 每位用户两份文档：偏好字典（稳定偏好 + 最近提问/供应商 + `remember(content, key, memory_type)` 备注）+ 每会话一条情节摘要。注入走 `wrap_model_call` 改写**系统提示**（不落历史），只放稳定偏好与近 7 天任务（≤4000 字、按 TTL 缓存）；更早的用 `read_memory` 检索。抽取是纯规则、零模型调用；旧版「一条偏好一行」的数据启动时自动并入。**实测**：写侧 precision 100% / 污染 0、读侧 recall@5 92%、新鲜度 100%/0%、3000 条检索 p50 6.0ms、最坏情况注入 1.4k 字（硬顶 4k）（见 [MEMORY.md](MEMORY.md)）。端到端 A/B 需 `--live`（真模型计费、有方差），不计入默认基线 |
| Skills | 10 份操作手册：索引进提示词，正文 `read_skill(skill_id)`、资源 `read_skill_resource(skill_id, path, offset, max_chars)` 按需加载（返回 `content`/`complete`/`sha256`/`execution_path`）；`list_skills` 支持关键词分页；`web-scraper` / `web-content-fetcher` 声明了 `runtime`，可在沙箱内 `run_skill(skill_id, params)` 执行；资源只发明文文本后缀、跳过凭证名文件，索引总量封顶 8000 字（超了提示用 `list_skills` 翻页）（见 [PROGRESSIVE_SKILLS.md](PROGRESSIVE_SKILLS.md)） |
| 子 Agent | 分析类只读（多步统计只回一段结论）；事务类（`procurement-order`）声明 `writable` 后可下单/改单，但写操作同样要审批（见 [ADR/0009-writable-subagents.md](ADR/0009-writable-subagents.md)） |
| 图表 | `render_chart` 返回图表规格，前端纯 SVG 渲染柱状/折线 |
| 代码沙箱 | 默认关闭；开启后在 `--network none --read-only --cap-drop ALL` + 自定义 seccomp 允许表的容器里算数，不降级到宿主执行 |
| 沙箱工作区 | 按用户分目录的跨轮草稿区，挂到容器 `/work`：模型可以「写脚本 → 跑 → 改一行 → 再跑」，容器仍然一次性 |
| 联网工具 | 默认关闭；`web_search` / `web_fetch` 只抓公开网页，内网地址直接拒绝 |
| 回合 trace | 每次对话一条记录：阶段、工具耗时、**模型耗时与 token、首 token、模型耗时占比**、评审结论；`GET /api/traces` 可查，读法见 [OBSERVABILITY.md](OBSERVABILITY.md)。另有结构化埋点 `event()` / `@measured()`（`memory.inject`、`memory.refresh`、`memory.update` 等），配 `LANGFUSE_*` 并 `uv sync --extra observability` 时整轮上报 |
| 评测 | 业务 19 条 + 边界 18 条 + 判断题 3 条（写操作代跑审批闭环，断言看 ERP 流水与订单表）、记忆六张表（写侧精度/召回基线/新鲜度/规模/预算/成本，零模型调用）+ 记忆端到端 A/B（`--live` 可选，按 token 计费）、技能渐进披露、trace 汇总、性能压测；见 [backend/evals/README.md](../backend/evals/README.md) |

## 启动细节

三个进程手动起也行，但**顺序不能反**（`api → mcp → mock-erp` 是依赖方向）：

```bash
uv run python -m autoparts.infrastructure.mock_erp   # 终端 1：假 ERP（8081）
uv run python -m autoparts.mcp                       # 终端 2：MCP Server（9000）
uv run python -m autoparts.api                       # 终端 3：API（8000）
```

换模型：`.env` 里 `LLM_MODEL` 必须是能绑工具的模型，`LLM_THINKING_MODEL` 用于评审或便宜的对话模型；
`DEEPSEEK_API_KEY` 等变量名里的 `deepseek` 是历史遗留命名。

Docker 说明：后端三个服务（api / mcp / mock-erp）共用一个镜像（依赖相同，拆开只会让三个镜像慢慢漂），
前端是独立镜像；`api` 用 `--network` 里的服务名连 `mcp`、`mcp` 连 `mock-erp`。前端在**构建期**注入 API 地址
（`NEXT_PUBLIC_*` 会被内联，运行期再设无效）。不配密钥时 `api` 会启动失败并打印原因，
其余三个照常可跑。

### 本地开发要不要开 Docker（可选）

`tasks.py dev` 起的三个都是本机进程，**默认不需要任何容器**，Docker Desktop 可以关着。
只有下面两件事需要：

| 想得到什么 | 怎么做 |
| --- | --- |
| 会话与待审批记录重启不丢 | `docker compose up -d mongo`，再把 `backend/.env` 里的 `MONGO_URI` 解开 |
| 模型能跑 python / 出图 / 跑技能脚本 | `docker build -f backend/config/sandbox.Dockerfile -t autoparts-sandbox:latest .`，然后在 `.env` 里开 `SANDBOX_ENABLED=true` 并把 `SANDBOX_IMAGE` 指向它；沙箱容器按调用现起现删，**不要手起** |

两个坑：

- `STORAGE_ALLOW_LOCAL_FALLBACK=false`：填了 `MONGO_URI` 但 mongo 没起来，`api` 会启动失败——
  这是有意的，免得重启后才发现数据没了（想降级就改成 `true`）。
- 本地开发别用 `docker compose up` 起整套：会和 `tasks.py dev` 抢 8000 / 9000 / 8081 / 3000。

## 测试文件清单

| 文件 | 代表的做法 |
| --- | --- |
| `backend/tests/contract/test_tool_contract.py` | 契约：23 个业务工具的信封、schema、失败兜底长得一样 |
| `backend/tests/integration/test_chat_stream.py` | 全链路：不 mock 仓储，只换网络（进程内 HTTP）与数据库 |
| `backend/tests/unit/agent/test_review_gate.py` | 断言**调用了几次模型**而不是返回值——成本保证靠它 |
| `backend/tests/unit/agent/test_hybrid_routing.py` | 规则优先、模型兜底的判定边界 |
| `backend/tests/unit/agent/test_limits.py` | 长会话膨胀的两个回归，对应 perf 数据表 |
| `backend/tests/unit/agent/test_approval_precheck.py` | 预检只在「能确定拒绝」时拦人，自己挂了就放行到审批 |
| `backend/tests/unit/agent/test_tracing.py` | 网关不回 usage 时不得静默归零；没吐 token 时首 token 是 `null` 不是 0 |
| `backend/tests/unit/agent/test_memory_layer.py` | 记忆合并/淘汰/降级与排序的回归 |
| `backend/tests/integration/test_business_eval.py` | 评测集自检，防「评测静默失效」 |
| `backend/tests/unit/test_observability_collect.py` | trace 汇总口径：旧记录兼容、审批中断不进时延但计入 token、重复调用计数 |
| `frontend/src/lib/sse.test.ts` | 流式解析的断帧、粘包 |
| `frontend/src/lib/turn.test.ts` | 回合状态机 |

数据不是拍脑袋的，四份都在仓库里（见 README）。工具精确率 37% → 87% 的两个根因层次、
每一处改了什么，见 [`backend/evals/business/README.md`](../backend/evals/business/README.md)
的「精确率」一节。

## 关键设计决策

1. **领域层不认识 HTTP**：`DomainError` 继承 `ValueError`，状态码由调用方决定。领域逻辑放进 HTTP 语境，
   测试就会开始断言 400/409，而它们其实与业务无关。
2. **信封唯一出口**：所有工具的返回值由 `shared/envelope.py` 的装饰器生成——序列化、异常归一、
   输出预算、耗时日志都在一处。业务代码里没有 `json.dumps`，也没有 `try/except`。
3. **失败信封必带 `hint`、不带 `data`**：模型读 `hint` 才知道下一步怎么改；
   带上半截脏数据，它就会拿着错数字继续算。
4. **审批按工具名白名单，不按参数风险打分**：审批的失效方式是「该拦的没拦」。
   风险评分能拦下「金额超 5 万」，改一个数字就放行；白名单挡不住小额垃圾单，但一次都不会漏。
   8 个写工具硬编码在代码里，不做成配置——安全边界不该跟着 yaml 变。
5. **评审失败放行**：评审是附加保障，不是主流程。超时/解析失败都降级放行并记日志，
   宁可漏审一次，也不让评审器把用户卡在一个永远等不到的回答上。
6. **阶段是结构化状态，不是模型自述**：前端进度条和评审触发都读图状态里的 `phase`，
   中间件维护它；模型说什么都不影响进度条。
7. **契约测试只问「所有工具是不是长得一样」**：`tests/contract/test_tool_contract.py` 钉住
   工具清单与数量、每个工具的非空描述、schema 一律 `additionalProperties: false`、
   信封只有八个键、坏参数返回 `ok=false + hint` 而不是抛协议异常。
8. **降级分场景**：提示词缺失/LLM 密钥缺失 → 启动即失败（Agent 根本干不了活）；
   MCP 连不上 → 降级无工具模式继续跑（ERP 挂了不该让整个服务起不来），
   此时不注册委派工具（没有数据源的分析子 Agent 只会编数字）。

## 目录结构

```
backend/
├── src/autoparts/
│   ├── api/              入站适配器：FastAPI 工厂、SSE 编码、会话存储、路由
│   ├── mcp/              入站适配器：FastMCP Server、工具注册、依赖注入
│   ├── agent/            应用编排：装配、Harness、中间件、提示词、记忆、Skills、子 Agent、沙箱
│   ├── infrastructure/   出站适配器：ERP HTTP 客户端、映射器、仓储、假 ERP
│   ├── domain/           纯领域：实体、不变量、端口、视图（零 IO 零框架）
│   └── shared/           横切：异常分层、信封、日志、分页
├── harness.yaml          声明式流程配置（阶段标签、评审策略、任务类型关键词、Rubric）
├── prompts/main.md       系统提示词
├── skills/*.md           操作手册（SOP）
├── tests/                contract / integration / unit
└── tasks.py              唯一任务入口（lint / type / test / check）
frontend/
└── src/
    ├── app/              Next App Router 页面与样式
    ├── components/       对话面板、阶段条、审批卡与表单、图表、历史侧边栏
    └── lib/              SSE 解析器、状态归约、表单/图表解析（全部纯函数 + 单测）
```

## 已知边界

- **会话、checkpointer、长期记忆、产物都能落 MongoDB**（`MONGO_URI`）。不配也能跑，
  代价是重启即忘：产物库退化成进程内 FIFO，重启后旧下载链接 404。
- **沙箱工作区仍是进程本地的**：`/work` 里的草稿建在进程临时目录，重启即丢、多副本之间
  不共享。因为容器是以 `-v` 挂载宿主目录跑起来的，要共享得先有共享文件系统（NFS/EFS）。
- **评审用规则 + 可选模型**：没有 `DEEPSEEK_API_KEY` 时只跑本地规则（空答案、无数字），
  不是完整的语义评审。
- **子 Agent 只有一层**：不支持子 Agent 再委派——递归的深度限制、超时、成本上限都是新坑。
- **沙箱默认关闭**：默认开启的能力早晚会咬人；开启后需要本机 Docker，缺失时会明确报错而不是降级执行。
- **前端单页**：没有鉴权、没有多用户，会话靠 ID 区分。
- **数据是自造的**：假 ERP 默认 2000 个零部件 / 800 张订单（`MOCK_ERP_PARTS`），
  没有对接过真 ERP。字段对照表、换真 ERP 要改的 4 个文件、以及「下单接口有没有幂等保证」
  这类必须先确认的风险，写在 [ERP-CONTRACT.md](ERP-CONTRACT.md)。
- **checkpoint 没有清理**：25 轮长会话累计落库 12 MB（见 `backend/evals/perf/results/summary.md`），
  现在既没有 TTL 也没有归档，长期跑下去 Mongo 会长大。
- **评测只覆盖单轮**：每条案例都是新会话，跨轮指代与上下文污染没测；
  也不含 HTTP 层的评审打回。打分器只能匹配文本（断言不了「有没有真的读到 status=0」），
  所以偶尔会出现「行为对、措辞不对」而判红的情况——报告里会如实标出来。
