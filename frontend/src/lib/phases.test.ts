import { describe, expect, it } from "vitest";

import { PHASE_STEPS, phaseIndex, stepStatuses } from "./phases";

describe("阶段顺序", () => {
  it("四阶段顺序与后端一致", () => {
    expect(PHASE_STEPS.map((step) => step.phase)).toEqual([
      "planning",
      "executing",
      "reviewing",
      "result",
    ]);
  });

  it("每一格都有中文标签（进度条上直接显示，不做映射表）", () => {
    expect(PHASE_STEPS.map((step) => step.label)).toEqual(["规划", "执行", "审查", "完成"]);
  });

  it("phaseIndex 按阶段取值", () => {
    expect(phaseIndex("planning")).toBe(0);
    expect(phaseIndex("result")).toBe(3);
  });
});

describe("每一格的状态", () => {
  it("还没有阶段时全是 pending", () => {
    expect(stepStatuses([], null)).toEqual(["pending", "pending", "pending", "pending"]);
  });

  it("规划中：只有第一格亮了", () => {
    expect(stepStatuses(["planning"], "planning")).toEqual([
      "active",
      "pending",
      "pending",
      "pending",
    ]);
  });

  it("执行中：规划已完成", () => {
    expect(stepStatuses(["planning", "executing"], "executing")).toEqual([
      "done",
      "active",
      "pending",
      "pending",
    ]);
  });

  it("走了评审：审查格被点亮过", () => {
    expect(stepStatuses(["planning", "executing", "reviewing"], "reviewing")).toEqual([
      "done",
      "done",
      "active",
      "pending",
    ]);
  });

  it("不评审直接出结果：审查标成 skipped，而不是 pending", () => {
    // 画成 pending 会让用户以为「还卡在审查」，其实是流程设计上就不走这一步
    expect(stepStatuses(["planning", "executing"], "result")).toEqual([
      "done",
      "done",
      "skipped",
      "active",
    ]);
  });

  it("评审后再出结果：全部走完", () => {
    expect(stepStatuses(["planning", "executing", "reviewing"], "result")).toEqual([
      "done",
      "done",
      "done",
      "active",
    ]);
  });

  it("打回后重跑：执行格重新点亮，审查保持已完成", () => {
    expect(
      stepStatuses(["planning", "executing", "reviewing", "executing"], "executing"),
    ).toEqual(["done", "active", "done", "pending"]);
  });
});
