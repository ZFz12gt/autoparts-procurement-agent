"""产物下载路由。

只有两个动作：列出来、取回去。生成在工具层完成，这里不碰内容——路由一旦开始
拼文件名或改 MIME，产物就会有两套渲染规则。

``Content-Disposition`` 用 RFC 5987 的 ``filename*``：中文文件名直接写进 header 会
被某些客户端按 latin-1 解读成乱码，浏览器会把「6 月采购报告.md」存成「6___.md」。
"""

from __future__ import annotations

from urllib.parse import quote

from fastapi import APIRouter, Response

from ..context import AppContextDep

__all__ = ["router"]

router = APIRouter(prefix="/api", tags=["artifacts"])


@router.get("/artifacts")
def list_artifacts(context: AppContextDep) -> dict[str, object]:
    """当前进程里所有可下载的产物（新的在前）。"""
    items = [item.to_payload() for item in reversed(context.artifacts.list())]
    return {"records": items, "total": len(items)}


@router.get("/artifacts/{artifact_id}")
def download(artifact_id: str, context: AppContextDep) -> Response:
    """下载一个产物。不存在时由 ``BusinessError`` 变成 404 风格的错误响应。"""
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
