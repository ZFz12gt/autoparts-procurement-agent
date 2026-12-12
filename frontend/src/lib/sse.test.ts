import { describe, expect, it, vi } from "vitest";

import { collect, parseAll, streamChat } from "./api";
import { readFrames, SseDecoder } from "./sse";
import { toChatEvent } from "./types";

function frame(event: string, data: unknown): string {
  return `event: ${event}\ndata: ${JSON.stringify(data)}\n\n`;
}

describe("SseDecoder", () => {
  it("解析一帧完整事件", () => {
    const frames = new SseDecoder().push(frame("token", { text: "你好" }));

    expect(frames).toEqual([{ event: "token", data: { text: "你好" } }]);
  });

  it("一次推入多帧", () => {
    const frames = new SseDecoder().push(
      frame("token", { text: "a" }) + frame("token", { text: "b" }),
    );

    expect(frames.map((f) => f.data.text)).toEqual(["a", "b"]);
  });

  it("帧被切在 data 中间也能拼回来", () => {
    const decoder = new SseDecoder();

    expect(decoder.push("event: token\ndata: {\"te")).toEqual([]);
    expect(decoder.push("xt\":\"你好\"}\n\n")).toEqual([
      { event: "token", data: { text: "你好" } },
    ]);
  });

  it("分隔符本身被切开也能拼回来", () => {
    const decoder = new SseDecoder();
    const text = frame("token", { text: "x" });

    // 切在第一个 \n 与第二个 \n 之间
    const cut = text.indexOf("\n\n") + 1;
    expect(decoder.push(text.slice(0, cut))).toEqual([]);
    expect(decoder.push(text.slice(cut))).toHaveLength(1);
  });

  it("逐字符喂也能解析（最坏情况的切片）", () => {
    const decoder = new SseDecoder();
    const text = frame("done", { sessionId: "s1", answer: "好的", toolCalls: 2 });
    const frames = [...text].flatMap((char) => decoder.push(char));

    expect(frames).toHaveLength(1);
    expect(frames[0]?.data.answer).toBe("好的");
  });

  it("认 CRLF：反向代理经常改成 \\r\\n", () => {
    const text = 'event: token\r\ndata: {"text":"a"}\r\n\r\n';

    expect(new SseDecoder().push(text)).toEqual([{ event: "token", data: { text: "a" } }]);
  });

  it("CRLF 被切在 \\r 与 \\n 之间也不错位", () => {
    const decoder = new SseDecoder();

    expect(decoder.push('event: token\r\n')).toEqual([]);
    expect(decoder.push('data: {"text":"a"}\r\n\r')).toEqual([]);
    expect(decoder.push("\n")).toHaveLength(1);
  });

  it("忽略心跳注释行", () => {
    const frames = new SseDecoder().push(`: ping\n\n${frame("token", { text: "a" })}`);

    expect(frames).toHaveLength(1);
  });

  it("多行 data 按 SSE 规范合并", () => {
    const frames = new SseDecoder().push('event: token\ndata: {"text":\ndata: "a"}\n\n');

    expect(frames[0]?.data).toEqual({ text: "a" });
  });

  it("坏 JSON 不抛错，只丢这一帧", () => {
    const frames = new SseDecoder().push('event: token\ndata: {oops}\n\n' + frame("token", { text: "b" }));

    expect(frames).toHaveLength(1);
  });

  it("data 是数组时也丢掉（契约要求对象）", () => {
    expect(new SseDecoder().push('event: token\ndata: [1,2]\n\n')).toEqual([]);
  });

  it("没有 event 名的帧丢掉", () => {
    expect(new SseDecoder().push('data: {"text":"a"}\n\n')).toEqual([]);
  });

  it("flush 解析没有收尾空行的最后一帧", () => {
    const decoder = new SseDecoder();
    expect(decoder.push('event: done\ndata: {"answer":"x"}')).toEqual([]);

    expect(decoder.flush()).toEqual([{ event: "done", data: { answer: "x" } }]);
  });

  it("flush 之后 buffer 清空，不会重复吐帧", () => {
    const decoder = new SseDecoder();
    decoder.push(frame("token", { text: "a" }));
    decoder.flush();

    expect(decoder.flush()).toEqual([]);
  });
});

describe("readFrames", () => {
  function responseFrom(chunks: Uint8Array[]): Response {
    const stream = new ReadableStream<Uint8Array>({
      start(controller) {
        for (const chunk of chunks) controller.enqueue(chunk);
        controller.close();
      },
    });
    return new Response(stream);
  }

  it("按块增量回调，而不是等流结束", async () => {
    const encoder = new TextEncoder();
    const seen: string[] = [];
    const response = responseFrom([
      encoder.encode(frame("token", { text: "a" })),
      encoder.encode(frame("token", { text: "b" })),
    ]);

    await readFrames(response, (f) => seen.push(String(f.data.text)));

    expect(seen).toEqual(["a", "b"]);
  });

  it("多字节字符被切成两半也不乱码", async () => {
    const bytes = new TextEncoder().encode(frame("token", { text: "刹车片" }));
    // 切在第一个汉字的 UTF-8 三字节中间
    const cut = 20;
    const seen: string[] = [];

    await readFrames(responseFrom([bytes.slice(0, cut), bytes.slice(cut)]), (f) =>
      seen.push(String(f.data.text)),
    );

    expect(seen).toEqual(["刹车片"]);
  });

  it("没有 body 时退化为空解析，不抛错", async () => {
    const seen: unknown[] = [];
    await readFrames(new Response(null), (f) => seen.push(f));

    expect(seen).toEqual([]);
  });
});

describe("toChatEvent", () => {
  it("未知事件返回 null，而不是让整条流炸掉", () => {
    expect(toChatEvent({ event: "brand_new_thing", data: {} })).toBeNull();
  });

  it("未知阶段/判定也返回 null", () => {
    expect(toChatEvent({ event: "phase", data: { phase: "dreaming" } })).toBeNull();
    expect(toChatEvent({ event: "review", data: { verdict: "maybe" } })).toBeNull();
  });

  it("字段缺失时用安全默认值", () => {
    const event = toChatEvent({ event: "error", data: {} });

    expect(event).toEqual({
      type: "error",
      message: "未知错误",
      hint: undefined,
      errorType: undefined,
    });
  });

  it("审批帧带齐 approvalId 与工具信息", () => {
    const event = toChatEvent({
      event: "approval",
      data: { approvalId: "i1", tool: "order_create", arguments: { quantity: 5 }, reason: "创建订单" },
    });

    expect(event).toEqual({
      type: "approval",
      approvalId: "i1",
      tool: "order_create",
      args: { quantity: 5 },
      reason: "创建订单",
    });
  });

  it("评审帧的逐条标准只收形状正确的条目", () => {
    const event = toChatEvent({
      event: "review",
      data: {
        verdict: "satisfied",
        reason: "有据",
        attempt: 2,
        criteria: [
          { index: 1, text: "标准一", satisfied: true },
          { index: 2, satisfied: false },
          "垃圾",
        ],
      },
    });

    expect(event).toEqual({
      type: "review",
      verdict: "satisfied",
      reason: "有据",
      attempt: 2,
      criteria: [{ text: "标准一", satisfied: true }],
    });
  });
});

describe("streamChat / collect", () => {
  it("collect 收齐整轮事件", async () => {
    const body =
      frame("start", { sessionId: "s1" }) +
      frame("token", { text: "3 条" }) +
      frame("done", { sessionId: "s1", answer: "3 条", toolCalls: 0 });
    vi.stubGlobal("fetch", async () => new Response(body, { status: 200 }));

    const events = await collect("查库存");

    expect(events.map((e) => e.type)).toEqual(["start", "token", "done"]);
    vi.unstubAllGlobals();
  });

  it("非 2xx 变成一条 error 事件，带后端的 message 与 hint", async () => {
    vi.stubGlobal(
      "fetch",
      async () =>
        new Response(
          JSON.stringify({ error: { message: "会话不存在", hint: "重开一个", error_type: "business" } }),
          { status: 409, headers: { "Content-Type": "application/json" } },
        ),
    );

    const events = await collect("在吗", "nope");

    expect(events).toEqual([
      { type: "error", message: "会话不存在", hint: "重开一个", errorType: "business" },
    ]);
    vi.unstubAllGlobals();
  });

  it("连不上后端时给出可执行的 hint", async () => {
    vi.stubGlobal("fetch", async () => {
      throw new TypeError("Failed to fetch");
    });

    const events = await collect("在吗");

    expect(events[0]).toMatchObject({ type: "error", message: "无法连接后端" });
    vi.unstubAllGlobals();
  });

  it("用户中断（AbortError）不产生错误事件", async () => {
    vi.stubGlobal("fetch", async () => {
      throw new DOMException("aborted", "AbortError");
    });
    const seen: string[] = [];

    await streamChat("在吗", (event) => seen.push(event.type));

    expect(seen).toEqual([]);
    vi.unstubAllGlobals();
  });

  it("请求体带上 session_id 以续聊", async () => {
    const bodies: unknown[] = [];
    vi.stubGlobal("fetch", async (_url: string, init: RequestInit) => {
      bodies.push(JSON.parse(String(init.body)));
      return new Response(frame("done", { sessionId: "s1", answer: "好", toolCalls: 0 }));
    });

    await collect("继续", "s1");

    expect(bodies).toEqual([{ message: "继续", session_id: "s1" }]);
    vi.unstubAllGlobals();
  });
});

describe("parseAll", () => {
  it("整段文本解析出所有可见事件", () => {
    const text =
      frame("start", { sessionId: "s1" }) +
      ": ping\n\n" +
      frame("unknown_event", {}) +
      frame("phase", { phase: "planning", label: "规划中" });

    const events = parseAll(text);

    expect(events.map((e) => e.type)).toEqual(["start", "phase"]);
  });
});

describe("中断帧", () => {
  it("补字段中断带齐 kind / problems / draft / approvalId", () => {
    const event = toChatEvent({
      event: "interrupt",
      data: {
        approvalId: "i2",
        kind: "order_info",
        message: "这张订单还差这些信息",
        problems: [{ field: "lines", message: "还没有任何采购明细" }],
        missingFields: ["lines"],
        draft: { orderNumber: "PO1" },
      },
    });

    expect(event).toEqual({
      type: "interrupt",
      approvalId: "i2",
      kind: "order_info",
      message: "这张订单还差这些信息",
      problems: [{ field: "lines", message: "还没有任何采购明细" }],
      missingFields: ["lines"],
      draft: { orderNumber: "PO1" },
    });
  });

  it("字段缺失时中断帧仍然可渲染（不抛错）", () => {
    const event = toChatEvent({ event: "interrupt", data: {} });

    expect(event).toMatchObject({ type: "interrupt", kind: "unknown", problems: [] });
  });

  it("token 带 source：子 Agent 的输出要能区分出来", () => {
    expect(toChatEvent({ event: "token", data: { text: "的", source: "subagent" } })).toEqual({
      type: "token",
      text: "的",
      source: "subagent",
    });
  });
});
