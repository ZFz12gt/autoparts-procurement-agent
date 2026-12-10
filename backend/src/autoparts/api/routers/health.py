"""健康检查。

两个端点，别合并：
- ``/health``：**liveness**。进程还活着就 200，不看依赖。容器编排靠它判断「要不要重启」——
  如果 ERP 挂了就让 liveness 失败，编排会把一个本来健康的进程反复重启。
- ``/ready``：**readiness**。依赖是否可用。MCP 连不上时 503，流量先别打进来。
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Response, status

from ... import __version__
from ..context import AppContextDep

__all__ = ["router"]

router = APIRouter(tags=["health"])


@router.get("/health")
async def health() -> dict[str, Any]:
    return {"status": "ok", "version": __version__}


@router.get("/ready")
async def ready(context: AppContextDep, response: Response) -> dict[str, Any]:
    if not context.tools_ready:
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
        return {
            "status": "degraded",
            "version": __version__,
            "tools": 0,
            "detail": "MCP 工具未加载：对话可用，但查询与写操作不可用",
        }
    return {"status": "ok", "version": __version__, "tools": len(context.tools)}
