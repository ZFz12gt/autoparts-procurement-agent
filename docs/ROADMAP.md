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

- [ ] **C32** `feat(agent): 审批白名单与中断触发`
- [ ] **C33** `feat(agent): 中断恢复接口`
- [ ] **C34** `feat(agent): 缺字段补全表单工具`
- [ ] **C35** `test(agent): 审批覆盖度审计`

## Phase 6 · 前端

- [ ] **C36** `feat(web): Next 骨架与最小对话页`
- [ ] **C37** `feat(web): SSE 解析器`
- [ ] **C38** `feat(web): 流式消息与工具卡片`
- [ ] **C39** `feat(web): 阶段进度条`
- [ ] **C40** `feat(web): 审批卡与补全表单`
- [ ] **C41** `feat(web): 历史侧边栏与搜索`

## Phase 7 · 高级能力

- [ ] **C42** `feat(agent): 子 Agent 委派`
- [ ] **C43** `feat(agent): 记忆层`
- [ ] **C44** `feat(agent): Skills 渐进披露`
- [ ] **C45** `feat(agent): 图表与文档生成`
- [ ] **C46** `feat(agent): Docker 沙箱`

## Phase 8 · 交付

- [ ] **C47** `test(e2e): 三个端到端场景`
- [ ] **C48** `docs: README 与架构图`
- [ ] **C49** `chore: docker-compose 一键启动`

---

## 关键路径

`C13 信封` → `C22 最小 Agent` → `C28 Harness` → `C32 HITL`

这四处卡住会阻塞后面全部，其余可并行或后置。
