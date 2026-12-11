/**
 * 历史会话：列表、详情、删除、搜索。
 *
 * 列表只拿摘要（后端刻意不带消息）：一屏几十条会话各自带上全部消息，响应能到几 MB，
 * 而列表只需要标题和轮数。详情按需再取。
 */

import { API_BASE } from "./api";

export interface SessionSummary {
  id: string;
  title: string;
  turnCount: number;
  updatedAt: string;
}

export interface SessionMessage {
  role: "user" | "assistant";
  content: string;
  /** 历史里的工具卡片（后端的 display_messages）。旧会话没有，当空数组。 */
  toolCalls?: SessionToolCall[];
}

/** 一张历史工具卡片：只要画卡片需要的字段，参数全文不进界面。 */
export interface SessionToolCall {
  name: string;
  status: "running" | "ok" | "failed";
  preview?: string;
}

export interface SessionDetail {
  id: string;
  title: string;
  messages: SessionMessage[];
}

interface SummaryWire {
  id: string;
  title: string;
  turn_count: number;
  updated_at: string;
}

interface MessageWire {
  role: string;
  content: string;
  tool_calls?: { name: string; status?: string; preview?: string }[];
}

interface DetailWire extends SummaryWire {
  messages: MessageWire[];
}

function messageOf(wire: MessageWire): SessionMessage {
  const calls = Array.isArray(wire.tool_calls) ? wire.tool_calls : [];
  return {
    role: wire.role === "assistant" ? "assistant" : "user",
    content: typeof wire.content === "string" ? wire.content : "",
    toolCalls: calls
      .filter((call) => call && typeof call.name === "string")
      .map((call) => ({
        name: call.name,
        // 历史里还在 running = 那一轮没跑完，当失败画，不要留一个永远转圈的卡片
        status: call.status === "failed" || call.status === "running" ? "failed" : "ok",
        preview: typeof call.preview === "string" ? call.preview : undefined,
      })),
  };
}

function summaryOf(wire: SummaryWire): SessionSummary {
  return {
    id: wire.id,
    title: wire.title || "未命名会话",
    turnCount: wire.turn_count,
    updatedAt: wire.updated_at,
  };
}

export async function listSessions(limit = 50): Promise<SessionSummary[]> {
  const response = await fetch(`${API_BASE}/api/sessions?limit=${limit}`);
  if (!response.ok) throw new Error(`列表加载失败（HTTP ${response.status}）`);
  const payload = (await response.json()) as { records?: SummaryWire[] };
  return (payload.records ?? []).map(summaryOf);
}

export async function getSession(id: string): Promise<SessionDetail> {
  const response = await fetch(`${API_BASE}/api/sessions/${encodeURIComponent(id)}`);
  if (!response.ok) throw new Error(`会话加载失败（HTTP ${response.status}）`);
  const payload = (await response.json()) as DetailWire;
  return {
    id: payload.id,
    title: payload.title || "未命名会话",
    messages: (payload.messages ?? []).map(messageOf),
  };
}

export async function deleteSession(id: string): Promise<void> {
  const response = await fetch(`${API_BASE}/api/sessions/${encodeURIComponent(id)}`, {
    method: "DELETE",
  });
  if (!response.ok) throw new Error(`删除失败（HTTP ${response.status}）`);
}

/**
 * 本地过滤。
 *
 * 会话数量有上限（内存实现是 200 条），本地过滤足够快；走服务端搜索要多一个端点、
 * 多一次往返，还得处理「搜索时列表在变」的竞态。真到了几千条再换。
 */
export function filterSessions(sessions: SessionSummary[], query: string): SessionSummary[] {
  const needle = query.trim().toLowerCase();
  if (!needle) return sessions;
  return sessions.filter((session) => session.title.toLowerCase().includes(needle));
}
