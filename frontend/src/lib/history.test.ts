import { describe, expect, it } from "vitest";

import { filterSessions, type SessionSummary } from "./history";

const SESSIONS: SessionSummary[] = [
  { id: "a", title: "哪些件低于安全库存", turnCount: 2, updatedAt: "2026-06-01T10:00:00" },
  { id: "b", title: "曼牌机油滤清器价格", turnCount: 1, updatedAt: "2026-06-02T10:00:00" },
  { id: "c", title: "未命名会话", turnCount: 0, updatedAt: "2026-06-03T10:00:00" },
];

describe("filterSessions", () => {
  it("空查询返回全部", () => {
    expect(filterSessions(SESSIONS, "")).toHaveLength(3);
    expect(filterSessions(SESSIONS, "   ")).toHaveLength(3);
  });

  it("按标题片段匹配", () => {
    expect(filterSessions(SESSIONS, "库存").map((s) => s.id)).toEqual(["a"]);
  });

  it("忽略大小写（英文标题也用得上）", () => {
    const sessions = [{ ...SESSIONS[1]!, title: "MANN Filter" }];

    expect(filterSessions(sessions, "mann")).toHaveLength(1);
  });

  it("没匹配到就是空列表，不是全部", () => {
    expect(filterSessions(SESSIONS, "不锈钢")).toEqual([]);
  });

  it("不匹配会话 id（用户搜的是内容，不是内部标识）", () => {
    expect(filterSessions(SESSIONS, "a")).toEqual([]);
  });
});
