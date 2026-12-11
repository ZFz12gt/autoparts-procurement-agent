"""可观测性：一次回合的 trace。

为什么要有：用户说「刚才那个回答不对」时，只看日志里散落的 token 和工具调用没法复盘。
一次回合压缩成一条 trace —— 走了哪些阶段、调了哪些工具、每个多久、评审判了什么、
总共多少毫秒 —— 才能回答「慢在哪、错在哪」。

为什么记在服务端而不是让前端上报：前端上报的是「它以为发生了什么」，可观测性要的是
「服务端实际做了什么」。两者不一致的时候，以后者为准。

trace 不进 SSE：它是诊断数据，不是用户要看的对话内容。要看就查
``GET /api/traces?session_id=...``（或者直接翻日志里的 ``trace`` 行）。
"""

from __future__ import annotations

import asyncio
import json
import time
import uuid
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Protocol

from ..shared.log import get_logger

__all__ = [
    "MAX_TOOL_SPANS",
    "InMemoryTraceStore",
    "TraceRecorder",
    "TraceStore",
    "route_stats",
]

logger = get_logger(__name__)

#: 一条 trace 里最多记多少个工具调用。超出的只计数，不记名字——防止异常循环撑爆文档。
MAX_TOOL_SPANS = 40


@dataclass(slots=True)
class ToolSpan:
    name: str
    duration_ms: int = 0
    ok: bool = True
    error_type: str | None = None


@dataclass(slots=True)
class TraceRecorder:
    """一次回合的记录器。只收事实，不做判断。"""

    session_id: str
    question: str
    trace_id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])
    started: float = field(default_factory=time.perf_counter)
    phases: list[str] = field(default_factory=list)
    tools: list[ToolSpan] = field(default_factory=list)
    review: dict[str, Any] | None = None
    #: 这一轮的「要不要评审」是怎么定的（rule / model / fallback / explicit）+ 任务类型
    route: dict[str, str] | None = None
    attempts: int = 0
    dropped_tools: int = 0
    _running: dict[str, tuple[str, float]] = field(default_factory=dict)

    def phase(self, phase: str) -> None:
        if not self.phases or self.phases[-1] != phase:
            self.phases.append(phase)

    def tool_started(self, run_id: str, name: str) -> None:
        self._running[run_id] = (name, time.perf_counter())

    def tool_finished(
        self, run_id: str, name: str, *, ok: bool, error_type: str | None = None
    ) -> None:
        started = self._running.pop(run_id, None)
        elapsed = int((time.perf_counter() - (started[1] if started else self.started)) * 1000)
        if len(self.tools) >= MAX_TOOL_SPANS:
            self.dropped_tools += 1
            return
        self.tools.append(
            ToolSpan(
                name=started[0] if started else name,
                duration_ms=elapsed,
                ok=ok,
                error_type=error_type,
            )
        )

    def record_failure(self, name: str, error_type: str | None = None) -> None:
        """记一次「被兜底拦下的工具」——它没有 start/end 事件，但同样要进 trace。"""
        if len(self.tools) >= MAX_TOOL_SPANS:
            self.dropped_tools += 1
            return
        self.tools.append(ToolSpan(name=name, ok=False, error_type=error_type))

    def routed(self, *, source: str, task_type: str, review: bool) -> None:
        self.route = {"source": source, "taskType": task_type, "review": str(review).lower()}

    def reviewed(self, verdict: str, attempt: int, reason: str = "") -> None:
        self.attempts = attempt
        self.review = {"verdict": verdict, "attempt": attempt, "reason": reason[:200]}

    def finish(self, *, status: str, error: str | None = None) -> dict[str, Any]:
        """产出可存、可查的一条记录。``status`` 是 done / approval / error / no_answer。"""
        payload: dict[str, Any] = {
            "traceId": self.trace_id,
            "sessionId": self.session_id,
            "question": self.question[:200],
            "status": status,
            "phases": list(self.phases),
            "tools": [
                {
                    "name": span.name,
                    "durationMs": span.duration_ms,
                    "ok": span.ok,
                    "errorType": span.error_type,
                }
                for span in self.tools
            ],
            "toolCount": len(self.tools) + self.dropped_tools,
            "attempts": self.attempts,
            "durationMs": int((time.perf_counter() - self.started) * 1000),
        }
        if self.review is not None:
            payload["review"] = self.review
        if self.route is not None:
            payload["route"] = self.route
        if error:
            payload["error"] = error[:300]
        return payload


def route_stats(records: list[dict[str, Any]]) -> dict[str, Any]:
    """按来源统计路由决策。

    为什么统计来源：混合路由有两个失败模式看起来一样、原因完全不同——
    「规则没命中，全交给模型判」意味着关键词要补；「模型也判不准」意味着提示词或分类
    指令要改。只看通过率分不出来，看来源分布一眼就知道。
    """
    counts: dict[str, int] = {}
    reviewed = 0
    with_route = 0
    for record in records:
        route = record.get("route") or {}
        source = route.get("source")
        if not source:
            continue
        with_route += 1
        counts[source] = counts.get(source, 0) + 1
        if route.get("review") == "true":
            reviewed += 1
    return {
        "total": with_route,
        "bySource": counts,
        "reviewRate": (reviewed / with_route) if with_route else 0.0,
        "ruleHitRate": (counts.get("rule", 0) / with_route) if with_route else 0.0,
    }


class TraceStore(Protocol):
    async def asave(self, trace: dict[str, Any]) -> None: ...

    async def alist(
        self, *, session_id: str | None = None, limit: int = 20
    ) -> list[dict[str, Any]]: ...


class InMemoryTraceStore:
    """进程内环形缓冲。重启即丢——它本来就是诊断用，不是业务数据。"""

    def __init__(self, *, max_items: int = 200) -> None:
        self._items: deque[dict[str, Any]] = deque(maxlen=max_items)

    async def asave(self, trace: dict[str, Any]) -> None:
        self._items.append(trace)
        # 一条 JSON 行：日志系统按 traceId 一搜就能复盘整轮
        logger.info("trace %s", json.dumps(trace, ensure_ascii=False, separators=(",", ":")))

    async def alist(
        self, *, session_id: str | None = None, limit: int = 20
    ) -> list[dict[str, Any]]:
        items = [
            item
            for item in self._items
            if session_id is None or item["sessionId"] == session_id
        ]
        return list(reversed(items))[:limit]


class MongoTraceStore:
    """落 MongoDB（``harness_traces``）。重启后仍能复盘昨天那次「答错了」。"""

    def __init__(self, client: Any, db_name: str) -> None:
        self._collection = client[db_name]["harness_traces"]
        self._collection.create_index([("sessionId", 1), ("startedAt", -1)])

    async def asave(self, trace: dict[str, Any]) -> None:
        def _write() -> None:
            self._collection.insert_one({**trace, "startedAt": time.time()})

        await asyncio.to_thread(_write)
        logger.info("trace %s", json.dumps(trace, ensure_ascii=False, separators=(",", ":")))

    async def alist(
        self, *, session_id: str | None = None, limit: int = 20
    ) -> list[dict[str, Any]]:
        def _read() -> list[dict[str, Any]]:
            query = {} if session_id is None else {"sessionId": session_id}
            cursor = (
                self._collection.find(query, {"_id": 0}).sort("startedAt", -1).limit(limit)
            )
            return list(cursor)

        return await asyncio.to_thread(_read)


TraceSink = Callable[[dict[str, Any]], Any]
