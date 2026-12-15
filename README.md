# 汽车零部件智能采购助手

用自然语言查零部件、看库存、下采购单。**写操作必须先过人**，关键字段缺失时先出表单要数据。

MCP 工具层 + 四阶段 Harness + 人工审批（HITL）+ 前端流式渲染。
四层架构由 `import-linter` 在 CI 里强制，90 个核心用例守关键边界，清单见「测试与数据」。

## 谁在用，不用它会怎样

汽配店采购员一天要回答几十次「这个件还有没有、该不该补、找谁买、上次什么价」，
每次都得在 ERP 的四个页面之间翻。这个 Agent 把那四页压成一次对话，
**写操作仍然停在审批卡上**——采购员点的还是自己认识的那一单。

| 指标 | 现状（人工） | 目标 |
| --- | --- | --- |
| 单个采购决策耗时 | 8～15 分钟（其中 60% 是查数据） | 1～2 分钟 |
| 一天处理量 | 30～50 单 | 不变（人还是那个人，只是不用翻页了） |
| 漏看安全库存 | 每周 1～2 次 | 0（`inventory_warning` 每次全量扫，不靠人记） |
| 已停用供应商仍下单 | 偶发 | 0（`supplier_query` 返回 `status`，提示词强制核对） |
| 金额算错 | 偶发 | 0（金额由工具返回，模型不许自己加） |

**这五行是访谈估计，不是计时实测**——本项目没有在真实门店跑两周打点。
怎么把它变成实测数据、以及目前哪些结论还只是假设，写在「已知边界（说实话的部分）」里。

## 为什么不是普通表单 CRUD

| 需求 | 表单做不到的地方 |
| --- | --- |
| 「哪些件低于安全库存，且供应商信用 B 以上，按缺口排」 | 条件组合是无穷的，做不成页面；模型翻页调工具够用 |
| 「这个月刹车片进多了，先别补」 | 要同时读历史订单、当前库存、用户的稳定偏好 |
| 拿不准的时候要会问 | 固定表单只能把所有选填项都列出来 |
| 出错要能解释 | 审批卡 + trace 能回答「为什么建议这家供应商」 |

## 它能做什么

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
| 长期记忆 | 每位用户两份文档：偏好字典（稳定偏好 + 最近提问/供应商 + `remember(content, key, memory_type)` 备注）+ 每会话一条情节摘要。注入走 `wrap_model_call` 改写**系统提示**（不落历史），只放稳定偏好与近 7 天任务（≤4000 字、按 TTL 缓存）；更早的用 `read_memory` 检索。抽取是纯规则、零模型调用；旧版「一条偏好一行」的数据启动时自动并入。**实测**：写侧 precision 100% / 污染 0、读侧 recall@5 92%、新鲜度 100%/0%、3000 条检索 p50 5.6ms、最坏情况注入 1.4k 字（硬顶 4k）、端到端 A/B 生效率 83% vs 无记忆 0%（见 [docs/MEMORY.md](docs/MEMORY.md)） |
| Skills | 8 份操作手册：索引进提示词，正文 `read_skill(skill_id)`、资源 `read_skill_resource(skill_id, path, offset, max_chars)` 按需加载（返回 `content`/`complete`/`sha256`/`execution_path`）；`list_skills` 支持关键词分页；`web-scraper` / `web-content-fetcher` 声明了 `runtime`，可在沙箱内 `run_skill(skill_id, params)` 执行；资源只发明文文本后缀、跳过凭证名文件，索引总量封顶 8000 字（超了提示用 `list_skills` 翻页）（见 [docs/PROGRESSIVE_SKILLS.md](docs/PROGRESSIVE_SKILLS.md)） |
| 子 Agent | 分析类只读（多步统计只回一段结论）；事务类（`procurement-order`）声明 `writable` 后可下单/改单，但写操作同样要审批（见 [docs/ADR/0009-writable-subagents.md](docs/ADR/0009-writable-subagents.md)） |
| 图表 | `render_chart` 返回图表规格，前端纯 SVG 渲染柱状/折线 |
| 代码沙箱 | 默认关闭；开启后在 `--network none --read-only --cap-drop ALL` + 自定义 seccomp 允许表的容器里算数，不降级到宿主执行 |
| 沙箱工作区 | 按用户分目录的跨轮草稿区，挂到容器 `/work`：模型可以「写脚本 → 跑 → 改一行 → 再跑」，容器仍然一次性 |
| 联网工具 | 默认关闭；`web_search` / `web_fetch` 只抓公开网页，内网地址直接拒绝 |
| 回合 trace | 每次对话一条记录：阶段、工具耗时、**模型耗时与 token、首 token、模型耗时占比**、评审结论；`GET /api/traces` 可查，读法见 [docs/OBSERVABILITY.md](docs/OBSERVABILITY.md)。另有结构化埋点 `event()` / `@measured()`（`memory.inject`、`memory.refresh`、`memory.update` 等），配 `LANGFUSE_*` 并 `uv sync --extra observability` 时整轮上报 |
| 评测 | 业务 19 条 + 边界 18 条 + 判断题 3 条（写操作代跑审批闭环，断言看 ERP 流水与订单表）、记忆六张表（写侧精度/召回基线/新鲜度/规模/预算/成本，零模型调用）+ 记忆端到端 A/B（`--live` 可选，按 token 计费）、技能渐进披露、trace 汇总、性能压测；见 [backend/evals/README.md](backend/evals/README.md) |

## 架构

```mermaid
flowchart TB
    Web["前端 Next.js<br/>SSE 解析 / 阶段条 / 工具卡片 / 审批卡 / 表单 / 图表"]
    API["api · 入站适配器<br/>FastAPI + SSE + 会话存储"]
    MCP["mcp · 入站适配器<br/>FastMCP Server（23 个业务工具）"]
    Agent["agent · 应用编排<br/>create_agent + 中间件 + 提示词 + 子 Agent"]
    Infra["infrastructure · 出站适配器<br/>ERP HTTP 客户端 / 假 ERP"]
    Domain["domain · 纯领域<br/>实体 / 不变量 / 端口 / 视图"]
    Shared["shared · 横切<br/>异常分层 / 信封 / 日志 / 分页"]

    Web -->|"POST /api/chat（SSE）"| API
    API --> Agent
    Agent -->|"MCP over SSE"| MCP
    MCP --> Infra
    Infra -->|"HTTP"| ERP[("ERP 系统")]
    Domain -.->|"被依赖"| MCP
    Domain -.-> Infra
    Shared -.->|"无业务依赖"| Agent
```

依赖方向由上至下，`domain` 不 import 任何框架；`shared` 不 import 任何业务层。
这四条契约写在 `.importlinter` 里，`lint-imports` 在 CI 中强制。

一次对话的流程：

```mermaid
sequenceDiagram
    participant U as 用户
    participant A as API
    participant G as Agent 图
    participant T as MCP 工具
    participant R as 评审器

    U->>A: POST /api/chat
    A-->>U: start / phase(planning)
    A->>G: 历史 + 本轮提问
    G-->>U: phase(executing) + tool_start / tool_end
    G->>T: 只读工具（直接执行）
    G->>T: 写工具 → interrupt，流停在 approval 帧
    U->>A: POST /api/chat/approval（approve）
    A->>G: Command(resume=approve)
    G->>T: 执行写操作
    G-->>U: token… → phase(reviewing) → review → done
    R-->>G: 不达标则打回重做（最多 3 次）
```

## 快速开始

前置：Python 3.11+、[uv](https://docs.astral.sh/uv/)、Node.js 20+；跑沙箱另需 Docker。

```bash
cd backend
uv sync --group dev
cp .env.example .env          # 填入 DEEPSEEK_API_KEY
uv run python tasks.py dev    # 假 ERP(8081) + MCP(9000) + API(8000)，Ctrl+C 一起停
```

三个进程手动起也行，但**顺序不能反**（`api → mcp → mock-erp` 是依赖方向）：

```bash
uv run python -m autoparts.infrastructure.mock_erp   # 终端 1：假 ERP（8081）
uv run python -m autoparts.mcp                       # 终端 2：MCP Server（9000）
uv run python -m autoparts.api                       # 终端 3：API（8000）
```

```bash
cd frontend
npm ci
npm run dev                   # http://localhost:3000
```

没有密钥也能跑工具链：MCP Server 与假 ERP 不调模型，只有 API/Agent 进程需要 `DEEPSEEK_API_KEY`。

换模型不用改代码：只要宿主支持 OpenAI 兼容协议，`LLM_BASE_URL` 指过去、`LLM_MODEL`
写上模型名即可（变量名里的 `deepseek` 是历史遗留命名；`LLM_MODEL` 必须是能绑工具的模型，
`LLM_THINKING_MODEL` 用于评审、随便便宜的对话模型）。完整清单见 `backend/.env.example`。

### 一条命令起整套（Docker）

```bash
DEEPSEEK_API_KEY=sk-... docker compose up --build
# 前端 http://localhost:3000 · API :8000 · MCP :9000 · 假 ERP :8081
```

四个服务共用一个后端镜像（依赖完全相同，拆开只会让三个镜像慢慢漂），
`api` 用 `--network` 里的服务名连 `mcp`、`mcp` 连 `mock-erp`；前端在**构建期**注入 API 地址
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

## 质量门禁

```bash
cd backend && uv run python tasks.py check   # ruff + mypy + import-linter + pytest
cd frontend && npm run check                 # tsc --noEmit + vitest
```

| 门禁 | 现状 |
| --- | --- |
| 后端测试 | 10 个测试文件 / 61 条：工具契约、SSE 全链路、评审门、混合路由、调用上限回归、审批预检、模型侧埋点、trace 汇总、记忆层、业务评测 |
| 前端测试 | 2 个文件 / 29 条：SSE 解析、回合归约 |
| 分层契约 | 4 条 import-linter 契约，0 破坏 |

## 测试与数据

| 文件 | 代表的做法 |
| --- | --- |
| `backend/tests/contract/test_tool_contract.py` | 契约：23 个业务工具的信封、schema、失败兜底长得一样 |
| `tests/integration/test_chat_stream.py` | 全链路：不 mock 仓储，只换网络（进程内 HTTP）与数据库 |
| `tests/unit/agent/test_review_gate.py` | 断言**调用了几次模型**而不是返回值——成本保证靠它 |
| `tests/unit/agent/test_hybrid_routing.py` | 规则优先、模型兜底的判定边界 |
| `tests/unit/agent/test_limits.py` | 长会话膨胀的两个回归，对应下面第一张数据表 |
| `tests/unit/agent/test_approval_precheck.py` | 预检只在「能确定拒绝」时拦人，自己挂了就放行到审批 |
| `tests/unit/agent/test_tracing.py` | 网关不回 usage 时不得静默归零；没吐 token 时首 token 是 `null` 不是 0 |
| `tests/unit/agent/test_memory_layer.py` | 记忆合并/淘汰/降级与排序的回归 |
| `tests/integration/test_business_eval.py` | 评测集自检，防「评测静默失效」 |
| `frontend/src/lib/sse.test.ts` | 流式解析的断帧、粘包 |
| `frontend/src/lib/turn.test.ts` | 回合状态机 |

数据不是拍脑袋的，四份都在仓库里：

| 文件 | 回答什么问题 |
| --- | --- |
| `backend/evals/perf/results/summary.md` | 长会话为什么在第 9 轮报废，修完省了多少（N² → 线性） |
| `backend/evals/perf/results/scale.md` | 20 / 2000 / 5000 / 20000 条数据时每个工具要多久 |
| `backend/evals/business/results/live-20261213-201904/` | 真模型 40 条全量（含审批闭环、结构化断言、乱调占比）：通过率、耗时、token、每条成本 |
| `backend/evals/observability/results/latest.json` | 真模型 12 轮的时延与首 token 分位、模型耗时占比（91%）、模型调用与 token；`collect --file` 可复算 |

第三条只是结果。工具精确率 37% → 87% 的两个根因层次、每一处改了什么，见
[`backend/evals/business/README.md`](backend/evals/business/README.md) 的「精确率」一节；
可观测性那几个数怎么读（为什么先看 `modelTimeRatio`），见
[docs/OBSERVABILITY.md](docs/OBSERVABILITY.md)。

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

## 已知边界（说实话的部分）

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
  这类必须先确认的风险，写在 [docs/ERP-CONTRACT.md](docs/ERP-CONTRACT.md)。
- **checkpoint 没有清理**：25 轮长会话累计落库 12 MB（见 `evals/perf/results/summary.md`），
  现在既没有 TTL 也没有归档，长期跑下去 Mongo 会长大。
- **评测只覆盖单轮**：每条案例都是新会话，跨轮指代与上下文污染没测；
  也不含 HTTP 层的评审打回。打分器只能匹配文本（断言不了「有没有真的读到 status=0」），
  所以偶尔会出现「行为对、措辞不对」而判红的情况——报告里会如实标出来。

## 路线图

见 [docs/ROADMAP.md](docs/ROADMAP.md)：49 个规划提交，一个功能一个提交，每个提交都能跑、有测试、有文档同步。
