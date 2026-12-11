import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";

import PhaseBar from "./PhaseBar";

/**
 * 进度条上的字来自 `harness.yaml: phases[].label`（后端随 phase 事件下发）。
 * 这个测试钉的是「改 yaml 能看见」——前端内置文案只负责还没收到的阶段。
 */

describe("PhaseBar 文案", () => {
  it("已收到的阶段用后端 label", () => {
    const html = renderToStaticMarkup(
      <PhaseBar visited={["planning"]} current="planning" labels={{ planning: "📝 规划中" }} />,
    );

    expect(html).toContain("📝 规划中");
  });

  it("还没收到的阶段回退到内置文案，不留空白", () => {
    const html = renderToStaticMarkup(
      <PhaseBar visited={["planning"]} current="planning" labels={{ planning: "📝 规划中" }} />,
    );

    expect(html).toContain("执行");
    expect(html).toContain("完成");
  });

  it("没有 label 时全部用内置文案（历史回放没有阶段事件）", () => {
    const html = renderToStaticMarkup(<PhaseBar visited={[]} current="executing" />);

    expect(html).toContain("规划");
    expect(html).toContain("执行");
  });

  it("没有当前阶段就不渲染（还没开始的一轮）", () => {
    expect(renderToStaticMarkup(<PhaseBar visited={[]} current={null} />)).toBe("");
  });
});
