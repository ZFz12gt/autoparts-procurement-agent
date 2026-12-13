"""trace 与统计的只读查询路由。

可观测性数据的价值在于「事后能查」，所以接口要简单到能直接在浏览器或 curl 里敲
——复杂的查询语法会让人回退到翻日志。
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Query

from ...agent.sandbox_stats import STATS
from ...agent.tracing import route_stats
from ..context import AppContextDep

__all__ = ["router"]

router = APIRouter(prefix="/api", tags=["traces"])


@router.get("/traces")
async def list_traces(
    context: AppContextDep,
    session_id: str | None = Query(default=None, description="只看某个会话"),
    limit: int = Query(default=20, ge=1, le=200),
) -> dict[str, Any]:
    """最近的回合 trace（新的在前）。

    每条形如：phases、tools[{name,durationMs,ok}]、firstTokenMs、modelCalls、
    inputTokens/outputTokens、models[]、modelTimeRatio、review、attempts、durationMs。
    模型侧那几栏是为了回答「慢在模型还是慢在工具」：只记工具的耗时时，
    结论永远是「工具没问题」。
    停在这里的是事实，不是评价——「为什么慢」要人看，工具不该替你下结论。
    """
    items = await context.traces.alist(session_id=session_id, limit=limit)
    return {"records": items, "total": len(items)}


@router.get("/stats/routes")
async def route_source_stats(
    context: AppContextDep,
    limit: int = Query(default=200, ge=1, le=200, description="只看最近多少条 trace"),
) -> dict[str, Any]:
    """路由来源分布（最近 N 条 trace 的聚合）。

    回答的是「规则省了多少次模型调用」：``ruleHitRate`` 低说明关键词表该补了。
    只算已落库的 trace，不另开进程内计数器——两份数一旦不一致，没人知道信哪一份。
    """
    return route_stats(await context.traces.alist(limit=limit))


@router.get("/stats/sandbox")
def sandbox_stats() -> dict[str, Any]:
    """沙箱指标（进程级累计）。

    这几个数字回答的是 trace 回答不了的问题：「这台机器上沙箱跑了多少次、几次是冷启动、
    慢在哪里」。``reused`` 长期为 0 而 ``coldStarts`` 一直在涨，就说明预热池没起作用。
    """
    return STATS.as_dict()
