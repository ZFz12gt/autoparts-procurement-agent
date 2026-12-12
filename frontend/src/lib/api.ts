/**
 * 后端接口调用。
 *
 * 流式对话必须**边收边渲染**：等整段返回再显示，用户会盯着一个转圈的界面好几秒，
 * 那和普通 HTTP 请求没有区别，白搭了 SSE。所以这里用 readFrames 逐帧回调。
 */

import { readFrames, SseDecoder } from "./sse";
import { toChatEvent, type ChatEvent, type RawFrame } from "./types";

export const API_BASE =
  process.env.NEXT_PUBLIC_API_BASE_URL?.replace(/\/+$/, "") ?? "http://127.0.0.1:8000";

/** 把整段 SSE 文本解析成事件（调试与测试用；界面走 streamChat）。 */
export function parseAll(text: string): ChatEvent[] {
  const decoder = new SseDecoder();
  const events: ChatEvent[] = [];
  for (const frame of [...decoder.push(text), ...decoder.flush()]) {
    const event = toChatEvent(frame);
    if (event) events.push(event);
  }
  return events;
}

export interface StreamOptions {
  sessionId?: string | null;
  signal?: AbortSignal;
}

/**
 * 发一条消息，逐帧回调。
 *
 * 网络层失败也变成一条 error 事件：调用方只处理「事件流」，不用同时操心异常和事件两条路径。
 */
export async function streamChat(
  message: string,
  onEvent: (event: ChatEvent) => void,
  options: StreamOptions = {},
): Promise<void> {
  let response: Response;
  try {
    response = await fetch(`${API_BASE}/api/chat`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ message, session_id: options.sessionId ?? null }),
      signal: options.signal,
    });
  } catch (cause) {
    if (isAbort(cause)) return; // 用户主动中断：不是错误，界面自己知道
    onEvent({
      type: "error",
      message: "无法连接后端",
      hint: `确认 ${API_BASE} 已经启动（uv run python -m autoparts.api）`,
      errorType: "system",
    });
    return;
  }

  await consume(response, onEvent);
}

export type ApprovalDecision = "approve" | "reject";

/**
 * 把补充数据交回中断点（补订单字段这类非审批中断）。
 *
 * ``approvalId`` 必须用最新那一帧里的：后端会校验，旧页面重复提交会被拒。
 */
export async function resumeInterrupt(
  sessionId: string,
  approvalId: string,
  data: Record<string, unknown>,
  onEvent: (event: ChatEvent) => void,
): Promise<void> {
  let response: Response;
  try {
    response = await fetch(`${API_BASE}/api/chat/resume`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ session_id: sessionId, approval_id: approvalId, data }),
    });
  } catch {
    onEvent({
      type: "error",
      message: "无法连接后端",
      hint: `确认 ${API_BASE} 已经启动`,
      errorType: "system",
    });
    return;
  }

  await consume(response, onEvent);
}

interface TurnStateWire {
  sessionId?: string;
  interrupted?: boolean;
  pending?: Record<string, unknown> | null;
}

/**
 * 读「这个会话是不是停在中断上」。
 *
 * 刷新页面后流已经断了，只能事后问一次：否则审批卡/补字段卡会凭空消失，
 * 而会话实际上还在等，下一条消息直接被 400 挡住。
 *
 * 返回一帧与当时实时收到的一样的 approval / interrupt 事件，直接交给 reduce。
 */
export async function getPendingEvent(sessionId: string): Promise<ChatEvent | null> {
  const response = await fetch(`${API_BASE}/api/chat/${encodeURIComponent(sessionId)}/state`);
  if (!response.ok) return null;
  const payload = (await response.json()) as TurnStateWire;
  const pending = payload.interrupted ? payload.pending : null;
  if (!pending) return null;
  // 审批与补字段在事件名上就是两种卡片，恢复时也不能图省事统一成 interrupt
  return toChatEvent({
    event: pending.kind === "approval" ? "approval" : "interrupt",
    data: pending,
  });
}

/**
 * 提交审批结论，继续同一回合。
 *
 * 恢复也是一条 SSE 流（工具执行 + 模型后续输出都在里面），所以走同一套解析。
 * approvalId 必须用最新那一帧里的：后端会校验，旧卡提交会被拒。
 */
export async function submitApproval(
  sessionId: string,
  approvalId: string,
  decision: ApprovalDecision,
  onEvent: (event: ChatEvent) => void,
): Promise<void> {
  let response: Response;
  try {
    response = await fetch(`${API_BASE}/api/chat/approval`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        session_id: sessionId,
        approval_id: approvalId,
        decision,
      }),
    });
  } catch {
    onEvent({
      type: "error",
      message: "无法连接后端",
      hint: `确认 ${API_BASE} 已经启动`,
      errorType: "system",
    });
    return;
  }

  await consume(response, onEvent);
}

async function consume(response: Response, onEvent: (event: ChatEvent) => void): Promise<void> {
  if (!response.ok) {
    // 流还没开始就失败（参数错、会话不存在）：后端会回结构化 JSON，不是 SSE
    onEvent(httpError(response.status, await readJson(response)));
    return;
  }

  try {
    await readFrames(response, (frame: RawFrame) => {
      const event = toChatEvent(frame);
      if (event) onEvent(event);
    });
  } catch (cause) {
    if (isAbort(cause)) return;
    onEvent({
      type: "error",
      message: "流式连接中断",
      hint: "可以重试一次；如果每次都中断，看一眼后端日志",
      errorType: "system",
    });
  }
}

/** 跑完一整轮，把事件收集起来。适合「不关心过程，只要结果」的调用方。 */
export async function collect(
  message: string,
  sessionId?: string | null,
  signal?: AbortSignal,
): Promise<ChatEvent[]> {
  const events: ChatEvent[] = [];
  await streamChat(message, (event) => events.push(event), { sessionId, signal });
  return events;
}

export function isTerminal(event: ChatEvent): boolean {
  // approval / interrupt 也是回合的临时终点：后面的帧要等用户动作才会来
  return (
    event.type === "done" ||
    event.type === "error" ||
    event.type === "approval" ||
    event.type === "interrupt"
  );
}

async function readJson(response: Response): Promise<unknown> {
  try {
    return await response.json();
  } catch {
    return null;
  }
}

function isAbort(cause: unknown): boolean {
  return cause instanceof DOMException && cause.name === "AbortError";
}

function httpError(status: number, payload: unknown): ChatEvent {
  const error =
    typeof payload === "object" && payload !== null && "error" in payload
      ? (payload as { error?: Record<string, unknown> }).error
      : undefined;
  return {
    type: "error",
    message: typeof error?.message === "string" ? error.message : `请求失败（HTTP ${status}）`,
    hint: typeof error?.hint === "string" ? error.hint : undefined,
    errorType: typeof error?.error_type === "string" ? error.error_type : "system",
  };
}
