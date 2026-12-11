"use client";

/**
 * 四阶段进度条。
 *
 * 数据全部来自后端的 phase 事件（真实阶段），前端不做「按时间猜进度」那套。
 * 假进度条在系统卡住时会一直停在 60%，比没有进度条更让人焦虑。
 */

import { PHASE_STEPS, stepStatuses, type StepStatus } from "@/lib/phases";
import type { Phase } from "@/lib/types";

const MARKS: Record<StepStatus, string> = {
  done: "✓",
  active: "●",
  pending: "○",
  skipped: "—",
};

export default function PhaseBar({
  visited,
  current,
  labels,
}: {
  visited: readonly Phase[];
  current: Phase | null;
  /** 后端下发的阶段文案（harness.yaml 改了就变）；没到的阶段还没收到，用内置文案。 */
  labels?: Partial<Record<Phase, string>>;
}) {
  if (!current) return null;
  const statuses = stepStatuses(visited, current);

  return (
    <ol className="phasebar" aria-label="处理阶段">
      {PHASE_STEPS.map((step, index) => {
        const status = statuses[index] ?? "pending";
        return (
          <li key={step.phase} className={`phase ${status}`}>
            <span className="mark" aria-hidden>
              {MARKS[status]}
            </span>
            <span className="phase-label">{labels?.[step.phase] ?? step.label}</span>
            {status === "skipped" ? <span className="sr-only">（已跳过）</span> : null}
          </li>
        );
      })}
    </ol>
  );
}
