# 开发路线图

一个提交 = 一个可独立验收的功能单元。每个提交必须满足 DoD：

1. 能跑（`make check` 全绿）
2. 有对应测试
3. 无 `TODO` / 无调试残留
4. 文档段落同步更新

图例：`[x]` 已完成 · `[ ]` 待做

---

## Phase 0 · 工程地基（已完成）

- [x] **C01** `chore: 初始化仓库与工程骨架` — 分层目录、ruff/mypy/pytest、分层契约、pre-commit、Makefile
- [x] **C02** `chore(ci): 加入 GitHub Actions 流水线` — 5 job：lint / type / import-lint / test / build
- [x] **C03** `feat(shared): 异常分层与错误码`
- [x] **C04** `feat(settings): 集中式配置与启动校验`
- [x] **C05** `feat(shared): 结构化日志与请求上下文`

> 与原设计文档相比，C03 与 C04 顺序互换：配置校验需要抛出 `ConfigError`，
> 先建立异常体系再写配置，避免先造一个临时异常类再改一遍。

## Phase 1 · 领域与基础设施

- [x] **C06** `feat(domain): 零部件与供应商实体`
- [x] **C07** `feat(domain): 库存与采购订单及状态机`
- [x] **C08** `feat(domain): 定义仓储端口的 Protocol`
- [x] **C09** `feat(infra): ERP HTTP 客户端`
- [x] **C10** `feat(infra): 领域映射器`
- [x] **C11** `feat(infra): 仓储实现替换假数据`
- [x] **C12** `feat(infra): 演示用假 ERP 服务`

## Phase 2 · MCP 层

- [x] **C13** `feat(shared): 工具返回信封与输出预算`
- [x] **C14** `feat(mcp): Server 骨架与依赖注入`
- [x] **C15** `feat(mcp): 零部件查询工具(5)`
- [x] **C16** `feat(mcp): 供应商工具(5)`
- [x] **C17** `feat(mcp): 库存工具(6)`
- [x] **C18** `feat(mcp): 订单工具(7)`
- [x] **C19** `test(mcp): 23 个工具的契约测试`

## Phase 3 · Agent 最小闭环

- [x] **C20** `feat(agent): LLM 工厂与参数策略`
- [x] **C21** `feat(agent): MCP 客户端接入`
- [x] **C22** `feat(agent): 最小 Agent 装配`
- [x] **C23** `feat(agent): 提示词外置为模板文件`
- [x] **C24** `feat(api): FastAPI 应用工厂与会话管理`
- [x] **C25** `feat(api): SSE 事件编码与流式对话`
- [x] **C26** `feat(api): 会话历史 CRUD`

## Phase 4 · Harness 四阶段与评审

- [x] **C27** `feat(agent): 四阶段状态机`
- [x] **C28** `feat(agent): 声明式 Harness 配置加载`
- [x] **C29** `feat(agent): 任务类型路由`
- [x] **C30** `feat(agent): Rubric 评审中间件`
- [x] **C31** `feat(agent): 上下文注入与记忆预热中间件`

## Phase 5 · HITL 人工审批

- [x] **C32** `feat(agent): 审批白名单与中断触发`
- [x] **C33** `feat(agent): 中断恢复接口`
- [x] **C34** `feat(agent): 缺字段补全表单工具`
- [x] **C35** `test(agent): 审批覆盖度审计`

## Phase 6 · 前端

- [x] **C36** `feat(web): Next 骨架与最小对话页`
- [x] **C37** `feat(web): SSE 解析器`
- [x] **C38** `feat(web): 流式消息与工具卡片`
- [x] **C39** `feat(web): 阶段进度条`
- [x] **C40** `feat(web): 审批卡与补全表单`
- [x] **C41** `feat(web): 历史侧边栏与搜索`

## Phase 7 · 高级能力

- [x] **C42** `feat(agent): 子 Agent 委派`
- [x] **C43** `feat(agent): 记忆层`
- [x] **C44** `feat(agent): Skills 渐进披露`
- [x] **C45** `feat(agent): 图表与文档生成`
- [x] **C46** `feat(agent): Docker 沙箱`

## Phase 8 · 交付

- [x] **C47** `test(e2e): 三个端到端场景`
- [x] **C48** `docs: README 与架构图`
- [x] **C49** `chore: docker-compose 一键启动`

## Phase 9 · 打磨（计划外追加）

- [x] **C50** `feat(agent): 文档生成与产物下载`
- [x] **C51** `fix(agent): 工具异常不再打断整个回合`
- [x] **C52** `feat(agent): 计划与待办`
- [x] **C53** `feat(infra): MongoDB 持久化与会话归属`
- [x] **C54** `feat(agent): 联网工具（默认关闭）`
- [x] **C55** `feat(agent): 回合 trace 与可观测性`
- [x] **C56** `feat(evals): 业务评测集与报告`
- [x] **C57** `feat(agent): Skills 四个工具（目录/正文/资源/运行）`
- [x] **C58** `feat(agent): 评审升级与调用上限`
- [x] **C59** `feat(agent): 混合路由（规则 + 模型判定）`
- [x] **C60** `feat(agent): 子 Agent 改为 YAML 声明，拆成两个`
- [x] **C61** `feat(agent): 图表扩到六种`
- [x] **C62** `feat(agent): 沙箱补 cap-drop 与并发上限`
- [x] **C63** `feat(agent): 沙箱预热池与容器生命周期`
- [x] **C64** `feat(evals): 组件指标（工具精确率/召回率）`
- [x] **C65** `fix(compose): api 等 mcp 端口可连`

## Phase 10 · 与原项目功能面对齐

- [x] **C66** `refactor(mcp): 工具名对齐原项目，并补 read_memory`
- [x] **C67** `feat(skills): 技能补到 8 份，两个可执行技能真能跑`
- [x] **C68** `feat(agent): 补三个中间件（记忆自动更新、沙箱熔断、模型调用上限）`
- [x] **C69** `feat(evals): 业务案例补到 18 条，另加记忆召回与技能体检`
- [x] **C70** `feat(harness): 评审标准三层拼装、寒暄放行、路由来源统计`
- [x] **C71** `feat(agent): 沙箱产物取回与两个产物浏览工具`
- [x] **C72** `feat(agent): 沙箱探活中间件与中断状态查询`
- [x] **C73** `feat(agent): 沙箱按用户隔离容器`

## Phase 11 · 真机验收与评测补齐

- [x] **C74** `fix(agent): 产物通道改成挂载 /output（容器 /tmp 退出即清空）`
- [x] **C75** `feat(evals): 业务评测补扩展集 18 条（六个边界分支）`
- [x] **C76** `feat(evals): 补 trace 汇总与技能渐进披露评测`
- [x] **C77** `fix(agent): 模型工厂漏传 base_url；补替身模型做全链路验收`
- [x] **C78** `feat(agent): 沙箱绑自定义 seccomp 允许表`
- [x] **C79** `feat(evals): 客户端侧驱动采集与 trace 对账`
- [x] **C80** `feat(agent): 技能目录只读挂载，脚本能读自己的数据文件`
- [x] **C81** `feat(agent): 沙箱工作区（跨轮可写 /work）`
- [x] **C82** `feat(observability): trace 记模型侧，采集能回答「慢在哪」`

---

## 关键路径

`C13 信封` → `C22 最小 Agent` → `C28 Harness` → `C32 HITL`

这四处卡住会阻塞后面全部，其余可并行或后置。
