"use client";

/**
 * 历史侧边栏：搜索、切换、删除。
 *
 * 会话列表由父组件持有（它同时负责「当前会话」），侧边栏只管展示与回调。
 * 删除用原生 confirm：这里没有撤销能力，多一步确认比撤销按钮更实在。
 */

import { useMemo, useState } from "react";

import { filterSessions, type SessionSummary } from "@/lib/history";

export default function Sidebar({
  sessions,
  currentId,
  error,
  onOpen,
  onNew,
  onDelete,
  onRefresh,
}: {
  sessions: SessionSummary[];
  currentId: string | null;
  error: string | null;
  onOpen: (id: string) => void;
  onNew: () => void;
  onDelete: (id: string) => void;
  onRefresh: () => void;
}) {
  const [query, setQuery] = useState("");
  const visible = useMemo(() => filterSessions(sessions, query), [sessions, query]);

  return (
    <aside className="sidebar">
      <div className="sidebar-head">
        <strong>历史会话</strong>
        <button type="button" className="ghost small" onClick={onNew}>
          + 新对话
        </button>
      </div>

      <input
        className="search"
        type="search"
        value={query}
        onChange={(event) => setQuery(event.target.value)}
        placeholder="搜索标题…"
        aria-label="搜索会话"
      />

      {error ? <p className="sidebar-error">{error}</p> : null}

      <ul className="session-list">
        {visible.map((session) => (
          <li key={session.id} className={session.id === currentId ? "session current" : "session"}>
            <button type="button" className="session-main" onClick={() => onOpen(session.id)}>
              <span className="session-title">{session.title}</span>
              <span className="session-meta">
                {session.turnCount} 轮 · {shortTime(session.updatedAt)}
              </span>
            </button>
            <button
              type="button"
              className="session-delete"
              aria-label={`删除会话 ${session.title}`}
              onClick={() => {
                if (window.confirm(`删除「${session.title}」？删掉就找不回来了。`)) {
                  onDelete(session.id);
                }
              }}
            >
              ×
            </button>
          </li>
        ))}
      </ul>

      {visible.length === 0 ? (
        <p className="sidebar-empty">
          {sessions.length === 0 ? "还没有记录。问一句试试。" : "没有匹配的标题。"}
        </p>
      ) : null}

      <button type="button" className="ghost small refresh" onClick={onRefresh}>
        刷新列表
      </button>
    </aside>
  );
}

/** 后端给的是 ISO 时间：列表里只显示「日期 时:分」，读者不关心秒和时区后缀。
 *
 * 不带时区的串按 UTC 补 ``Z``：那边库里存的就是 UTC，而 ``new Date()`` 遇到无时区
 * 的串会当本地时间——23:30 的操作会显示成 15:30，正好差一个时区。
 */
function shortTime(value: string): string {
  const zoned = /(?:Z|[+-]\d{2}:?\d{2})$/.test(value) ? value : `${value}Z`;
  const date = new Date(zoned);
  if (Number.isNaN(date.getTime())) return value;
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${pad(date.getMonth() + 1)}-${pad(date.getDate())} ${pad(date.getHours())}:${pad(date.getMinutes())}`;
}
