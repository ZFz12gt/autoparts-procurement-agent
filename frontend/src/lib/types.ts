/**
 * 与后端 SSE 契约一一对应的类型。
 *
 * 这份文件是前端的「合同」：后端改事件名、改字段，先改这里，别处编译不过就都露出来了。
 * 所以宁可啰嗦，也不要用 `any` 吞掉未知字段——契约漂移最典型的表现就是界面上少一行字，
 * 没有任何报错。
 */

/** 后端四阶段（planning / executing / reviewing / result）。 */
export type Phase = "planning" | "executing" | "reviewing" | "result";

/** 后端五档评审结论（与 ``review_gate.Verdict`` 逐字对应，契约测试盯着）。 */
export type ReviewVerdict =
  | "satisfied"
  | "needs_revision"
  | "failed"
  | "max_iterations_reached"
  | "grader_error";

/** 评审标准的一条命中情况（后端逐条对齐 rubric 编号行，对不上的会被丢掉）。 */
export interface ReviewCriterion {
  text: string;
  satisfied: boolean;
}

/** 中断帧里的字段问题（后端 order_info 的 problems）。 */
export interface InterruptProblem {
  field: string;
  message: string;
}

/**
 * 停在中断上等用户补充的详情。
 *
 * ``kind`` 决定渲染哪种卡片：``order_info`` 是补订单字段，其它值后端目前还没产出。
 */
export interface PendingInterrupt {
  approvalId: string;
  kind: string;
  message: string;
  problems: InterruptProblem[];
  missingFields: string[];
  draft: unknown;
}

export type ChatEvent =
  | { type: "start"; sessionId: string }
  | { type: "token"; text: string; source?: string }
  | { type: "tool_start"; name: string; args: unknown }
  // 参数是流式累积出来的：tool_start 里往往是空对象，完整值靠这帧补
  | { type: "tool_args"; name: string; args: unknown }
  | {
      type: "tool_result";
      name: string;
      content: string;
      truncated: boolean;
    }
  | { type: "tool_end"; name: string; ok: boolean; preview: string; truncated?: boolean }
  | { type: "phase"; phase: Phase; label: string }
  | { type: "todo_update"; todos: unknown }
  | {
      type: "review";
      verdict: ReviewVerdict;
      reason: string;
      attempt: number;
      criteria?: readonly ReviewCriterion[];
    }
  | {
      type: "approval";
      approvalId: string;
      tool: string;
      args: unknown;
      reason: string;
    }
  | {
      type: "interrupt";
      approvalId: string;
      kind: string;
      message: string;
      problems: InterruptProblem[];
      missingFields: string[];
      draft: unknown;
    }
  | { type: "done"; sessionId: string; answer: string; toolCalls: number }
  | { type: "error"; message: string; hint?: string; errorType?: string };

/** 一帧原始事件：`event: <名字>` + 一行 JSON。 */
export interface RawFrame {
  event: string;
  data: Record<string, unknown>;
}

const PHASES: readonly Phase[] = ["planning", "executing", "reviewing", "result"];
const VERDICTS: readonly ReviewVerdict[] = [
  "satisfied",
  "needs_revision",
  "failed",
  "max_iterations_reached",
  "grader_error",
];

function str(value: unknown, fallback = ""): string {
  return typeof value === "string" ? value : fallback;
}

function num(value: unknown, fallback = 0): number {
  return typeof value === "number" && Number.isFinite(value) ? value : fallback;
}

function criteriaOf(value: unknown): ReviewCriterion[] {
  if (!Array.isArray(value)) return [];
  return value.flatMap((raw) => {
    if (typeof raw !== "object" || raw === null) return [];
    const item = raw as Record<string, unknown>;
    if (typeof item.text !== "string") return [];
    return [{ text: item.text, satisfied: item.satisfied === true }];
  });
}

function namesOf(value: unknown): string[] {
  if (!Array.isArray(value)) return [];
  return value.filter((item): item is string => typeof item === "string");
}

function problemsOf(value: unknown): InterruptProblem[] {
  if (!Array.isArray(value)) return [];
  return value.flatMap((raw) => {
    if (typeof raw !== "object" || raw === null) return [];
    const item = raw as Record<string, unknown>;
    if (typeof item.field !== "string" || typeof item.message !== "string") return [];
    return [{ field: item.field, message: item.message }];
  });
}

/**
 * 把原始帧翻译成有类型的事件。
 *
 * 认不出的事件返回 `null` 而不是抛错：后端将来加一个前端还不知道的事件，
 * 界面应该照常工作，而不是整条流炸掉。
 */
export function toChatEvent(frame: RawFrame): ChatEvent | null {
  const { data } = frame;
  switch (frame.event) {
    case "start":
      return { type: "start", sessionId: str(data.sessionId) };
    case "token":
      // ``source`` 区分主 Agent 与子 Agent：混在一起会拼出前后不接的段落
      return { type: "token", text: str(data.text), source: str(data.source, "main") };
    case "tool_start":
      return { type: "tool_start", name: str(data.name), args: data.arguments };
    case "tool_args":
      return { type: "tool_args", name: str(data.name), args: data.args };
    case "tool_result":
      // 工具正文比 preview 宽得多：表单/图表 JSON 要从这里读，截断的预览解析不了
      return {
        type: "tool_result",
        name: str(data.name),
        content: str(data.content),
        truncated: data.truncated === true,
      };
    case "tool_end":
      return {
        type: "tool_end",
        name: str(data.name),
        ok: data.ok === true,
        preview: str(data.preview),
        truncated: data.truncated === true,
      };
    case "phase": {
      const phase = str(data.phase) as Phase;
      if (!PHASES.includes(phase)) return null;
      return { type: "phase", phase, label: str(data.label, phase) };
    }
    case "todo_update":
      // 形状校验交给 lib/todos.ts：坏条目整份丢弃会让面板闪一下又消失
      return { type: "todo_update", todos: data.todos };
    case "review": {
      const verdict = str(data.verdict) as ReviewVerdict;
      if (!VERDICTS.includes(verdict)) return null;
      return {
        type: "review",
        verdict,
        reason: str(data.reason),
        attempt: num(data.attempt, 1),
        criteria: criteriaOf(data.criteria),
      };
    }
    case "approval":
      return {
        type: "approval",
        approvalId: str(data.approvalId),
        tool: str(data.tool),
        args: data.arguments,
        reason: str(data.reason),
      };
    case "interrupt":
      return {
        type: "interrupt",
        approvalId: str(data.approvalId),
        kind: str(data.kind, "unknown"),
        message: str(data.message),
        problems: problemsOf(data.problems),
        missingFields: namesOf(data.missingFields),
        draft: data.draft,
      };
    case "done":
      return {
        type: "done",
        sessionId: str(data.sessionId),
        answer: str(data.answer),
        toolCalls: num(data.toolCalls),
      };
    case "error":
      return {
        type: "error",
        message: str(data.message, "未知错误"),
        hint: typeof data.hint === "string" ? data.hint : undefined,
        errorType: typeof data.errorType === "string" ? data.errorType : undefined,
      };
    default:
      return null;
  }
}
