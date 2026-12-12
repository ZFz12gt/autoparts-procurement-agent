"""SSE 事件编码。

契约只有一条：每一帧都是 ``event: <名字>\\ndata: <一行 JSON>\\n\\n``。
前端（和 curl）只认这个形状，所以编码集中在这一个文件里，路由里不许拼字符串——
手拼 SSE 出错的样子是「浏览器一直等、什么都不显示」，极难定位。

事件类型：
| event | 何时发 | data |
| --- | --- | --- |
| start | 会话开始 | sessionId |
| thinking | 模型开始/结束思考 | state: start 或 end |
| token | 模型吐字 | text, source |
| tool_args | 工具参数成形 | id, name, args |
| tool_start | 开始调工具 | id, name, arguments |
| tool_result | 工具正文 | id, name, content |
| tool_end | 工具返回 | id, name, ok, preview |
| phase | 阶段变化 | phase, label |
| todo_update | 待办清单变化 | todos[] |
| review | 评审结论 | verdict, reason, attempt, criteria[] |
| approval | 等待人工审批 | approvalId, tool, arguments, reason |
| interrupt | 等待补充信息 | approvalId, kind, problems[], draft |
| done | 正常结束（中断不发，见下） | sessionId, answer, toolCalls |
| error | 流中断 | code, errorType, message, hint |

兼容性说明（与旧前端对齐，别随手改）：
- ``tool_start``/``tool_result``/``tool_end`` 都带 ``id``。同名工具一轮里会被调多次，
  只靠 name 配对，并发时卡片会互相覆盖；
- ``token`` 带 ``source``，子 Agent 的输出要能和主 Agent 区分开，否则前端无法把它
  挂到「正在运行的委派任务」下面；
- ``done`` **不带** ``interrupted``：停在审批/补字段上的回合根本不发 done，而是发
  ``approval``/``interrupt`` 帧后结束流（前端把这两个也当回合终点）。两个都给，
  就变成「流结束了还来个 done」的歧义。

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
    "interrupt_event",
    "phase_event",
    "review_event",
    "start_event",
    "thinking_event",
    "todo_event",
    "token_event",
    "tool_args_event",
    "tool_end_event",
    "tool_result_event",
    "tool_start_event",
]

#: 工具返回的预览长度：前端工具卡片只显示一小段，全文留在服务端日志里
PREVIEW_LIMIT = 600

#: ``tool_result`` 正文上限。比 preview 宽很多：前端展开卡片、以及从 JSON 里
#: 解析表单/图表/产物都要用这份。
#:
#: 必须与模型看到的额度（``TOOL_RESULT_MAX_CHARS``，默认 8000）⻒齐：
#: 之前这里是 2000，结果就是「模型已经拿到完整表单、用户却什么也没看到」——
#: 被截断的 JSON 既解析不出表单，也不会报错，界面只好默默退回一张工具卡片。
RESULT_LIMIT = 8000


def encode(event_name: str, data: dict[str, Any]) -> str:
    """编码一帧。``ensure_ascii=False`` 让中文在 curl 里直接可读。"""
    payload = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    return f"event: {event_name}\ndata: {payload}\n\n"


def start_event(session_id: str) -> str:
    return encode("start", {"sessionId": session_id})


def thinking_event(state: str) -> str:
    """模型思考的起止。``state`` 只能是 start / end。

    前端靠这对事件挂「深度思考中」动画。只有 start 没有 end 时，动画会一直转下去——
    所以调用方必须在第一帧实质内容时补一个 end（包括异常分支）。
    """
    return encode("thinking", {"state": state})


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


def interrupt_event(pending: dict[str, Any]) -> str:
    """等待用户补充信息（非审批类中断，例如缺订单字段）。

    和 ``approval`` 分开一个事件名：审批卡上有「批准/拒绝」，而补字段卡上要的是
    输入框——两者的按钮完全不同。用同一个事件名 + ``kind`` 区分，前端必然有一天
    会把补字段卡渲染成审批卡（默认可渲染就是会渲染）。
    """
    return encode("interrupt", pending)


def review_event(
    verdict: str, reason: str, attempt: int, criteria: list[dict[str, Any]] | None = None
) -> str:
    """评审结论。打回时前端把原因显示出来，用户才知道为什么又生成了一遍。

    ``criteria`` 是逐条标准的命中情况（可选）：只给结论不给依据，用户没法判断
    「它到底按什么标准打回的」。拿不到就传空，前端那一块不渲染。
    """
    return encode(
        "review",
        {"verdict": verdict, "reason": reason, "attempt": attempt, "criteria": criteria or []},
    )


def token_event(text: str, source: str = "main") -> str:
    """一个文本增量。``source`` 是产出它的 Agent（main / 子 Agent 名）。"""
    return encode("token", {"text": text, "source": source})


def tool_args_event(tool_id: str, name: str, args: Any) -> str:
    """工具参数成形。和 ``tool_start`` 分开是因为参数是累积出来的：
    先给半截，模型补完再给一次，前端靠 id 原地更新而不是新建卡片。"""
    return encode("tool_args", {"id": tool_id, "name": name, "args": args})


def tool_start_event(name: str, arguments: Any, tool_id: str = "") -> str:
    return encode("tool_start", {"id": tool_id, "name": name, "arguments": arguments})


def tool_result_event(name: str, output: str, tool_id: str = "") -> str:
    """工具返回的正文（比 preview 长）。前端展开卡片时读它。

    ``truncated=true`` 意味着**不能当 JSON 解析**：前端要放弃解析、只展示文本。
    宁可少渲染一张卡片，也不要拿半截 JSON 去画一张错卡。
    """
    return encode(
        "tool_result",
        {
            "id": tool_id,
            "name": name,
            "content": output[:RESULT_LIMIT],
            "truncated": len(output) > RESULT_LIMIT,
        },
    )


def tool_end_event(name: str, output: str, tool_id: str = "") -> str:
    """工具结果只发预览 + ok/errorType，前端据此画卡片（绿/黄/红）。"""
    ok, error_type = _read_status(output)
    return encode(
        "tool_end",
        {
            "id": tool_id,
            "name": name,
            "ok": ok,
            "errorType": error_type,
            "preview": output[:PREVIEW_LIMIT],
            "truncated": len(output) > PREVIEW_LIMIT,
        },
    )


def done_event(session_id: str, answer: str, tool_calls: int) -> str:
    """正常结束。

    没有 ``interrupted`` 字段：停在审批/补字段上的回合**不发 done**，而是发
    ``approval`` / ``interrupt`` 帧后直接结束流（前端把这两个也当成回合终点）。
    两者都要，就会出现「流已经结束又来了一个 done」的歧义。
    """
    return encode(
        "done",
        {
            "sessionId": session_id,
            "answer": answer,
            "toolCalls": tool_calls,
        },
    )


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
