import { beforeEach, describe, expect, it } from "vitest";

import {
  addUser,
  EMPTY_TURN,
  reduce,
  resetIds,
  consumeTool,
  fromHistory,
  resolveApproval,
  resolveInterrupt,
  type TurnItem,
} from "./turn";
import type { ChatEvent } from "./types";

beforeEach(() => {
  resetIds();
});

function run(events: ChatEvent[]) {
  return events.reduce(reduce, EMPTY_TURN);
}

function texts(items: TurnItem[]): string[] {
  return items.map((item) => (item.kind === "tool" ? item.name : "text" in item ? item.text : ""));
}

describe("token 累积", () => {
  it("start 不建空气泡（答案要排在工具卡片之后）", () => {
    const state = run([{ type: "start", sessionId: "s1" }]);

    expect(state.items).toEqual([]);
    expect(state.settled).toBe(false);
  });

  it("token 逐字追加到同一个气泡", () => {
    const state = run([
      { type: "start", sessionId: "s1" },
      { type: "token", text: "当前有 " },
      { type: "token", text: "3 条" },
    ]);

    expect(state.items).toHaveLength(1);
    expect(texts(state.items)).toEqual(["当前有 3 条"]);
  });

  it("没有 start 也能落字（防御式：事件丢了不该整段消失）", () => {
    const state = run([{ type: "token", text: "你好" }]);

    expect(texts(state.items)).toEqual(["你好"]);
  });

  it("空 token 不改状态（避免无意义重渲染）", () => {
    const once = run([{ type: "token", text: "好" }]);
    const twice = reduce(once, { type: "token", text: "" });

    expect(twice).toBe(once);
  });

  it("sessionId 从 start 事件来，前端不自己造", () => {
    expect(run([{ type: "start", sessionId: "abc" }]).sessionId).toBe("abc");
  });
});

describe("工具卡片", () => {
  it("tool_start 建卡片，tool_end 就地更新", () => {
    const state = run([
      { type: "start", sessionId: "s1" },
      { type: "tool_start", name: "inventory_warning", args: {} },
      { type: "tool_end", name: "inventory_warning", ok: true, preview: '{"total":3}' },
    ]);

    const tools = state.items.filter((item) => item.kind === "tool");

    expect(tools).toHaveLength(1);
    expect(tools[0]).toMatchObject({ status: "ok", preview: '{"total":3}' });
  });

  it("工具失败时状态是 failed，预览照样保留", () => {
    const state = run([
      { type: "tool_start", name: "order_create", args: {} },
      { type: "tool_end", name: "order_create", ok: false, preview: '{"ok":false}' },
    ]);

    expect(state.items[0]).toMatchObject({ kind: "tool", status: "failed" });
  });

  it("同名工具调两次会得到两张卡片", () => {
    const state = run([
      { type: "tool_start", name: "part_query", args: {} },
      { type: "tool_end", name: "part_query", ok: true, preview: "a" },
      { type: "tool_start", name: "part_query", args: {} },
      { type: "tool_end", name: "part_query", ok: true, preview: "b" },
    ]);

    expect(state.items).toHaveLength(2);
  });

  it("只有 end 没有 start（事件丢失）时补一张卡片", () => {
    const state = run([{ type: "tool_end", name: "part_query", ok: true, preview: "a" }]);

    expect(state.items[0]).toMatchObject({ kind: "tool", name: "part_query", status: "ok" });
  });

  it("工具卡片不会吃掉后面的 token", () => {
    const state = run([
      { type: "start", sessionId: "s1" },
      { type: "tool_start", name: "part_query", args: {} },
      { type: "tool_end", name: "part_query", ok: true, preview: "" },
      { type: "token", text: "找到 2 条" },
    ]);

    // 工具卡片在前、答案在后：这才是用户读到的顺序
    expect(texts(state.items)).toEqual(["part_query", "找到 2 条"]);
  });
});

describe("评审与打回", () => {
  it("打回时清空草稿，只留一条说明", () => {
    const state = run([
      { type: "start", sessionId: "s1" },
      { type: "token", text: "库存看起来还行" },
      { type: "review", verdict: "needs_revision", reason: "没有数字", attempt: 1 },
      { type: "token", text: "当前 3 条，缺口 12 件" },
    ]);

    expect(texts(state.items)).toEqual(["第 1 次评审打回：没有数字", "当前 3 条，缺口 12 件"]);
  });

  it("评审通过也留一条说明（用户知道为什么多等了一会儿）", () => {
    const state = run([{ type: "review", verdict: "satisfied", reason: "有数据支撑", attempt: 1 }]);

    expect(texts(state.items)).toEqual(["评审通过：有数据支撑"]);
  });

  it("评审超时只说一句「已放行」，不说「通过」", () => {
    const state = run([{ type: "review", verdict: "grader_error", reason: "评审超时", attempt: 1 }]);

    expect(texts(state.items)).toEqual(["评审未给出结论，已放行"]);
  });

  it("终态判定（failed / 重试用完）留一句「未通过」，但不清掉草稿", () => {
    const state = run([
      { type: "token", text: "答案" },
      { type: "review", verdict: "max_iterations_reached", reason: "重试用完", attempt: 3 },
    ]);

    expect(texts(state.items)).toEqual(["答案", "评审未通过：重试用完"]);
  });

  it("带逐条标准时给出命中数与未满足项（用户才知道按什么打回）", () => {
    const state = run([
      {
        type: "review",
        verdict: "needs_revision",
        reason: "缺金额",
        attempt: 1,
        criteria: [
          { text: "1. 使用真实工具数据", satisfied: true },
          { text: "2. 给出订单金额", satisfied: false },
        ],
      },
    ]);

    expect(texts(state.items)).toEqual([
      "第 1 次评审打回：缺金额（命中 1/2；未满足：2. 给出订单金额）",
    ]);
  });

  it("没有逐条标准时不编命中数", () => {
    const state = run([
      { type: "review", verdict: "satisfied", reason: "有数据支撑", attempt: 1, criteria: [] },
    ]);

    expect(texts(state.items)).toEqual(["评审通过：有数据支撑"]);
  });
});

describe("收尾", () => {
  it("done.answer 覆盖累积的 token（它是重跑后的最终版）", () => {
    const state = run([
      { type: "start", sessionId: "s1" },
      { type: "token", text: "草稿" },
      { type: "done", sessionId: "s1", answer: "最终答案", toolCalls: 1 },
    ]);

    expect(texts(state.items)).toEqual(["最终答案"]);
    expect(state.settled).toBe(true);
  });

  it("done 之后气泡不再是 streaming", () => {
    const state = run([
      { type: "start", sessionId: "s1" },
      { type: "done", sessionId: "s1", answer: "好", toolCalls: 0 },
    ]);

    expect(state.items[0]).toMatchObject({ kind: "assistant", streaming: false });
  });

  it("error 关掉 streaming 并附上 hint", () => {
    const state = run([
      { type: "start", sessionId: "s1" },
      { type: "token", text: "说到一半" },
      { type: "error", message: "对话中断", hint: "重试一次", errorType: "system" },
    ]);

    expect(state.items.at(-1)).toMatchObject({ kind: "error", message: "对话中断" });
    expect(state.items[0]).toMatchObject({ kind: "assistant", streaming: false });
    expect(state.settled).toBe(true);
  });

  it("一个字都没吐就出错时不留空气泡", () => {
    const state = run([
      { type: "start", sessionId: "s1" },
      { type: "error", message: "无法连接后端", errorType: "system" },
    ]);

    expect(state.items).toHaveLength(1);
    expect(state.items[0]).toMatchObject({ kind: "error" });
  });

  it("审批帧记下待批准的操作", () => {
    const state = run([
      { type: "start", sessionId: "s1" },
      {
        type: "approval",
        approvalId: "i1",
        tool: "order_create",
        args: { quantity: 5 },
        reason: "创建采购订单",
      },
    ]);

    expect(state.pendingApproval).toMatchObject({
      approvalId: "i1",
      tool: "order_create",
      reason: "创建采购订单",
    });
  });

  it("提交审批后清掉卡片，并留一条记录", () => {
    const pending = run([
      { type: "approval", approvalId: "i1", tool: "order_create", args: {}, reason: "下单" },
    ]);

    const approved = resolveApproval(pending, "approve");

    expect(approved.pendingApproval).toBeNull();
    expect(approved.settled).toBe(false); // 后续事件流继续往这里写
    expect(texts(approved.items)).toContain("已批准：order_create");
  });

  it("拒绝同样留记录（文字要说清是拒绝）", () => {
    const pending = run([
      { type: "approval", approvalId: "i1", tool: "order_create", args: {}, reason: "下单" },
    ]);

    expect(texts(resolveApproval(pending, "reject").items)).toContain(
      "已拒绝：order_create",
    );
  });

  it("没有待批准操作时 resolveApproval 是空操作", () => {
    const state = run([{ type: "done", sessionId: "s1", answer: "好", toolCalls: 0 }]);

    expect(resolveApproval(state, "approve")).toBe(state);
  });

  it("审批也是本轮的终点（等下一个人工动作）", () => {
    const state = run([
      { type: "start", sessionId: "s1" },
      {
        type: "approval",
        approvalId: "i1",
        tool: "order_create",
        args: {},
        reason: "创建采购订单",
      },
    ]);

    expect(state.settled).toBe(true);
    expect(texts(state.items)).toContain("等待审批：创建采购订单");
  });
});

describe("从历史重建", () => {
  it("用户与助手消息按顺序还原，且已定稿", () => {
    const state = fromHistory({
      id: "s1",
      messages: [
        { role: "user", content: "查低库存" },
        { role: "assistant", content: "3 条" },
      ],
    });

    expect(texts(state.items)).toEqual(["查低库存", "3 条"]);
    expect(state.items.every((item) => item.kind !== "assistant" || !item.streaming)).toBe(true);
    expect(state.sessionId).toBe("s1");
    expect(state.settled).toBe(true);
  });

  it("空历史得到一个可继续的会话", () => {
    const state = fromHistory({ id: "s2", messages: [] });

    expect(state.items).toEqual([]);
    expect(state.sessionId).toBe("s2");
  });
});

describe("用户消息", () => {
  it("addUser 追加气泡并把 settled 置回 false", () => {
    const settled = run([{ type: "done", sessionId: "s1", answer: "好", toolCalls: 0 }]);

    const state = addUser(settled, "那价格呢");

    expect(state.settled).toBe(false);
    expect(state.items.at(-1)).toMatchObject({ kind: "user", text: "那价格呢" });
  });
});

describe("表单提交", () => {
  it("consumeTool 清掉预览，卡片不再渲染表单", () => {
    const state = run([
      { type: "tool_start", name: "ask_missing_fields", args: {} },
      { type: "tool_end", name: "ask_missing_fields", ok: true, preview: '{"kind":"form"}' },
    ]);
    const id = state.items[0]!.id;

    const consumed = consumeTool(state, id);

    expect(consumed.items[0]).toMatchObject({ kind: "tool", preview: "" });
    expect(state.items[0]).toMatchObject({ kind: "tool", preview: '{"kind":"form"}' }); // 不可变
  });

  it("consumeTool 不动别的卡片", () => {
    const state = run([
      { type: "tool_start", name: "part_query", args: {} },
      { type: "tool_end", name: "part_query", ok: true, preview: "a" },
      { type: "tool_start", name: "ask_missing_fields", args: {} },
      { type: "tool_end", name: "ask_missing_fields", ok: true, preview: "b" },
    ]);

    const consumed = consumeTool(state, state.items[1]!.id);

    expect(consumed.items[0]).toMatchObject({ preview: "a" });
    expect(consumed.items[1]).toMatchObject({ preview: "" });
  });
});

describe("阶段", () => {
  it("phase 事件被记住，供进度条渲染", () => {
    const state = run([
      { type: "phase", phase: "planning", label: "规划中" },
      { type: "phase", phase: "executing", label: "执行中" },
    ]);

    expect(state.phase).toBe("executing");
    expect(state.phaseLabel).toBe("执行中");
  });

  it("记住每个阶段的后端文案：改 yaml 的 label 要能被看见", () => {
    const state = run([
      { type: "phase", phase: "planning", label: "📝 规划中" },
      { type: "phase", phase: "executing", label: "⚙️ 执行中" },
    ]);

    expect(state.labels).toEqual({ planning: "📝 规划中", executing: "⚙️ 执行中" });
  });

  it("新一轮清掉上一轮的文案，避免拿旧 label 冒充新阶段", () => {
    const first = run([{ type: "phase", phase: "result", label: "📊 已完成" }]);
    const second = addUser(first, "再查一次");

    expect(second.labels).toEqual({});
    expect(second.phase).toBeNull();
  });
});

describe("todo_update", () => {
  it("整份替换待办清单", () => {
    const first = reduce(EMPTY_TURN, { type: "todo_update", todos: [
      { content: "查库存", status: "in_progress" },
    ] });
    const second = reduce(first, { type: "todo_update", todos: [
      { content: "查库存", status: "completed" },
      { content: "比价", status: "pending" },
    ] });

    expect(second.todos).toHaveLength(2);
    expect(second.todos.at(0)?.status).toBe("completed");
  });

  it("坏数据不会把清单清空成 null", () => {
    const state = reduce(EMPTY_TURN, { type: "todo_update", todos: "oops" });

    expect(state.todos).toEqual([]);
  });
});

describe("子 Agent 的 token", () => {
  it("不拼进主回答气泡", () => {
    const state = run([
      { type: "token", text: "主答案第一段" },
      { type: "token", text: "子分析", source: "subagent" },
      { type: "token", text: "主答案第二段" },
    ]);

    const kinds = state.items.map((item) => item.kind);
    expect(kinds).toEqual(["assistant", "subagent", "assistant"]);
    expect(texts(state.items)).toEqual(["主答案第一段", "子分析", "主答案第二段"]);
  });

  it("连续的子 Agent token 合成一块", () => {
    const state = run([
      { type: "token", text: "先", source: "subagent" },
      { type: "token", text: "后", source: "subagent" },
    ]);

    expect(state.items).toHaveLength(1);
    expect(texts(state.items)).toEqual(["先后"]);
  });
});

describe("工具正文与截断", () => {
  it("tool_result 的正文存在卡片上，供表单/图表解析", () => {
    const body = '{"ok":true,"data":{"kind":"form","fields":[]}}';
    const state = run([
      { type: "tool_start", name: "ask_missing_fields", args: {} },
      { type: "tool_result", name: "ask_missing_fields", content: body, truncated: false },
      { type: "tool_end", name: "ask_missing_fields", ok: true, preview: '{"ok":true,"data":', truncated: true },
    ]);

    expect(state.items[0]).toMatchObject({ result: body, truncated: true });
  });

  it("没有 tool_result 时沿用预览（普通小结果）", () => {
    const state = run([
      { type: "tool_start", name: "part_query", args: {} },
      { type: "tool_end", name: "part_query", ok: true, preview: '{"total":1}' },
    ]);

    expect(state.items[0]).toMatchObject({ preview: '{"total":1}', truncated: false });
  });
});

describe("中断卡", () => {
  const interrupt = {
    type: "interrupt" as const,
    approvalId: "i1",
    kind: "order_info",
    message: "这张订单还差这些信息",
    problems: [{ field: "lines", message: "还没有任何采购明细" }],
    missingFields: ["lines"],
    draft: { lines: [] },
  };

  it("中断帧转成待处理卡片并结束这一轮", () => {
    const state = run([{ type: "start", sessionId: "s1" }, interrupt]);

    expect(state.pendingInterrupt).toMatchObject({ approvalId: "i1", kind: "order_info" });
    // 停在中断上：界面必须挡住新提问，否则后端会 400
    expect(state.settled).toBe(true);
  });

  it("提交后清掉卡片，重新允许推流", () => {
    const pending = run([interrupt]);
    const submitted = resolveInterrupt(pending);

    expect(submitted.pendingInterrupt).toBeNull();
    expect(submitted.settled).toBe(false);
  });
});
