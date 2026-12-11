/**
 * 四阶段进度条的数据来源。
 *
 * 阶段不是前端猜的：后端每个 phase 事件都带真实阶段（规划/执行/审查/完成），
 * 前端只负责「点亮到第几格」。所以这里没有任何超时推断——一个假的进度条
 * 在系统卡住时会一直停在 60%，比没有进度条更让人焦虑。
 *
 * 「跳过」这一档是必要的：单点查询不评审，阶段会从执行直接跳到完成；
 * 如果把它画成「未到达」，用户会以为流程卡在了审查那一步。
 *
 * 文案只是**兜底**：真实文案来自 harness.yaml 的 ``phases[].label``，后端随 phase
 * 事件下发，所以改了 yaml 进度条上的字会变。这里保留内置文案只是为了「还没收到的阶段」
 * 不显示成空白。
 */

import type { Phase } from "./types";

export interface Step {
  phase: Phase;
  label: string;
}

export type StepStatus = "done" | "active" | "pending" | "skipped";

export const PHASE_STEPS: readonly Step[] = [
  { phase: "planning", label: "规划" },
  { phase: "executing", label: "执行" },
  { phase: "reviewing", label: "审查" },
  { phase: "result", label: "完成" },
];

export function phaseIndex(phase: Phase): number {
  return PHASE_STEPS.findIndex((step) => step.phase === phase);
}

/**
 * 每一格的状态。
 *
 * ``visited`` 是这一轮真实经过的阶段（去重、按顺序），``current`` 是当前所在阶段。
 * 没经过但位置在当前阶段之前 → skipped（流程确实越过了它，不是没走到）。
 */
export function stepStatuses(visited: readonly Phase[], current: Phase | null): StepStatus[] {
  if (!current) return PHASE_STEPS.map(() => "pending");
  const currentIndex = phaseIndex(current);

  return PHASE_STEPS.map((step, index) => {
    if (index === currentIndex) return "active";
    if (visited.includes(step.phase)) return "done";
    if (index < currentIndex) return "skipped";
    return "pending";
  });
}
