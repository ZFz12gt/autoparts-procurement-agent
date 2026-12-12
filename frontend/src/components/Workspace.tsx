"use client";

/**
 * 工作台：左侧历史、右侧对话。
 *
 * 会话的「真身」在后端（内存实现有上限），这里只持有两样东西：列表摘要、当前会话 ID。
 * 切换会话用 `key` 让 ChatPanel 整体重挂载——会话之间不共享任何界面状态，
 * 想靠 diff 精确清理上一轮的阶段/审批卡，迟早会漏一个。
 */

import { useCallback, useEffect, useState } from "react";

import ChatPanel from "@/components/ChatPanel";
import Sidebar from "@/components/Sidebar";
import {
  deleteSession,
  getSession,
  listSessions,
  type SessionMessage,
  type SessionSummary,
} from "@/lib/history";

export default function Workspace() {
  const [sessions, setSessions] = useState<SessionSummary[]>([]);
  const [currentId, setCurrentId] = useState<string | null>(null);
  // 自增的重挂载计数器：新会话第一轮之后 currentId 依然是 null，
  // 只靠 key={currentId ?? "new"} 点「新对话」时 key 和 props 都没变，组件不会重挂载
  const [epoch, setEpoch] = useState(0);
  const [messages, setMessages] = useState<SessionMessage[]>([]);
  const [error, setError] = useState<string | null>(null);

  const refresh = useCallback(async () => {
    try {
      setSessions(await listSessions());
      setError(null);
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "历史加载失败");
    }
  }, []);

  useEffect(() => {
    void refresh();
  }, [refresh]);

  async function open(id: string) {
    try {
      const detail = await getSession(id);
      setCurrentId(detail.id);
      setMessages(detail.messages);
      setError(null);
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "会话打开失败");
      void refresh();
    }
  }

  async function remove(id: string) {
    try {
      await deleteSession(id);
      if (id === currentId) startNew();
      await refresh();
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "删除失败");
    }
  }

  function startNew() {
    setCurrentId(null);
    setMessages([]);
    setEpoch((current) => current + 1);
  }

  return (
    <div className="workspace">
      <Sidebar
        sessions={sessions}
        currentId={currentId}
        error={error}
        onOpen={(id) => void open(id)}
        onNew={startNew}
        onDelete={(id) => void remove(id)}
        onRefresh={() => void refresh()}
      />
      <ChatPanel
        // 切换会话（或开新对话）= 换一个组件实例：上一轮的阶段、审批卡、草稿气泡都不跟过去。
        // epoch 在 startNew 时自增，否则「新对话」时 key 不变，旧消息会留在界面上
        key={`${epoch}:${currentId ?? "new"}`}
        initialSessionId={currentId}
        initialMessages={messages}
        onTurnEnd={() => void refresh()}
      />
    </div>
  );
}
