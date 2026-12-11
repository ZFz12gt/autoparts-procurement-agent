"""trace 查询路由。

只读、只按会话过滤。可观测性数据的价值在于「事后能查」，所以接口要简单到能直接在
浏览器或 curl 里敲——复杂的查询语法会让人回退到翻日志。
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Query

from ...agent.sandbox_stats import STATS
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

    每条形如：phases、tools[{name,durationMs,ok}]、review、attempts、durationMs。
    停在这里的是事实，不是评价——「为什么慢」要人看，工具不该替你下结论。
    """
    items = await context.traces.alist(session_id=session_id, limit=limit)
    return {"records": items, "total": len(items)}


@router.get("/stats/sandbox")
def sandbox_stats() -> dict[str, Any]:
    """沙箱指标（进程级累计）。

    这几个数字回答的是 trace 回答不了的问题：「这台机器上沙箱跑了多少次、几次是冷启动、
    慢在哪里」。``reused`` 长期为 0 而 ``coldStarts`` 一直在涨，就说明预热池没起作用。
    """
    return STATS.as_dict()
