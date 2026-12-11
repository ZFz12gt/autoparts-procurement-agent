"""产物下载路由。

只有两个动作：列出来、取回去。生成在工具层完成，这里不碰内容——路由一旦开始
拼文件名或改 MIME，产物就会有两套渲染规则。

``Content-Disposition`` 用 RFC 5987 的 ``filename*``：中文文件名直接写进 header 会
被某些客户端按 latin-1 解读成乱码，浏览器会把「6 月采购报告.md」存成「6___.md」。
"""

from __future__ import annotations

from urllib.parse import quote

from fastapi import APIRouter, Query, Response

from ...agent.request_scope import use_user
from ..context import AppContextDep

__all__ = ["router"]

router = APIRouter(prefix="/api", tags=["artifacts"])


@router.get("/artifacts")
def list_artifacts(
    context: AppContextDep,
    user_id: str = Query(default="", description="会话归属；留空表示不区分用户"),
) -> dict[str, object]:
    """这个用户可下载的产物（新的在前）。"""
    with use_user(user_id):
        items = [item.to_payload() for item in reversed(context.artifacts.list())]
    return {"records": items, "total": len(items)}


@router.get("/artifacts/{artifact_id}")
def download(
    artifact_id: str,
    context: AppContextDep,
    user_id: str = Query(default="", description="产物归属；由 downloadUrl 自带"),
) -> Response:
    """下载一个产物。不存在、或不是这个人的，都返回同一个业务错误（409）。"""
    with use_user(user_id):
        artifact = context.artifacts.get(artifact_id)
    return Response(
        content=artifact.content,
        media_type=artifact.media_type,
        headers={
            "Content-Disposition": (
                "attachment; filename*=UTF-8''" + quote(artifact.filename, safe="")
            ),
            "Content-Length": str(artifact.size),
        },
    )
