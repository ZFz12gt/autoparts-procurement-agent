/**
 * 一轮对话的界面状态归约：事件进 → 列表出。
 *
 * 单独抽出来是为了能测：界面里最容易错的是「什么时候清空、什么时候覆盖」，
 * 而这些又最容易在真实点击中被忽略（一个多出来的旧草稿气泡，谁都不会注意）。
 *
 * 三条规则，都是被后端行为逼出来的：
 * 1. 打回重跑会**先流出草稿**，所以 review=revise 时必须清空当前气泡，
 *    否则用户看到「草稿+修正」拼在一起的怪句子；
 * 2. `done.answer` 是权威答案，覆盖已累积的 token —— 它包含重跑后的最终版本；
 * 3. 工具卡片按「最后一个同名且还在跑」的匹配，因为一轮里同名工具可能被调多次。
 */

import { parseTodos, type Todo } from "./todos";
import type { ChatEvent, PendingInterrupt, Phase, ReviewCriterion } from "./types";

export type ToolStatus = "running" | "ok" | "failed";

export type TurnItem =
  | { kind: "user"; id: string; text: string }
  | { kind: "assistant"; id: string; text: string; streaming: boolean }
  | { kind: "subagent"; id: string; source: string; text: string }
  | {
      kind: "tool";
      id: string;
      name: string;
      status: ToolStatus;
      /** ``tool_end`` 的预览（600 字符）：只用于显示。 */
      preview: string;
      /** ``tool_args`` 下发的参数（紧凑 JSON）：摘要行靠它说清「拿什么调的」。 */
      args?: string;
      /** ``tool_result`` 的正文（与模型侧额度对齐，8000 字符）：表单/图表从这里解析。 */
      result?: string;
      /** 后端说已经截断：内容不再完整，不能再当 JSON 解析。 */
      truncated?: boolean;
    }
  | { kind: "note"; id: string; text: string }
  | { kind: "error"; id: string; message: string; hint?: string };

export interface PendingApproval {
  approvalId: string;
  tool: string;
  reason: string;
  args: unknown;
}

export interface TurnState {
  items: TurnItem[];
  phase: Phase | null;
  phaseLabel: string;
  /** 后端下发的阶段文案（harness.yaml: phases[].label）。进度条优先用它，
   * 缺了才回退到前端内置文案——否则改 yaml 的 label 永远不会被看见。 */
  labels: Partial<Record<Phase, string>>;
  /** 这一轮真实经过的阶段（去重、按顺序）：进度条据此区分「已过」与「跳过」。 */
  visited: Phase[];
  /** 模型写的计划（后端整份下发，这里整份替换）。 */
  todos: Todo[];
  sessionId: string | null;
  /** 流是否结束（收到 done / error / approval）。界面据此决定能不能再发消息。 */
  settled: boolean;
  /** 等待人工审批的操作；不是 null 时界面必须挡住新的提问（后端也会 409）。 */
  pendingApproval: PendingApproval | null;
  /** 等待用户补充数据的中断（例如缺订单字段）；不是 null 时同样挡住新提问。 */
  pendingInterrupt: PendingInterrupt | null;
}

export const EMPTY_TURN: TurnState = {
  items: [],
  phase: null,
  phaseLabel: "",
  labels: {},
  visited: [],
  todos: [],
  sessionId: null,
  settled: false,
  pendingApproval: null,
  pendingInterrupt: null,
};

let counter = 0;

function nextId(prefix: string): string {
  counter += 1;
  return `${prefix}-${counter}`;
}

/** 测试里重置 id 计数，让断言稳定。 */
export function resetIds(): void {
  counter = 0;
}

/**
 * 从历史记录重建界面状态。
 *
 * 历史的两个来源用途不同：``messages`` 是下一次喂给模型的上下文（只有提问与最终回答），
 * ``toolCalls`` 是给人看的工具卡片。所以这里只还原界面，不把卡片塞回对话上下文。
 * 卡片排在答案前——那就是用户当时读到的顺序。
 * 内容为空但有卡片的条目（审批中断时存下的）只画卡片，不画空气泡。
 */
export function fromHistory(session: {
  id: string;
  messages: readonly {
    role: "user" | "assistant";
    content: string;
    toolCalls?: readonly { name: string; status: "running" | "ok" | "failed"; preview?: string }[];
  }[];
}): TurnState {
  const items: TurnItem[] = [];
  for (const message of session.messages) {
    for (const call of message.toolCalls ?? []) {
      items.push({
        kind: "tool",
        id: nextId("tool"),
        name: call.name,
        status: call.status === "failed" ? "failed" : "ok",
        preview: call.preview ?? "",
      });
    }
    if (!message.content) continue;
    items.push(
      message.role === "user"
        ? { kind: "user", id: nextId("user"), text: message.content }
        : { kind: "assistant", id: nextId("assistant"), text: message.content, streaming: false },
    );
  }
  return { ...EMPTY_TURN, items, sessionId: session.id, settled: true };
}

/** 提交补充数据：本地动作，清掉卡片，随后由调用方接上后续事件流。 */
export function resolveInterrupt(state: TurnState): TurnState {
  if (!state.pendingInterrupt) return state;
  return { ...state, pendingInterrupt: null, settled: false };
}

/** 提交审批结论：本地动作，清掉卡片并留一条记录，随后由调用方接上后续事件流。 */
export function resolveApproval(state: TurnState, decision: "approve" | "reject"): TurnState {
  const pending = state.pendingApproval;
  if (!pending) return state;
  const verb = decision === "approve" ? "已批准" : "已拒绝";
  return {
    ...state,
    items: [...state.items, note(`${verb}：${pending.tool}`)],
    pendingApproval: null,
    settled: false,
  };
}

/**
 * 表单提交后把这张卡片「用掉」：清掉预览内容，界面就不再渲染那张表单。
 *
 * 不删掉卡片本身——用户需要看到「我刚才填的是什么、提交到了哪一步」。
 */
export function consumeTool(state: TurnState, id: string): TurnState {
  return {
    ...state,
    items: state.items.map((item) =>
      item.kind === "tool" && item.id === id
        ? { ...item, preview: "", result: undefined, truncated: false }
        : item,
    ),
  };
}

/** 用户发问：这是界面本地动作，不是后端事件，所以单独一个入口。 */
export function addUser(state: TurnState, text: string): TurnState {
  return {
    ...state,
    items: [...state.items, { kind: "user", id: nextId("user"), text }],
    // 新一轮开始：阶段清空，进度条重新从「规划」点亮
    phase: null,
    phaseLabel: "",
    labels: {},
    visited: [],
    settled: false,
  };
}

export function reduce(state: TurnState, event: ChatEvent): TurnState {
  switch (event.type) {
    case "start":
      // 不在这里建气泡：模型可能先调工具，答案要到工具卡片之后再说。
      // 空气泡挂在上面，看起来就像「回答在工具之前」。
      return { ...state, sessionId: event.sessionId || state.sessionId };

    case "token": {
      if (!event.text) return state;
      const source = event.source ?? "main";
      if (source !== "main") {
        // 子 Agent 的输出单独一块：拼进主回答，用户看到的就是一段答非所问
        const items = [...state.items];
        const last = items[items.length - 1];
        if (last?.kind === "subagent" && last.source === source) {
          items[items.length - 1] = { ...last, text: last.text + event.text };
        } else {
          items.push({ kind: "subagent", id: nextId("subagent"), source, text: event.text });
        }
        return { ...state, items };
      }
      const items = [...state.items];
      const index = lastItem(items);
      const last = index >= 0 ? items[index] : undefined;
      if (last?.kind === "assistant" && last.streaming) {
        items[index] = { ...last, text: last.text + event.text };
      } else {
        items.push(assistant(event.text, true));
      }
      return { ...state, items };
    }

    case "tool_start":
      return {
        ...state,
        items: [
          ...state.items,
          {
            kind: "tool",
            id: nextId("tool"),
            name: event.name,
            status: "running",
            preview: "",
            args: compact(event.args),
          },
        ],
      };

    case "tool_args": {
      // 参数迟于 tool_start 到达，也可能分几次到：每次整份覆盖，摘要行跟着变
      const items = [...state.items];
      const index = lastRunningTool(items, event.name);
      if (index < 0) return state;
      items[index] = { ...(items[index] as ToolItem), args: compact(event.args) };
      return { ...state, items };
    }

    case "tool_result": {
      // 正文先到、tool_end 后到：先存在卡片上，等 tool_end 落地时一起用
      const items = [...state.items];
      const index = lastRunningTool(items, event.name);
      if (index < 0) return state;
      items[index] = {
        ...(items[index] as ToolItem),
        result: event.content,
        truncated: event.truncated,
      };
      return { ...state, items };
    }

    case "tool_end": {
      const items = [...state.items];
      const index = lastRunningTool(items, event.name);
      const truncated = event.truncated === true;
      if (index < 0) {
        items.push({
          kind: "tool",
          id: nextId("tool"),
          name: event.name,
          status: event.ok ? "ok" : "failed",
          preview: event.preview,
          truncated,
        });
      } else {
        items[index] = {
          ...(items[index] as ToolItem),
          status: event.ok ? "ok" : "failed",
          preview: event.preview,
          truncated: truncated || (items[index] as ToolItem).truncated === true,
        };
      }
      return { ...state, items };
    }

    case "phase":
      return {
        ...state,
        phase: event.phase,
        phaseLabel: event.label,
        labels: { ...state.labels, [event.phase]: event.label },
        visited: state.visited.includes(event.phase)
          ? state.visited
          : [...state.visited, event.phase],
      };

    case "todo_update":
      return { ...state, todos: parseTodos(event.todos) };

    case "review":
      switch (event.verdict) {
        case "satisfied":
          return { ...state, items: [...state.items, note(reviewNote(`评审通过：${event.reason}`, event.criteria))] };
        case "failed":
        case "max_iterations_reached":
          // 终态：答案就是这样，但后端不会再重试了。不说「通过」，也不清掉这一版。
          return { ...state, items: [...state.items, note(reviewNote(`评审未通过：${event.reason}`, event.criteria))] };
        case "grader_error":
          // 评审自己没结论（超时/报错）：后端放行，界面也放行，不拿这个打扰用户
          return { ...state, items: [...state.items, note("评审未给出结论，已放行")] };
        case "needs_revision":
          // 打回：丢掉这一版草稿，说明在前、新答案在后，读起来才顺
          return {
            ...state,
            items: [
              ...dropStreamingAssistant(state.items),
              note(reviewNote(`第 ${event.attempt} 次评审打回：${event.reason}`, event.criteria)),
            ],
          };
        default:
          // 后端加了新判定而前端还不认识：不猜，不动界面
          return state;
      }

    case "approval":
      return {
        ...state,
        items: [...state.items, note(`等待审批：${event.reason}`)],
        pendingApproval: {
          approvalId: event.approvalId,
          tool: event.tool,
          reason: event.reason,
          args: event.args,
        },
        settled: true,
      };

    case "interrupt":
      // 不另写一条说明：卡片本身就把缺什么说清楚了，再说一遍只是噪音
      return {
        ...state,
        pendingInterrupt: {
          approvalId: event.approvalId,
          kind: event.kind,
          message: event.message,
          problems: event.problems,
          missingFields: event.missingFields,
          draft: event.draft,
        },
        settled: true,
      };

    case "done": {
      const items = [...state.items];
      const index = lastAssistantIndex(items);
      const finalized: TurnItem = {
        kind: "assistant",
        id: index >= 0 ? items[index]!.id : nextId("assistant"),
        text: event.answer,
        streaming: false,
      };
      if (index < 0) items.push(finalized);
      else items[index] = finalized;
      return { ...state, items, sessionId: event.sessionId || state.sessionId, settled: true };
    }

    case "error":
      return {
        ...state,
        items: [
          ...closeAssistant(state.items),
          { kind: "error", id: nextId("error"), message: event.message, hint: event.hint },
        ],
        settled: true,
      };

    default:
      return state;
  }
}

type AssistantItem = Extract<TurnItem, { kind: "assistant" }>;
type ToolItem = Extract<TurnItem, { kind: "tool" }>;

function assistant(text: string, streaming: boolean): AssistantItem {
  return { kind: "assistant", id: nextId("assistant"), text, streaming };
}

function note(text: string): TurnItem {
  return { kind: "note", id: nextId("note"), text };
}

/** 评审说明补上「按什么标准判的」。没拿到逐条结果就只给结论，不编命中数。 */
function reviewNote(text: string, criteria: readonly ReviewCriterion[] = []): string {
  if (criteria.length === 0) return text;
  const missed = criteria.filter((item) => !item.satisfied).map((item) => item.text);
  const hit = `${criteria.length - missed.length}/${criteria.length}`;
  return `${text}（命中 ${hit}${missed.length ? `；未满足：${missed.join("、")}` : ""}）`;
}

function lastItem(items: TurnItem[]): number {
  return items.length - 1;
}

function lastAssistantIndex(items: TurnItem[]): number {
  for (let index = items.length - 1; index >= 0; index -= 1) {
    if (items[index]?.kind === "assistant") return index;
  }
  return -1;
}

function lastRunningTool(items: TurnItem[], name: string): number {
  for (let index = items.length - 1; index >= 0; index -= 1) {
    const item = items[index];
    if (item?.kind === "tool" && item.name === name && item.status === "running") return index;
  }
  return -1;
}

/**
 * 参数拍成一维字符串（紧凑 JSON）。
 *
 * ``tool_start`` 来时参数往往还是空对象（模型还在攒），所以长度 <= 2 的
 * ``{}`` / 双引号空串当「没拿到」——留着只会让摘要行显示一个没意义的括号。
 */
function compact(args: unknown): string | undefined {
  if (args === null || args === undefined) return undefined;
  try {
    const json = JSON.stringify(args);
    if (!json || json.length <= 2) return undefined;
    return json;
  } catch {
    return undefined;
  }
}

/**
 * 打回时丢掉**还没定稿**的 assistant 气泡。
 *
 * 留着它清空内容也能跑，但用户会看到「空气泡 → 说明 → 新答案」，中间那个空壳纯属噪音。
 * 换成一整块新气泡，视觉上就是「这一版作废，重新给一版」。
 */
function dropStreamingAssistant(items: TurnItem[]): TurnItem[] {
  return items.filter((item) => !(item.kind === "assistant" && item.streaming));
}

/** 流结束（出错）时把所有气泡的 streaming 关掉，避免界面一直显示「正在输入」。 */
function closeAssistant(items: TurnItem[]): TurnItem[] {
  return items.map((item) => (item.kind === "assistant" ? { ...item, streaming: false } : item));
}
