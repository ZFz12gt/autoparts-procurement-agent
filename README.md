# 汽车零部件智能采购助手

用自然语言查零部件、看库存、下采购单。**写操作必须先过人**，关键字段缺失时先出表单要数据。

`Agent Harness（四阶段图）` · `23 个 MCP 业务工具` · `人工审批（HITL）` · `长期记忆` · `Skills 渐进披露` · `子 Agent` · `Next.js SSE 流式渲染`

> 三个核心特点：**分层架构由 CI 强制**、**写操作零绕过**、**每项能力都有数据/评测兜底**。

---

## 解决了什么问题

汽配店采购员一天要回答几十次「这个件还有没有、该不该补、找谁买、上次什么价」，每次得在 ERP 四个页面之间翻。
这个 Agent 把那四页压成一次对话，**写操作仍然停在审批卡上**——采购员点的还是自己认识的那一单。

| 指标 | 现状（人工） | 目标 |
| --- | --- | --- |
| 单个采购决策耗时 | 8～15 分钟（60% 是查数据） | 1～2 分钟 |
| 漏看安全库存 | 每周 1～2 次 | 0（`inventory_warning` 每次全量扫） |
| 已停用供应商仍下单 | 偶发 | 0（工具返回 `status`，提示词强制核对） |
| 金额算错 | 偶发 | 0（金额由工具返回，模型不许自己加） |

以上为访谈估计，非计时实测；真实评测数据见「质量与数据」，未验证的假设见「已知边界」。

### 为什么不是普通表单 CRUD

- **条件组合是无穷的**：「低于安全库存且供应商信用 B 以上，按缺口排」——表单做不成页面，模型翻页调工具够用。
- **跨源判断**：「这个月刹车片进多了，先别补」要同时读历史订单、当前库存、用户稳定偏好。
- **拿不准要会问**：固定表单只能把所有选填项都列出来。
- **出错要能解释**：审批卡 + trace 回答「为什么建议这家供应商」。

---

## 核心能力

| 能力 | 要点 |
| --- | --- |
| MCP 工具层 | 23 个业务工具（零部件 5 / 供应商 5 / 库存 6 / 订单 7），统一信封、失败必带 `hint`、结果超预算自动压缩（全量结果可选落盘） |
| 四阶段 Harness | 规划 → 执行 → 审查 → 完成；阶段是**图状态**，前端进度条读它，不靠模型自述 |
| 人工审批（HITL） | 8 个写工具执行前 `interrupt`，按工具名白名单硬编码；拒绝不抛异常，模型可继续解释 |
| 缺字段补全 | 必要参数缺失返回表单规格，前端渲染输入框，填完继续 |
| Rubric 评审 | 评审标准动态拼装；不达标打回重做（最多 3 次）；超时/报错一律放行，不卡用户 |
| 长期记忆 | 偏好字典 + 会话情节摘要；纯规则抽取零模型调用；注入走系统提示不污染历史 —— recall@5 92%、precision 100% |
| Skills | 10 份操作手册渐进披露，按需加载正文与资源；支持声明 `runtime` 在沙箱内执行 |
| 子 Agent | 分析类只读；事务类可写但写操作走同一张审批卡 |
| 代码沙箱 | 默认关闭；开启后容器 `--network none --read-only --cap-drop ALL` + 自定义 seccomp，不降级宿主执行 |
| 可观测 | 每轮 trace：阶段、工具耗时、模型耗时/token、首 token、模型耗时占比；支持 Langfuse 上报 |

> 完整能力细节（调用上限、悬空调用补洞、联网工具、上下文压缩、图表等）见 [docs/DEV-NOTES.md](docs/DEV-NOTES.md)。
> 测试文件清单、环境细节与踩坑备注也在该文档。

---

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

依赖方向自上而下，`domain` 不 import 任何框架，`shared` 不 import 任何业务层。
四条契约写在 `.importlinter`，`lint-imports` 在 CI 中强制。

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

---

## 快速开始

前置：Python 3.11+、[uv](https://docs.astral.sh/uv/)、Node.js 20+。

```bash
# 终端 1
cd backend
uv sync --group dev
cp .env.example .env          # 填入 DEEPSEEK_API_KEY
uv run python tasks.py dev    # 假 ERP(8081) + MCP(9000) + API(8000)

# 终端 2
cd frontend && npm ci && npm run dev   # http://localhost:3000
```

一条命令起整套（Docker）：

```bash
DEEPSEEK_API_KEY=sk-... docker compose up --build
# 前端 :3000 · API :8000 · MCP :9000 · 假 ERP :8081
```

没有密钥也能跑工具链：MCP Server 与假 ERP 不调模型，只有 API/Agent 需要 `DEEPSEEK_API_KEY`。
换模型不用改代码：任何 OpenAI 兼容端点均可（`LLM_BASE_URL` / `LLM_MODEL`），完整变量见 `backend/.env.example`。
本地开发**不需要 Docker**；只有用 Mongo 持久化或开沙箱才需要，详见 [docs/DEV-NOTES.md](docs/DEV-NOTES.md)。

---

## 质量与数据

```bash
cd backend && uv run python tasks.py check   # ruff + mypy + import-linter + pytest
cd frontend && npm run check                 # tsc --noEmit + vitest
```

| 项 | 现状 |
| --- | --- |
| 后端测试 | 61 条：工具契约、SSE 全链路、评审门、混合路由、调用上限回归、记忆层、业务评测自检 |
| 前端测试 | 29 条：SSE 断帧/粘包解析、回合状态机 |
| 分层契约 | 4 条 import-linter 契约，0 破坏 |

仓库内可复算的数据：

| 文件 | 回答什么问题 |
| --- | --- |
| `backend/evals/perf/results/summary.md` | 长会话为什么第 9 轮报废，修完省了多少（N² → 线性） |
| `backend/evals/perf/results/scale.md` | 20 / 2000 / 5000 / 20000 条数据时每个工具耗时 |
| `backend/evals/business/results/live-.../` | 真模型 40 条全量：通过率、耗时、token、每条成本（工具精确率 37% → 87%） |
| `backend/evals/observability/results/latest.json` | 真模型 12 轮时延/首 token 分位、模型耗时占比 91% |

---

## 关键设计决策

1. **领域层不认识 HTTP**：`DomainError` 继承 `ValueError`，状态码由调用方决定。
2. **信封唯一出口**：所有工具返回值由 `shared/envelope.py` 装饰器生成——序列化、异常归一、输出预算、耗时日志都在一处。
3. **失败信封必带 `hint`、不带 `data`**：不给半截脏数据，避免模型拿错数字继续算。
4. **审批按工具名白名单，不按风险打分**：8 个写工具硬编码，安全边界不跟着 yaml 变。
5. **评审失败放行**：评审是附加保障，宁可漏审一次也不卡住用户。
6. **阶段是结构化状态**：进度条和评审触发都读图状态里的 `phase`。
7. **降级分场景**：缺提示词/LLM 密钥启动即失败；MCP 连不上降级无工具模式继续跑。

---

## 已知边界

- 会话/记忆/产物可落 MongoDB，不配则重启即忘。
- 沙箱默认关闭，开启依赖本机 Docker；草稿工作区仍是进程本地，重启即丢、多副本不共享。
- 前端单页，无鉴权、无多用户。
- 数据是自造的：默认 2000 零件 / 800 订单，未对接真 ERP（换真 ERP 的 4 个文件与风险见 [docs/ERP-CONTRACT.md](docs/ERP-CONTRACT.md)）。
- checkpoint 无 TTL，25 轮长会话累计落库 12 MB。
- 评测只覆盖单轮，不含跨轮指代与 HTTP 层评审打回；打分器只能匹配文本。

---

## 深入阅读

| 文档 | 内容 |
| --- | --- |
| [docs/DEV-NOTES.md](docs/DEV-NOTES.md) | 详细能力、测试文件清单、环境细节、目录结构 |
| [backend/evals/README.md](backend/evals/README.md) | 评测体系（业务/边界/记忆/技能/性能） |
| [docs/OBSERVABILITY.md](docs/OBSERVABILITY.md) | trace 怎么读、为什么先看 `modelTimeRatio` |
| [docs/MEMORY.md](docs/MEMORY.md) | 长期记忆设计与六张数据表 |
| [docs/PROGRESSIVE_SKILLS.md](docs/PROGRESSIVE_SKILLS.md) | Skills 渐进披露 |
| [docs/ERP-CONTRACT.md](docs/ERP-CONTRACT.md) | ERP 字段对照与接入风险 |
| [docs/ADR/](docs/ADR/) | 架构决策记录（记忆、可写子 Agent、沙箱等） |
| [docs/ROADMAP.md](docs/ROADMAP.md) | 路线图：C01–C82，一个功能一个提交，含关键路径 |

## License

MIT，见 [LICENSE](LICENSE)。
