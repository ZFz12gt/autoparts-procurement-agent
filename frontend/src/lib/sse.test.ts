import { afterEach, describe, expect, it, vi } from "vitest";

import { collect, parseAll, streamChat } from "./api";
import { readFrames, SseDecoder } from "./sse";
import { toChatEvent } from "./types";

afterEach(() => {
  vi.unstubAllGlobals();
});

function frame(event: string, data: unknown): string {
  return `event: ${event}\ndata: ${JSON.stringify(data)}\n\n`;
}

function responseFrom(chunks: Uint8Array[]): Response {
  const stream = new ReadableStream<Uint8Array>({
    start(controller) {
      for (const chunk of chunks) controller.enqueue(chunk);
      controller.close();
    },
  });
  return new Response(stream);
}

describe("SseDecoder", () => {
  it("解析完整帧、多帧、心跳注释、多行 data 与 CRLF", () => {
    expect(new SseDecoder().push(frame("token", { text: "你好" }))).toEqual([
      { event: "token", data: { text: "你好" } },
    ]);
    expect(
      new SseDecoder()
        .push(frame("token", { text: "a" }) + frame("token", { text: "b" }))
        .map((f) => f.data.text),
    ).toEqual(["a", "b"]);

    const withExtras = new SseDecoder().push(
      `: ping\n\n${frame("token", { text: "a" })}\nevent: token\ndata: {"text":\ndata: "b"}\n\n`,
    );
    expect(withExtras.map((f) => f.data)).toEqual([{ text: "a" }, { text: "b" }]);
    expect(
      new SseDecoder().push('event: token\r\ndata: {"text":"a"}\r\n\r\n'),
    ).toEqual([{ event: "token", data: { text: "a" } }]);
  });

  it("任意切片都能拼回整帧（data 中间、分隔符、逐字符、CRLF 中间）", () => {
    const text = frame("done", { sessionId: "s1", answer: "好的", toolCalls: 2 });
    for (const cut of [text.indexOf('"te'), text.indexOf("\n\n") + 1]) {
      const decoder = new SseDecoder();
      expect(decoder.push(text.slice(0, cut))).toEqual([]);
      expect(decoder.push(text.slice(cut))).toHaveLength(1);
    }

    const decoder = new SseDecoder();
    const frames = [...text].flatMap((char) => decoder.push(char));
    expect(frames).toHaveLength(1);
    expect(frames[0]?.data.answer).toBe("好的");

    const crlf = new SseDecoder();
    expect(crlf.push('event: token\r\n')).toEqual([]);
    expect(crlf.push('data: {"text":"a"}\r\n\r')).toEqual([]);
    expect(crlf.push("\n")).toHaveLength(1);
  });

  it("坏帧只丢这一帧，不影响后面的帧", () => {
    const decoder = new SseDecoder();
    const frames = decoder.push(
      'event: token\ndata: {oops}\n\n' +
        'event: token\ndata: [1,2]\n\n' +
        'data: {"text":"a"}\n\n' +
        frame("token", { text: "b" }),
    );
    expect(frames).toEqual([{ event: "token", data: { text: "b" } }]);
  });

  it("flush 吐出没有收尾空行的最后一帧，且只吐一次", () => {
    const decoder = new SseDecoder();
    expect(decoder.push('event: done\ndata: {"answer":"x"}')).toEqual([]);
    expect(decoder.flush()).toEqual([{ event: "done", data: { answer: "x" } }]);
    expect(decoder.flush()).toEqual([]);
  });
});

describe("readFrames", () => {
  it("按块增量解析，多字节字符跨块不乱码，无 body 不抛错", async () => {
    const encoder = new TextEncoder();
    const seen: string[] = [];
    await readFrames(
      responseFrom([
        encoder.encode(frame("token", { text: "a" })),
        encoder.encode(frame("token", { text: "b" })),
      ]),
      (f) => seen.push(String(f.data.text)),
    );
    expect(seen).toEqual(["a", "b"]);

    const bytes = encoder.encode(frame("token", { text: "刹车片" }));
    const split: string[] = [];
    await readFrames(responseFrom([bytes.slice(0, 20), bytes.slice(20)]), (f) =>
      split.push(String(f.data.text)),
    );
    expect(split).toEqual(["刹车片"]);

    const none: unknown[] = [];
    await readFrames(new Response(null), (f) => none.push(f));
    expect(none).toEqual([]);
  });
});

describe("toChatEvent", () => {
  it("未知事件与未知阶段/判定返回 null", () => {
    expect(toChatEvent({ event: "brand_new_thing", data: {} })).toBeNull();
    expect(toChatEvent({ event: "phase", data: { phase: "dreaming" } })).toBeNull();
    expect(toChatEvent({ event: "review", data: { verdict: "maybe" } })).toBeNull();
  });

  it("审批/评审/中断帧按契约映射，坏条目被丢掉", () => {
    expect(
      toChatEvent({
        event: "approval",
        data: { approvalId: "i1", tool: "order_create", arguments: { quantity: 5 }, reason: "创建订单" },
      }),
    ).toEqual({
      type: "approval",
      approvalId: "i1",
      tool: "order_create",
      args: { quantity: 5 },
      reason: "创建订单",
    });

    expect(
      toChatEvent({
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
      }),
    ).toEqual({
      type: "review",
      verdict: "satisfied",
      reason: "有据",
      attempt: 2,
      criteria: [{ text: "标准一", satisfied: true }],
    });

    expect(
      toChatEvent({
        event: "interrupt",
        data: {
          approvalId: "i2",
          kind: "order_info",
          message: "这张订单还差这些信息",
          problems: [{ field: "lines", message: "还没有任何采购明细" }],
          missingFields: ["lines"],
          draft: { orderNumber: "PO1" },
        },
      }),
    ).toEqual({
      type: "interrupt",
      approvalId: "i2",
      kind: "order_info",
      message: "这张订单还差这些信息",
      problems: [{ field: "lines", message: "还没有任何采购明细" }],
      missingFields: ["lines"],
      draft: { orderNumber: "PO1" },
    });
  });

  it("字段缺失时仍然安全可渲染，token 带 source", () => {
    expect(toChatEvent({ event: "error", data: {} })).toEqual({
      type: "error",
      message: "未知错误",
      hint: undefined,
      errorType: undefined,
    });
    expect(toChatEvent({ event: "interrupt", data: {} })).toMatchObject({
      type: "interrupt",
      kind: "unknown",
      problems: [],
    });
    expect(toChatEvent({ event: "token", data: { text: "的", source: "subagent" } })).toEqual({
      type: "token",
      text: "的",
      source: "subagent",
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
  });

  it("非 2xx 与连接失败都变成一条可读的 error 事件", async () => {
    vi.stubGlobal(
      "fetch",
      async () =>
        new Response(
          JSON.stringify({ error: { message: "会话不存在", hint: "重开一个", error_type: "business" } }),
          { status: 409, headers: { "Content-Type": "application/json" } },
        ),
    );
    expect(await collect("在吗", "nope")).toEqual([
      { type: "error", message: "会话不存在", hint: "重开一个", errorType: "business" },
    ]);

    vi.stubGlobal("fetch", async () => {
      throw new TypeError("Failed to fetch");
    });
    expect((await collect("在吗"))[0]).toMatchObject({
      type: "error",
      message: "无法连接后端",
    });
  });

  it("用户中断（AbortError）不产生错误事件", async () => {
    vi.stubGlobal("fetch", async () => {
      throw new DOMException("aborted", "AbortError");
    });
    const seen: string[] = [];

    await streamChat("在吗", (event) => seen.push(event.type));

    expect(seen).toEqual([]);
  });

  it("请求体带 session_id；parseAll 解析整段文本", async () => {
    const bodies: unknown[] = [];
    vi.stubGlobal("fetch", async (_url: string, init: RequestInit) => {
      bodies.push(JSON.parse(String(init.body)));
      return new Response(frame("done", { sessionId: "s1", answer: "好", toolCalls: 0 }));
    });
    await collect("继续", "s1");
    expect(bodies).toEqual([{ message: "继续", session_id: "s1" }]);

    const text =
      frame("start", { sessionId: "s1" }) +
      ": ping\n\n" +
      frame("unknown_event", {}) +
      frame("phase", { phase: "planning", label: "规划中" });
    expect(parseAll(text).map((e) => e.type)).toEqual(["start", "phase"]);
  });
});
