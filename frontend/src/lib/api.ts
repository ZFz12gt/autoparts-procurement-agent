/**
 * 后端接口调用。
 *
 * 这一版是**整段读取**：等流结束，把整段文本按空行切成帧，再一次性交给界面。
 * 它存在的意义是先验证契约（事件名、字段名、错误帧形状）对不对——契约错了，
 * 边收边渲染只会让人以为「渲染坏了」。下一提交换成增量解析（lib/sse.ts）。
 */

import { toChatEvent, type ChatEvent, type RawFrame } from "./types";

export const API_BASE =
  process.env.NEXT_PUBLIC_API_BASE_URL?.replace(/\/+$/, "") ?? "http://127.0.0.1:8000";

/** 解析一帧：`event: token\ndata: {...}`。认不出就返回 null，不抛错。 */
export function parseFrame(block: string): RawFrame | null {
  let event: string | null = null;
  const data: string[] = [];

  for (const line of block.split("\n")) {
    if (line.startsWith("event:")) {
      event = line.slice("event:".length).trim();
    } else if (line.startsWith("data:")) {
      data.push(line.slice("data:".length).trim());
    }
    // 注释行（`:` 开头）与空行忽略：SSE 允许心跳注释，它们不是错误
  }

  if (!event || data.length === 0) return null;

  try {
    const parsed: unknown = JSON.parse(data.join("\n"));
    if (typeof parsed !== "object" || parsed === null || Array.isArray(parsed)) return null;
    return { event, data: parsed as Record<string, unknown> };
  } catch {
    return null;
  }
}

/** 把整段 SSE 文本拆成事件列表。 */
export function parseAll(text: string): ChatEvent[] {
  const events: ChatEvent[] = [];
  for (const block of text.split("\n\n")) {
    const frame = parseFrame(block);
    if (!frame) continue;
    const event = toChatEvent(frame);
    if (event) events.push(event);
  }
  return events;
}

/** 发一条消息，拿到整段事件。网络/协议错误也变成一条 error 事件，调用方只需处理列表。 */
export async function collect(
  message: string,
  sessionId?: string | null,
): Promise<ChatEvent[]> {
  try {
    const response = await fetch(`${API_BASE}/api/chat`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ message, session_id: sessionId ?? null }),
    });

    if (!response.ok) {
      // 流还没开始就失败（参数错、会话不存在）：后端会回结构化 JSON，不是 SSE
      const payload: unknown = await response.json().catch(() => null);
      return [httpError(response.status, payload)];
    }
    return parseAll(await response.text());
  } catch (cause) {
    return [
      {
        type: "error",
        message: "无法连接后端",
        hint: `确认 ${API_BASE} 已经启动（uv run python -m autoparts.api）`,
        errorType: "system",
      },
    ];
  }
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

export function isTerminal(event: ChatEvent): boolean {
  return event.type === "done" || event.type === "error" || event.type === "approval";
}
