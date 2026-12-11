# ADR 0009 · 可写子 Agent 与审批边界

- 状态：已采纳
- 背景需求：分析类子 Agent 只读是安全默认，但「把这几件下成一单」这类事务流程
  同样适合委派——主 Agent 的上下文里不该塞满下单中间步骤

## 决定

子 Agent 声明里新增 `writable`（默认 `false`）：为 `true` 且显式写了 `allow` 时，
`subagent_tools` 才把写工具放出来；同时 `build_delegate_tool` 在该子图里装
`ApprovalMiddleware`。写操作照旧 `interrupt()` 到主图的 checkpointer，前端看到的
仍是同一张审批卡（`kind=approval`），支持 approve / reject / edit。

两条 fail-closed 规则：

- 没声明 `writable` → 写工具永远不给（维持原来的 `read_only_subset` 反推）；
- 参考实现的键名（`system_prompt` / `tools` / `interrupt_on`）也认：`tools` 与 `allow`
  同义（精确 → `前缀_` → 子串），写了 `interrupt_on` 即视为声明可写；`interrupt_on`
  里的 `allowed_decisions` 会按工具收窄审批按钮（只写工具名或 `true` 时默认
  approve + reject，不给 edit）。收窄的只是「给人几个按钮」，**哪些工具必须审批**
  仍然是代码里的白名单，YAML 改不了；
- 声明了 `writable` 却没写 `allow` → 按只读处理并记 ERROR。
  「允许写」但不说允许改什么，等于让模型自己决定边界。

`approval_coverage_gaps()` 是配套的验证：只读子 Agent 的该列表必须为空，
可写子 Agent 的非空结果则说明这些工具正被审批中间件接住。装配时非空且不可写
→ 报 ERROR 并从工具表移除，而不是带着绕审风险启动。

## 为什么敢这么写（spike 结论）

子图是命令式调用（`sub.ainvoke` 在工具函数里），不是编译进主图的子图节点，
所以「中断能不能冒泡」「恢复会不会重复写」必须实测，不能靠推断。

用一个按状态推进的假模型（不是按调用次数推进，否则重启不会真的重放）测了三件事：

1. **中断会冒泡到主图的 checkpointer**：主图返回 `__interrupt__`，
   载荷就是 `ApprovalRequest.payload()`。
2. **写操作只执行一次**：恢复时已完成的工具调用由 LangGraph 按 `tool_call_id`
   重放（不重新执行），未完成的那次才真正执行。
3. **代价**：每次恢复都会重跑子 Agent 的模型调用（工具结果不重跑）。
   一个回合里 N 次审批 ≈ N 次额外的规划开销，可接受——写操作本来就该少而慢。

第一次用 `ScriptedChatModel`（按调用次数推进剧本）测时，重启会「跳过」第一步，
看起来像是没有重复写，实际是假模型的假象。换按状态推进的模型后结论才可信。

## 为什么不用 deepagents 的 `interrupt_on`

参考项目（ERP-AGENT）在 `create_deep_agent(interrupt_on=...)` 上声明审批，
但 `interrupt_on` 只作用于主图。子 Agent 里同名的写工具不会被拦——这正是它
`interrupt_coverage_gaps()` 想审计的东西。我们把审批放在中间件里、装进子图，
所以「谁拿到写工具，谁就有审批」，不需要依赖两份声明保持同步。

## 影响

- `backend/subagents/procurement-order.yaml` 是第一个可写子 Agent；
  刻意不给它 `request_order_info` / `ask_missing_fields`（它们本身是中断，
  子图里再叠一层表单会让一个回合对应两张卡，容易点错）。
- 子 Agent 的 `max_turns` 也是递归上限：写流程比分析长，所以给到 8。
- 新增测试：`tests/unit/agent/test_subagents.py` 覆盖「可写才给写工具」
  「writable 无 allow 退回只读」「真实主图停在审批上且批准后只写一次」。
