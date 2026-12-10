# 汽车零部件智能采购助手

基于 **DeepAgent + LangGraph + MCP** 的汽车零部件采购 Agent。
按 Harness Engineering 的 **Planning → Executing → Review → Result** 组织执行，
前端实时展示阶段、待办、工具调用与人工审批中断。

> 当前进度：`C01 工程骨架`（见 [docs/ROADMAP.md](docs/ROADMAP.md)）

## 技术栈

| 层 | 技术 |
| --- | --- |
| LLM | OpenAI 兼容端点，默认 DeepSeek |
| Agent | DeepAgent + LangGraph（中断/恢复、子 Agent、checkpoint） |
| 工具协议 | FastMCP + SSE |
| Web | FastAPI + Uvicorn（SSE 流式） |
| 前端 | Next.js + React + TailwindCSS |
| 存储 | MongoDB |

## 快速开始

```bash
make install        # 安装开发依赖（uv）
cp backend/.env.example backend/.env   # 填入 DEEPSEEK_API_KEY
make check          # lint + type + 分层契约 + 测试
```

Windows 上没有 `make` 时，等价命令：

```bash
cd backend && uv sync --group dev
cd backend && uv run python tasks.py check
```

## 工程规范

| 命令 | 作用 |
| --- | --- |
| `tasks.py lint` | ruff 静态检查 |
| `tasks.py format` | ruff 格式化 |
| `tasks.py type` | mypy 类型检查 |
| `tasks.py import-lint` | 分层依赖契约校验（domain 不许碰框架） |
| `tasks.py test` | pytest + 覆盖率门槛 80% |
| `tasks.py check` | 提交前必跑 |

`Makefile` 只是 `backend/tasks.py` 的薄封装，唯一事实来源是脚本本身。

## 项目结构

```
backend/src/autoparts/
├── api/              入站适配器：HTTP + SSE
├── mcp/              入站适配器：MCP Server（工具）
├── agent/            应用编排：装配、Harness、中间件、工具、子 Agent
├── infrastructure/   出站适配器：ERP HTTP、MongoDB、沙箱
├── domain/           纯领域：实体、不变量、端口（零 IO 零框架）
└── shared/           横切：日志、异常、信封、分页
```

依赖只能自上而下，由 `import-linter` 在 CI 中强制。

## 许可

MIT，见 [LICENSE](LICENSE)。
