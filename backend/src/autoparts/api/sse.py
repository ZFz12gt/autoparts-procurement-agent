"""SSE 事件编码。

契约只有一条：每一帧都是 ``event: <名字>\\ndata: <一行 JSON>\\n\\n``。
前端（和 curl）只认这个形状，所以编码集中在这一个文件里，路由里不许拼字符串——
手拼 SSE 出错的样子是「浏览器一直等、什么都不显示」，极难定位。

事件类型：
| event | 何时发 | data |
| --- | --- | --- |
| start | 会话开始 | sessionId |
| token | 模型吐字 | text |
| tool_start | 开始调工具 | name, arguments |
| tool_end | 工具返回 | name, ok, preview |
| phase | 阶段变化 | phase, label |
| todo_update | 待办清单变化 | todos[] |
| review | 评审结论 | verdict, reason, attempt |
| approval | 等待人工审批 | approvalId, tool, arguments, reason |
| done | 正常结束 | sessionId, answer, toolCalls |
| error | 流中断 | code, errorType, message, hint |

错误也走事件而不是 HTTP 状态码：流已经开始了，此时改状态码没有意义
（浏览器只会看到「响应体不合法」）。所以失败必须是一帧结构化的 error。
"""

from __future__ import annotations

import json
from typing import Any

from ..shared.errors import AppError

__all__ = [
    "approval_event",
    "done_event",
    "encode",
    "error_event",
    "phase_event",
    "review_event",
    "start_event",
    "todo_event",
    "token_event",
    "tool_end_event",
    "tool_start_event",
]

#: 工具返回的预览长度：前端工具卡片只显示一小段，全文留在服务端日志里
PREVIEW_LIMIT = 600


def encode(event_name: str, data: dict[str, Any]) -> str:
    """编码一帧。``ensure_ascii=False`` 让中文在 curl 里直接可读。"""
    payload = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    return f"event: {event_name}\ndata: {payload}\n\n"


def start_event(session_id: str) -> str:
    return encode("start", {"sessionId": session_id})


def phase_event(phase: str, label: str) -> str:
    """阶段变化。前端据此画进度条：四段里点亮当前这一段。"""
    return encode("phase", {"phase": phase, "label": label})


def todo_event(todos: list[dict[str, str]]) -> str:
    """待办清单变化。整份下发而不是增量：模型每次提交的都是完整清单，
    前端整份替换最简单，也就没有「增量合并错位」这类问题。"""
    return encode("todo_update", {"todos": todos})


def approval_event(pending: dict[str, Any]) -> str:
    """等待审批。这是**回合的临时终点**：流到此结束，但不再有 done。

    前端据此弹审批卡；用户点完之后走 ``POST /api/chat/approval`` 继续同一回合。
    """
    return encode("approval", pending)


def review_event(verdict: str, reason: str, attempt: int) -> str:
    """评审结论。打回时前端把原因显示出来，用户才知道为什么又生成了一遍。"""
    return encode("review", {"verdict": verdict, "reason": reason, "attempt": attempt})


def token_event(text: str) -> str:
    return encode("token", {"text": text})


def tool_start_event(name: str, arguments: Any) -> str:
    return encode("tool_start", {"name": name, "arguments": arguments})


def tool_end_event(name: str, output: str) -> str:
    """工具结果只发预览 + ok/errorType，前端据此画卡片（绿/黄/红）。"""
    ok, error_type = _read_status(output)
    return encode(
        "tool_end",
        {
            "name": name,
            "ok": ok,
            "errorType": error_type,
            "preview": output[:PREVIEW_LIMIT],
            "truncated": len(output) > PREVIEW_LIMIT,
        },
    )


def done_event(session_id: str, answer: str, tool_calls: int) -> str:
    return encode("done", {"sessionId": session_id, "answer": answer, "toolCalls": tool_calls})


def error_event(exc: AppError) -> str:
    payload = exc.to_dict()
    return encode(
        "error",
        {
            "code": payload["code"],
            "errorType": payload["error_type"],
            "message": payload["message"],
            "hint": payload.get("hint", ""),
        },
    )


def _read_status(output: str) -> tuple[bool, str | None]:
    """从工具返回的信封里读出 ok / error_type。读不出来就当成功（别吓用户）。"""
    try:
        payload = json.loads(output)
    except (TypeError, ValueError):
        return True, None
    if not isinstance(payload, dict):
        return True, None
    return bool(payload.get("ok", True)), payload.get("error_type")
