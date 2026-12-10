import { describe, expect, it } from "vitest";

import { parseTodos, statusMark, todoProgress } from "./todos";

describe("parseTodos", () => {
  it("保留合法条目", () => {
    const todos = parseTodos([
      { content: "查低库存", status: "completed" },
      { content: "比价", status: "in_progress" },
    ]);

    expect(todos).toHaveLength(2);
    expect(todos.at(1)?.status).toBe("in_progress");
  });

  it("坏条目被丢掉，好条目照常保留", () => {
    const todos = parseTodos([
      { content: "好的", status: "pending" },
      { content: "  ", status: "pending" },
      { content: "状态不对", status: "doing" },
      { nope: 1 },
      null,
    ]);

    expect(todos).toEqual([{ content: "好的", status: "pending" }]);
  });

  it("不是数组就是空清单", () => {
    expect(parseTodos(undefined)).toEqual([]);
    expect(parseTodos("todos")).toEqual([]);
    expect(parseTodos({})).toEqual([]);
  });
});

describe("todoProgress", () => {
  it("算出完成数与百分比", () => {
    const progress = todoProgress([
      { content: "a", status: "completed" },
      { content: "b", status: "in_progress" },
      { content: "c", status: "pending" },
    ]);

    expect(progress.done).toBe(1);
    expect(progress.total).toBe(3);
    expect(progress.percent).toBe(33);
    expect(progress.current?.content).toBe("b");
  });

  it("空清单是 0/0，不是 NaN", () => {
    const progress = todoProgress([]);

    expect(progress.total).toBe(0);
    expect(progress.percent).toBe(0);
    expect(progress.current).toBeNull();
  });

  it("全部完成时没有当前步骤", () => {
    const progress = todoProgress([{ content: "a", status: "completed" }]);

    expect(progress.percent).toBe(100);
    expect(progress.current).toBeNull();
  });
});

describe("statusMark", () => {
  it("三种状态各有符号", () => {
    expect(statusMark("completed")).toBe("✓");
    expect(statusMark("in_progress")).toBe("▸");
    expect(statusMark("pending")).toBe("·");
  });
});
