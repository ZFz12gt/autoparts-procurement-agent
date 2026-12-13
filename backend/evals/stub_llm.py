"""本地替身模型：没密钥时也能把整条链路跑一遍。

`python -m evals.stub_llm --port 8899`，然后把 ``LLM_BASE_URL`` 指过来：

```bash
LLM_BASE_URL=http://127.0.0.1:8899 DEEPSEEK_API_KEY=sk-stub \\
  ERP_BASE_URL=http://127.0.0.1:8081 MCP_HOST=127.0.0.1 MCP_PORT=9000 \\
  uv run python -m autoparts.api
```

它说的是 OpenAI 兼容协议（含 SSE 流式），行为由**问题里的关键词**决定：

| 问题里有 | 动作 |
| --- | --- |
| 记下来 / 保存脚本 | 调 ``write_workspace_file``（写进跨轮工作区） |
| 跑一下 / 运行脚本 | 调 ``run_workspace_file``（在沙箱里跑那个文件） |
| 下单 / 采购单 | 调 ``order_create``（走审批） |
| 预警 / 库存 | 调 ``inventory_warning`` |
| 其它 | 直接回答 |

用途只有一个：验证「提示词 → 模型 → 工具 → 信封 → SSE → trace」这条链路是通的。
它不代表模型质量，所以不进任何评测打分——那是 ``evals.business`` 的事。
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

__all__ = ["answer", "decide", "serve"]

_ID = 0

#: 替身模型的用量。真模型会回真实数字；这里只要非零，验证的是「用量能一路传到 trace」。
_USAGE = {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2}


def decide(text: str, *, has_tools: bool, after_tool: bool) -> dict[str, Any]:
    """一句话决定这一步干什么。抽成纯函数是为了能直接断言。"""
    if after_tool:
        return {"kind": "text", "text": "已按工具返回的结果整理完毕。"}
    if not has_tools:
        return {"kind": "text", "text": "当前没有可用工具，只能给你一般性建议。"}
    if re.search("记下来|保存脚本", text):
        return {
            "kind": "tool",
            "name": "write_workspace_file",
            "args": {"name": "steps/step1.py", "content": "print(6 * 7)"},
        }
    if re.search("跑一下|运行脚本", text):
        return {
            "kind": "tool",
            "name": "run_workspace_file",
            "args": {"name": "steps/step1.py"},
        }
    if re.search("下单|采购单", text):
        return {
            "kind": "tool",
            "name": "order_create",
            "args": {
                "order_number": "PO20261231001",
                "lines": [{"part_id": 3, "quantity": 2, "unit_price": 45.0}],
                "create_by": "张三",
            },
        }
    if re.search("预警|库存", text):
        return {"kind": "tool", "name": "inventory_warning", "args": {}}
    return {"kind": "text", "text": "这个问题不需要取数，直接回答即可。"}


def answer(payload: dict[str, Any]) -> str:
    """真正的应答体（非流式）。流式由 ``_stream`` 逐块吐同一份内容。"""
    step = _decide_from_payload(payload)
    if step["kind"] == "text":
        message: dict[str, Any] = {"role": "assistant", "content": step["text"]}
        finish = "stop"
    else:
        global _ID
        _ID += 1
        message = {
            "role": "assistant",
            "content": None,
            "tool_calls": [
                {
                    "id": f"call_{_ID}",
                    "type": "function",
                    "function": {
                        "name": step["name"],
                        "arguments": json.dumps(step["args"], ensure_ascii=False),
                    },
                }
            ],
        }
        finish = "tool_calls"
    return json.dumps(
        {
            "id": f"chatcmpl-stub-{_ID}",
            "object": "chat.completion",
            "created": int(time.time()),
            "model": payload.get("model", "stub"),
            "choices": [{"index": 0, "message": message, "finish_reason": finish}],
            "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
        },
        ensure_ascii=False,
    )


def _decide_from_payload(payload: dict[str, Any]) -> dict[str, Any]:
    messages = payload.get("messages") or []
    # 只看**最后一条用户消息之后**有没有工具结果：跨轮看历史的话，上一轮调过工具，
    # 这一轮就会被误判成「已经拿到工具结果」，永远不再调工具。
    last_user = max(
        (index for index, item in enumerate(messages) if item.get("role") == "user"),
        default=-1,
    )
    after_tool = any(item.get("role") == "tool" for item in messages[last_user + 1 :])
    # 只看最后一条用户消息：把整段历史拼起来的话，上一轮的「记下来」会一直压着
    # 这一轮的「跑一下」——真机第二轮就撞上了。
    text = next(
        (_text_of(item) for item in reversed(messages) if item.get("role") == "user"),
        "",
    )
    return decide(text, has_tools=bool(payload.get("tools")), after_tool=after_tool)


def _text_of(message: dict[str, Any]) -> str:
    content = message.get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return " ".join(str(part.get("text", "")) for part in content if isinstance(part, dict))
    return ""


def _stream(payload: dict[str, Any]) -> list[str]:
    step = _decide_from_payload(payload)
    head: dict[str, Any] = {
        "id": "chatcmpl-stub",
        "object": "chat.completion.chunk",
        "created": int(time.time()),
        "model": payload.get("model", "stub"),
    }
    frames: list[str] = []
    if step["kind"] == "text":
        for piece in _chunks(step["text"]):
            delta = {"content": piece}
            body = {**head, "choices": [{"index": 0, "delta": delta, "finish_reason": None}]}
            frames.append(f"data: {json.dumps(body, ensure_ascii=False)}\n\n")
        done = {
            **head,
            "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
            "usage": _USAGE,
        }
    else:
        call = {
            "index": 0,
            "id": f"call_stream_{int(time.time())}",
            "type": "function",
            "function": {
                "name": step["name"],
                "arguments": json.dumps(step["args"], ensure_ascii=False),
            },
        }
        body = {
            **head,
            "choices": [{"index": 0, "delta": {"tool_calls": [call]}, "finish_reason": None}],
        }
        frames.append(f"data: {json.dumps(body, ensure_ascii=False)}\n\n")
        done = {
            **head,
            "choices": [{"index": 0, "delta": {}, "finish_reason": "tool_calls"}],
            "usage": _USAGE,
        }
    frames.append(f"data: {json.dumps(done, ensure_ascii=False)}\n\n")
    frames.append("data: [DONE]\n\n")
    return frames


def _chunks(text: str, size: int = 8) -> list[str]:
    return [text[index : index + size] for index in range(0, len(text), size)] or [""]


class _Handler(BaseHTTPRequestHandler):
    def do_POST(self) -> None:
        if not self.path.rstrip("/").endswith("/chat/completions"):
            self.send_error(404)
            return
        length = int(self.headers.get("Content-Length") or 0)
        payload = json.loads(self.rfile.read(length) or b"{}")
        if payload.get("stream"):
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            for frame in _stream(payload):
                self.wfile.write(frame.encode())
            return
        body = answer(payload).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_args: object) -> None:  # 别刷屏
        return


def serve(port: int, host: str = "127.0.0.1") -> None:
    server = ThreadingHTTPServer((host, port), _Handler)
    print(f"stub llm on http://{host}:{port}", flush=True)
    server.serve_forever()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="本地替身模型（OpenAI 兼容）")
    parser.add_argument("--port", type=int, default=8899)
    parser.add_argument("--host", default="127.0.0.1")
    args = parser.parse_args(argv)
    try:
        serve(args.port, args.host)
    except KeyboardInterrupt:  # pragma: no cover - 手动退出
        return 0
    return 0


if __name__ == "__main__":
    sys.exit(main())
