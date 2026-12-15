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
  it("start 不建空气泡，token 逐字追加到同一气泡，空 token 不改状态", () => {
    const started = run([{ type: "start", sessionId: "s1" }]);
    expect(started.items).toEqual([]);
    expect(started.settled).toBe(false);

    const state = run([
      { type: "start", sessionId: "s1" },
      { type: "token", text: "当前有 " },
      { type: "token", text: "3 条" },
    ]);
    expect(state.items).toHaveLength(1);
    expect(texts(state.items)).toEqual(["当前有 3 条"]);
    expect(reduce(state, { type: "token", text: "" })).toBe(state);
  });

  it("没有 start 也能落字，sessionId 只认 start 事件", () => {
    expect(texts(run([{ type: "token", text: "你好" }]).items)).toEqual(["你好"]);
    expect(run([{ type: "start", sessionId: "abc" }]).sessionId).toBe("abc");
  });
});

describe("工具卡片", () => {
  it("tool_start/tool_end 就地更新，失败保留预览，同名调用各一张卡", () => {
    const okState = run([
      { type: "start", sessionId: "s1" },
      { type: "tool_start", name: "inventory_warning", args: {} },
      { type: "tool_end", name: "inventory_warning", ok: true, preview: '{"total":3}' },
    ]);
    const tools = okState.items.filter((item) => item.kind === "tool");
    expect(tools).toHaveLength(1);
    expect(tools[0]).toMatchObject({ status: "ok", preview: '{"total":3}' });

    const failed = run([
      { type: "tool_start", name: "order_create", args: {} },
      { type: "tool_end", name: "order_create", ok: false, preview: '{"ok":false}' },
    ]);
    expect(failed.items[0]).toMatchObject({
      kind: "tool",
      status: "failed",
      preview: '{"ok":false}',
    });

    const twice = run([
      { type: "tool_start", name: "part_query", args: {} },
      { type: "tool_end", name: "part_query", ok: true, preview: "a" },
      { type: "tool_start", name: "part_query", args: {} },
      { type: "tool_end", name: "part_query", ok: true, preview: "b" },
    ]);
    expect(twice.items).toHaveLength(2);
  });

  it("只有 end 没有 start 时补一张卡片，工具卡片不会吃掉后面的 token", () => {
    const orphan = run([{ type: "tool_end", name: "part_query", ok: true, preview: "a" }]);
    expect(orphan.items[0]).toMatchObject({ kind: "tool", name: "part_query", status: "ok" });

    const ordered = run([
      { type: "start", sessionId: "s1" },
      { type: "tool_start", name: "part_query", args: {} },
      { type: "tool_end", name: "part_query", ok: true, preview: "" },
      { type: "token", text: "找到 2 条" },
    ]);
    expect(texts(ordered.items)).toEqual(["part_query", "找到 2 条"]);
  });
});

describe("评审与打回", () => {
  it("打回清空草稿并记录理由，通过/超时/终态文案不同", () => {
    const revised = run([
      { type: "start", sessionId: "s1" },
      { type: "token", text: "库存看起来还行" },
      { type: "review", verdict: "needs_revision", reason: "没有数字", attempt: 1 },
      { type: "token", text: "当前 3 条，缺口 12 件" },
    ]);
    expect(texts(revised.items)).toEqual([
      "第 1 次评审打回：没有数字",
      "当前 3 条，缺口 12 件",
    ]);

    expect(
      texts(run([{ type: "review", verdict: "satisfied", reason: "有数据支撑", attempt: 1 }]).items),
    ).toEqual(["评审通过：有数据支撑"]);
    expect(
      texts(run([{ type: "review", verdict: "grader_error", reason: "评审超时", attempt: 1 }]).items),
    ).toEqual(["评审未给出结论，已放行"]);
    expect(
      texts(
        run([
          { type: "token", text: "答案" },
          { type: "review", verdict: "max_iterations_reached", reason: "重试用完", attempt: 3 },
        ]).items,
      ),
    ).toEqual(["答案", "评审未通过：重试用完"]);
  });

  it("带逐条标准时给出命中数与未满足项，没有标准时不编", () => {
    const withCriteria = run([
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
    expect(texts(withCriteria.items)).toEqual([
      "第 1 次评审打回：缺金额（命中 1/2；未满足：2. 给出订单金额）",
    ]);

    const noCriteria = run([
      { type: "review", verdict: "satisfied", reason: "有数据支撑", attempt: 1, criteria: [] },
    ]);
    expect(texts(noCriteria.items)).toEqual(["评审通过：有数据支撑"]);
  });
});

describe("收尾", () => {
  it("done 覆盖累积 token 并结束 streaming", () => {
    const state = run([
      { type: "start", sessionId: "s1" },
      { type: "token", text: "草稿" },
      { type: "done", sessionId: "s1", answer: "最终答案", toolCalls: 1 },
    ]);

    expect(texts(state.items)).toEqual(["最终答案"]);
    expect(state.settled).toBe(true);
    expect(state.items[0]).toMatchObject({ kind: "assistant", streaming: false });
  });

  it("error 关掉 streaming 并附 hint；一个字没吐时不留空气泡", () => {
    const partial = run([
      { type: "start", sessionId: "s1" },
      { type: "token", text: "说到一半" },
      { type: "error", message: "对话中断", hint: "重试一次", errorType: "system" },
    ]);
    expect(partial.items.at(-1)).toMatchObject({ kind: "error", message: "对话中断" });
    expect(partial.items[0]).toMatchObject({ kind: "assistant", streaming: false });
    expect(partial.settled).toBe(true);

    const empty = run([
      { type: "start", sessionId: "s1" },
      { type: "error", message: "无法连接后端", errorType: "system" },
    ]);
    expect(empty.items).toHaveLength(1);
    expect(empty.items[0]).toMatchObject({ kind: "error" });
  });

  it("审批帧记下待批准操作并结束本轮", () => {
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
    expect(state.settled).toBe(true);
    expect(texts(state.items)).toContain("等待审批：创建采购订单");
  });

  it("提交或拒绝审批都清掉卡片并留记录；没有待批准时是空操作", () => {
    const pending = run([
      { type: "approval", approvalId: "i1", tool: "order_create", args: {}, reason: "下单" },
    ]);

    const approved = resolveApproval(pending, "approve");
    expect(approved.pendingApproval).toBeNull();
    expect(approved.settled).toBe(false);
    expect(texts(approved.items)).toContain("已批准：order_create");
    expect(texts(resolveApproval(pending, "reject").items)).toContain("已拒绝：order_create");

    const done = run([{ type: "done", sessionId: "s1", answer: "好", toolCalls: 0 }]);
    expect(resolveApproval(done, "approve")).toBe(done);
  });
});

describe("从历史重建与用户消息", () => {
  it("历史按顺序还原且已定稿，空历史得到可继续的会话", () => {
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

    const empty = fromHistory({ id: "s2", messages: [] });
    expect(empty.items).toEqual([]);
    expect(empty.sessionId).toBe("s2");
  });

  it("addUser 追加气泡、重置 settled 并清掉上一轮阶段文案", () => {
    const settled = run([{ type: "done", sessionId: "s1", answer: "好", toolCalls: 0 }]);
    const next = addUser(settled, "那价格呢");
    expect(next.settled).toBe(false);
    expect(next.items.at(-1)).toMatchObject({ kind: "user", text: "那价格呢" });

    const phased = run([{ type: "phase", phase: "result", label: "📊 已完成" }]);
    const fresh = addUser(phased, "再查一次");
    expect(fresh.labels).toEqual({});
    expect(fresh.phase).toBeNull();
  });
});

describe("阶段与待办", () => {
  it("phase 事件记住当前阶段与每个后端文案", () => {
    const state = run([
      { type: "phase", phase: "planning", label: "📝 规划中" },
      { type: "phase", phase: "executing", label: "⚙️ 执行中" },
    ]);
    expect(state.phase).toBe("executing");
    expect(state.phaseLabel).toBe("⚙️ 执行中");
    expect(state.labels).toEqual({ planning: "📝 规划中", executing: "⚙️ 执行中" });
  });

  it("todo_update 整份替换待办清单，坏数据不会清成 null", () => {
    const first = reduce(EMPTY_TURN, {
      type: "todo_update",
      todos: [{ content: "查库存", status: "in_progress" }],
    });
    const second = reduce(first, {
      type: "todo_update",
      todos: [
        { content: "查库存", status: "completed" },
        { content: "比价", status: "pending" },
      ],
    });
    expect(second.todos).toHaveLength(2);
    expect(second.todos.at(0)?.status).toBe("completed");

    const broken = reduce(EMPTY_TURN, { type: "todo_update", todos: "oops" });
    expect(broken.todos).toEqual([]);
  });
});

describe("子 Agent 与工具正文", () => {
  it("子 Agent token 独立成块且连续合并，不拼进主回答", () => {
    const mixed = run([
      { type: "token", text: "主答案第一段" },
      { type: "token", text: "子分析", source: "subagent" },
      { type: "token", text: "主答案第二段" },
    ]);
    expect(mixed.items.map((item) => item.kind)).toEqual(["assistant", "subagent", "assistant"]);
    expect(texts(mixed.items)).toEqual(["主答案第一段", "子分析", "主答案第二段"]);

    const merged = run([
      { type: "token", text: "先", source: "subagent" },
      { type: "token", text: "后", source: "subagent" },
    ]);
    expect(merged.items).toHaveLength(1);
    expect(texts(merged.items)).toEqual(["先后"]);
  });

  it("tool_result 正文优先于预览，consumeTool 只清目标卡片", () => {
    const body = '{"ok":true,"data":{"kind":"form","fields":[]}}';
    const state = run([
      { type: "tool_start", name: "ask_missing_fields", args: {} },
      { type: "tool_result", name: "ask_missing_fields", content: body, truncated: false },
      {
        type: "tool_end",
        name: "ask_missing_fields",
        ok: true,
        preview: '{"ok":true,"data":',
        truncated: true,
      },
    ]);
    expect(state.items[0]).toMatchObject({ result: body, truncated: true });

    const previewOnly = run([
      { type: "tool_start", name: "part_query", args: {} },
      { type: "tool_end", name: "part_query", ok: true, preview: '{"total":1}' },
    ]);
    expect(previewOnly.items[0]).toMatchObject({ preview: '{"total":1}', truncated: false });

    const twoCards = run([
      { type: "tool_start", name: "part_query", args: {} },
      { type: "tool_end", name: "part_query", ok: true, preview: "a" },
      { type: "tool_start", name: "ask_missing_fields", args: {} },
      { type: "tool_end", name: "ask_missing_fields", ok: true, preview: '{"kind":"form"}' },
    ]);
    const consumed = consumeTool(twoCards, twoCards.items[1]!.id);
    expect(consumed.items[0]).toMatchObject({ preview: "a" });
    expect(consumed.items[1]).toMatchObject({ preview: "" });
    expect(twoCards.items[1]).toMatchObject({ preview: '{"kind":"form"}' });
  });
});

describe("中断卡", () => {
  it("中断帧转成待处理卡片并结束本轮，提交后清掉并允许推流", () => {
    const interrupt = {
      type: "interrupt" as const,
      approvalId: "i1",
      kind: "order_info",
      message: "这张订单还差这些信息",
      problems: [{ field: "lines", message: "还没有任何采购明细" }],
      missingFields: ["lines"],
      draft: { lines: [] },
    };
    const state = run([{ type: "start", sessionId: "s1" }, interrupt]);
    expect(state.pendingInterrupt).toMatchObject({ approvalId: "i1", kind: "order_info" });
    expect(state.settled).toBe(true);

    const submitted = resolveInterrupt(state);
    expect(submitted.pendingInterrupt).toBeNull();
    expect(submitted.settled).toBe(false);
  });
});
