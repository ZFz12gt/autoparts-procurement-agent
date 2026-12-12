"use client";

/**
 * 对话面板：边收边渲染。
 *
 * 界面状态全在 `lib/turn.ts` 的归约函数里（那份文件是可测的），这里只负责画和发请求。
 * 这是刻意的分工：界面里最容易错的判断是「什么时候清空、什么时候覆盖」，
 * 把它放进纯函数，就能用单测钉住，而不是靠人眼在真实点击里发现。
 */

import { useEffect, useState } from "react";

import Chart from "@/components/Chart";
import { ApprovalCard, InterruptCard, MissingForm } from "@/components/HumanInTheLoop";
import Markdown from "@/components/Markdown";
import PhaseBar from "@/components/PhaseBar";
import {
  getPendingEvent,
  resumeInterrupt,
  streamChat,
  submitApproval,
  type ApprovalDecision,
} from "@/lib/api";
import { parseArtifact } from "@/lib/artifact";
import { parseChart } from "@/lib/chart";
import { parseForm } from "@/lib/form";
import ArtifactCard from "./ArtifactCard";
import TodoPanel from "./TodoPanel";
import type { SessionMessage } from "@/lib/history";
import {
  addUser,
  consumeTool,
  EMPTY_TURN,
  fromHistory,
  reduce,
  resolveApproval,
  resolveInterrupt,
  type TurnItem,
  type TurnState,
} from "@/lib/turn";

const HINTS = ["哪些件低于安全库存？", "曼牌和博世的机油滤清器价格差多少？", "这个月采购总额是多少？"];

export default function ChatPanel({
  initialSessionId = null,
  initialMessages = [],
  onTurnEnd,
}: {
  initialSessionId?: string | null;
  initialMessages?: readonly SessionMessage[];
  onTurnEnd?: () => void;
} = {}) {
  const [state, setState] = useState<TurnState>(() =>
    initialMessages.length > 0 && initialSessionId
      ? fromHistory({ id: initialSessionId, messages: initialMessages })
      : { ...EMPTY_TURN, sessionId: initialSessionId },
  );
  const [draft, setDraft] = useState("");
  const [busy, setBusy] = useState(false);

  // 刷新页面后恢复「有一张卡在等我」：流已经断了，只能事后问一次后端。
  // 不恢复的话卡凭空消失，而会话实际上还在等，下一条消息直接被 400 挡住。
  useEffect(() => {
    if (!initialSessionId) return;
    let alive = true;
    void getPendingEvent(initialSessionId).then((event) => {
      if (alive && event) setState((current) => reduce(current, event));
    });
    return () => {
      alive = false;
    };
  }, [initialSessionId]);

  async function send(picked?: string) {
    const message = (picked ?? draft).trim();
    if (!message || busy || state.pendingApproval || state.pendingInterrupt) return;

    setDraft("");
    setBusy(true);
    setState((current) => addUser(current, message));
    await streamChat(message, dispatchEvent, { sessionId: state.sessionId });
    setBusy(false);
    onTurnEnd?.();
  }

  function dispatchEvent(event: Parameters<typeof reduce>[1]) {
    setState((current) => reduce(current, event));
  }

  async function decide(decision: ApprovalDecision) {
    const pending = state.pendingApproval;
    if (!pending || !state.sessionId || busy) return;

    setBusy(true);
    setState((current) => resolveApproval(current, decision));
    await submitApproval(state.sessionId, pending.approvalId, decision, dispatchEvent);
    setBusy(false);
    onTurnEnd?.();
  }

  async function submitInterrupt(data: Record<string, unknown>) {
    const pending = state.pendingInterrupt;
    if (!pending || !state.sessionId || busy) return;

    setBusy(true);
    setState((current) => resolveInterrupt(current));
    await resumeInterrupt(state.sessionId, pending.approvalId, data, dispatchEvent);
    setBusy(false);
    onTurnEnd?.();
  }

  return (
    <section className="panel">
      <PhaseBar visited={state.visited} current={state.phase} labels={state.labels} />
      <TodoPanel todos={state.todos} />
      <div className="messages">
        {state.items.length === 0 ? <Welcome onPick={(hint) => void send(hint)} /> : null}
        {state.items.map((item) => {
          // 表单/图表从 tool_result 的正文里解析：600 字符的预览会把 JSON 截在中间。
          // 后端标了 truncated 就不要再试着解析——半截 JSON 只会渲染出一段坏 JSON。
          const source =
            item.kind === "tool" && item.status === "ok" && !item.truncated
              ? item.result || item.preview
              : "";
          const form = source ? parseForm(source) : null;
          const chart = source && !form ? parseChart(source) : null;
          const artifact = source && !form && !chart ? parseArtifact(source) : null;
          if (artifact) {
            return (
              <ArtifactCard
                key={item.id}
                artifact={artifact}
                title={artifact.title ?? undefined}
              />
            );
          }
          if (chart) return <Chart key={item.id} spec={chart} />;
          if (form) {
            return (
              <MissingForm
                key={item.id}
                spec={form}
                disabled={busy}
                onSubmit={(text) => {
                  setState((current) => consumeTool(current, item.id));
                  void send(text);
                }}
              />
            );
          }
          return <Item key={item.id} item={item} />;
        })}
        {state.pendingApproval ? (
          <ApprovalCard pending={state.pendingApproval} disabled={busy} onDecide={(d) => void decide(d)} />
        ) : null}
        {state.pendingInterrupt ? (
          <InterruptCard
            pending={state.pendingInterrupt}
            disabled={busy}
            onSubmit={(data) => void submitInterrupt(data)}
          />
        ) : null}
        {busy ? (
          <div className="status" role="status">
            {state.phaseLabel || "正在处理"}…
          </div>
        ) : null}
      </div>

      <div className="composer">
        <textarea
          value={draft}
          onChange={(event) => setDraft(event.target.value)}
          onKeyDown={(event) => {
            // Enter 发送、Shift+Enter 换行：聊天框的默认期待，别让用户去猜
            if (event.key === "Enter" && !event.shiftKey) {
              event.preventDefault();
              void send();
            }
          }}
          placeholder="例如：哪些件低于安全库存？"
          rows={2}
          aria-label="输入问题"
        />
        <button
          type="button"
          onClick={() => void send()}
          disabled={busy || !draft.trim() || state.pendingApproval !== null || state.pendingInterrupt !== null}
        >
          发送
        </button>
      </div>
    </section>
  );
}

function Welcome({ onPick }: { onPick: (hint: string) => void }) {
  return (
    <div className="welcome">
      <p>你好，我可以查零部件、供应商和库存，也可以建采购单。写操作会先等你审批。</p>
      <div className="hints">
        {HINTS.map((hint) => (
          <button key={hint} type="button" className="hint" onClick={() => onPick(hint)}>
            {hint}
          </button>
        ))}
      </div>
    </div>
  );
}

function Item({ item }: { item: TurnItem }) {
  switch (item.kind) {
    case "user":
      return <div className="bubble user">{item.text}</div>;
    case "assistant":
      return (
        <div className="bubble assistant">
          <Markdown text={item.text} />
          {item.streaming ? <span className="caret" aria-hidden /> : null}
        </div>
      );
    case "subagent":
      // 子 Agent 的流式文本单独一块，默认收起：用户关心的是主 Agent 的结论
      return (
        <details className="tool subagent">
          <summary>
            <span className="tool-name">委派中…</span>
            <span className="tool-status">{item.source}</span>
          </summary>
          <Markdown text={item.text} />
        </details>
      );
    case "tool":
      return <ToolCard item={item} />;
    case "note":
      return <div className="note">{item.text}</div>;
    case "error":
      return (
        <div className="bubble assistant error">
          {item.message}
          {item.hint ? <span className="hint-line">{item.hint}</span> : null}
        </div>
      );
  }
}

function ToolCard({ item }: { item: Extract<TurnItem, { kind: "tool" }> }) {
  const label = item.status === "running" ? "调用中" : item.status === "ok" ? "成功" : "失败";
  const brief = briefOf(item.args);
  return (
    <details className={`tool ${item.status}`}>
      <summary>
        <span className={`dot ${item.status}`} aria-hidden />
        <span className="tool-name">{item.name}</span>
        {/* 摘要行就说清「拿什么调的」：不然一排工具名等于没显示 */}
        {brief ? <span className="tool-brief">{brief}</span> : null}
        <span className="tool-status">{label}</span>
      </summary>
      {item.args ? (
        <>
          <div className="tool-section">参数</div>
          <pre>{pretty(item.args)}</pre>
        </>
      ) : null}
      <div className="tool-section">返回</div>
      <pre>{pretty(item.preview)}</pre>
    </details>
  );
}

/** 摘要里的参数：长的截断，密钥类字段不展示（后端已脱敏，这里只防手滑）。 */
function briefOf(args?: string): string {
  if (!args) return "";
  const text = args.length > 120 ? `${args.slice(0, 120)}…` : args;
  return text.replace(/"content":"[^"]{40,}"/g, '"content":"…"');
}

/** 工具返回是紧凑 JSON（后端为省 token 压成一行）：展示时缩进一下更好读。 */
function pretty(preview: string): string {
  try {
    return JSON.stringify(JSON.parse(preview), null, 2);
  } catch {
    return preview;
  }
}
