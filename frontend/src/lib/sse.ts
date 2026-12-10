/**
 * SSE 增量解析器。
 *
 * 为什么不用现成的库：要处理的那几个坑（帧被切开、多字节字符跨块、CRLF）自己写三十行
 * 就看明白了，而任何依赖都会在下一次框架大版本里变成「等上游修」。手写的代价是必须
 * 用测试把这些边界钉死——这也是这个文件旁边一定有一份 sse.test.ts 的原因。
 *
 * 三个必须记住的现实：
 * 1. 网络给的是**任意切片**的字节，一帧可能被切在任何位置，包括 `\n\n` 中间；
 * 2. 一个中文/emoji 字符可能被切成两半——所以 TextDecoder 要用流式模式；
 * 3. 反向代理可能把 `\n` 改成 `\r\n`，两种都得认。
 */

import type { RawFrame } from "./types";

/** 解析一帧：`event: token\ndata: {...}`。注释行与空行忽略，认不出返回 null。 */
export function parseFrame(block: string): RawFrame | null {
  let event: string | null = null;
  const data: string[] = [];

  for (const line of block.split("\n")) {
    const trimmed = line.replace(/\r$/, "");
    if (trimmed.startsWith(":")) continue; // 心跳注释：合法且常见，不是错误
    if (trimmed.startsWith("event:")) {
      event = trimmed.slice("event:".length).trim();
    } else if (trimmed.startsWith("data:")) {
      data.push(trimmed.slice("data:".length).trim());
    }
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

export class SseDecoder {
  private buffer = "";

  /** 喂一块文本，吐出这一块里已经完整的帧。 */
  push(chunk: string): RawFrame[] {
    this.buffer += chunk;
    return this.drain();
  }

  /** 流结束：把没有以空行收尾的最后半帧也解析出来（不少服务端不补最后那个空行）。 */
  flush(): RawFrame[] {
    const frames = this.drain();
    const rest = this.buffer.trim();
    this.buffer = "";
    if (!rest) return frames;
    const frame = parseFrame(rest);
    if (frame) frames.push(frame);
    return frames;
  }

  private drain(): RawFrame[] {
    // 每次 drain 都归一化 CRLF：这么做比在 chunk 边界上追状态简单得多，
    // 而且幂等——残留的孤立 `\r` 留在 buffer 里，下个 chunk 到来时会自动拼成 `\r\n`。
    this.buffer = this.buffer.replace(/\r\n/g, "\n");

    const frames: RawFrame[] = [];
    let index = this.buffer.indexOf("\n\n");
    while (index >= 0) {
      const block = this.buffer.slice(0, index);
      this.buffer = this.buffer.slice(index + 2);
      const frame = parseFrame(block);
      if (frame) frames.push(frame);
      index = this.buffer.indexOf("\n\n");
    }
    return frames;
  }
}

/**
 * 从 fetch 的 Response 里逐帧回调。
 *
 * 用 `TextDecoder({ stream: true })` 而不是 `response.text()`：后者要等流结束，
 * 前者能让「模型吐第一个字」到「界面出现第一个字」之间只差一次网络往返。
 */
export async function readFrames(
  response: Response,
  onFrame: (frame: RawFrame) => void,
): Promise<void> {
  const body = response.body;
  if (!body) {
    // 没有可读流（例如被某些测试环境替换掉）：退化成整段解析
    for (const frame of new SseDecoder().flush()) onFrame(frame);
    return;
  }

  const reader = body.getReader();
  const decoder = new TextDecoder("utf-8");
  const sse = new SseDecoder();

  try {
    for (;;) {
      const { done, value } = await reader.read();
      if (done) break;
      for (const frame of sse.push(decoder.decode(value, { stream: true }))) onFrame(frame);
    }
    for (const frame of sse.push(decoder.decode())) onFrame(frame); // 冲掉解码器里残留的半字符
    for (const frame of sse.flush()) onFrame(frame);
  } finally {
    reader.releaseLock();
  }
}
