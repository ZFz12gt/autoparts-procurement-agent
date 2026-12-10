"use client";

/**
 * 最小对话面板：一个输入框、一串气泡、一个「发送」。
 *
 * 刻意只做这些：先把「浏览器能不能跟后端说上话」跑通。流式逐字、工具卡片、阶段进度条
 * 都要求这层先稳定——否则界面出问题时你分不清是 SSE 解析错了还是布局错了。
 *
 * 状态只有三样：消息列表、会话 ID、是否在等回复。会话 ID 由后端在 start 事件里给，
 * 前端不自己生成——续聊对不对，取决于「前后端认的是同一个 ID」。
 */

import { useState } from "react";

import { collect } from "@/lib/api";
import type { ChatEvent } from "@/lib/types";

interface Bubble {
  role: "user" | "assistant";
  text: string;
  error?: boolean;
}

const WELCOME: Bubble = {
  role: "assistant",
  text: "你好，我可以查零部件、供应商和库存，也可以建采购单。写操作会先等你审批。",
};

export default function ChatPanel() {
  const [bubbles, setBubbles] = useState<Bubble[]>([WELCOME]);
  const [draft, setDraft] = useState("");
  const [sessionId, setSessionId] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  async function send() {
    const message = draft.trim();
    if (!message || busy) return;

    setDraft("");
    setBusy(true);
    setBubbles((current) => [...current, { role: "user", text: message }]);

    const events = await collect(message, sessionId);
    const nextSessionId = pickSessionId(events) ?? sessionId;
    if (nextSessionId) setSessionId(nextSessionId);
    setBubbles((current) => [...current, resultBubble(events)]);
    setBusy(false);
  }

  function onKeyDown(event: React.KeyboardEvent<HTMLTextAreaElement>) {
    // Enter 发送、Shift+Enter 换行：聊天框的默认期待，别让用户去猜
    if (event.key === "Enter" && !event.shiftKey) {
      event.preventDefault();
      void send();
    }
  }

  return (
    <section className="panel">
      <div className="messages">
        {bubbles.map((bubble, index) => (
          <div key={index} className={`bubble ${bubble.role}${bubble.error ? " error" : ""}`}>
            {bubble.text}
          </div>
        ))}
        {busy ? <div className="bubble assistant busy">正在处理…</div> : null}
      </div>

      <div className="composer">
        <textarea
          value={draft}
          onChange={(event) => setDraft(event.target.value)}
          onKeyDown={onKeyDown}
          placeholder="例如：哪些件低于安全库存？"
          rows={2}
          aria-label="输入问题"
        />
        <button type="button" onClick={() => void send()} disabled={busy || !draft.trim()}>
          发送
        </button>
      </div>
    </section>
  );
}

function pickSessionId(events: ChatEvent[]): string | null {
  for (const event of events) {
    if (event.type === "start" || event.type === "done") return event.sessionId;
  }
  return null;
}

function resultBubble(events: ChatEvent[]): Bubble {
  const failure = events.find((event) => event.type === "error");
  if (failure && failure.type === "error") {
    return { role: "assistant", text: `${failure.message}${failure.hint ? `（${failure.hint}）` : ""}`, error: true };
  }

  const done = events.find((event) => event.type === "done");
  if (done && done.type === "done") return { role: "assistant", text: done.answer };

  const approval = events.find((event) => event.type === "approval");
  if (approval && approval.type === "approval") {
    // 审批卡在「审批卡与补全表单」那一版做；现在至少把「为什么停下来」说清楚
    return {
      role: "assistant",
      text: `需要你确认：${approval.reason}（审批交互待接入）`,
    };
  }

  return { role: "assistant", text: "这一轮没有收到回答。", error: true };
}
