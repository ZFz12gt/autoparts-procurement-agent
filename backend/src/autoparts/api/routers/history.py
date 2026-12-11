"""会话历史 CRUD。

四个端点都很薄，因为规则都在 ``ConversationStore`` 里（上限、淘汰、标题）。这里只做
「HTTP 语义 ↔ 存储语义」的翻译：

- 创建返回 201 + Location 头（客户端不该猜 URL）；
- 删除返回 204；删不存在的返回 404，而不是「假装成功」——前端据此决定提示「已删除」
  还是「它已经没了，刷新列表」；
- 列表只回摘要（不带消息）：历史列表把每条会话的全部消息都带上，一屏就能把响应撑到
  几 MB，而且前端根本用不到。
"""

from __future__ import annotations

from datetime import datetime

from fastapi import APIRouter, Query, Response, status
from pydantic import BaseModel, Field

from ...shared.errors import ParamError
from ..context import AppContextDep
from ..session import Session, display_to_dict, message_to_dict

__all__ = ["router"]

router = APIRouter(prefix="/api/sessions", tags=["history"])


class ToolCallOut(BaseModel):
    """历史里的一张工具卡片：只给前端还原，不再喂回模型。"""

    id: str
    name: str
    args: str = ""
    preview: str = ""
    status: str = "ok"


class MessageOut(BaseModel):
    role: str = Field(description="user / assistant")
    content: str
    #: 空列表 = 这一条本来就没有工具调用；旧会话一律为空。
    tool_calls: list[ToolCallOut] = Field(default_factory=list)


class SessionSummaryOut(BaseModel):
    id: str
    title: str
    user_id: str
    username: str
    turn_count: int
    created_at: datetime
    updated_at: datetime


class SessionOut(SessionSummaryOut):
    messages: list[MessageOut]


class SessionListOut(BaseModel):
    records: list[SessionSummaryOut]
    total: int


@router.post("", status_code=status.HTTP_201_CREATED)
async def create_session(
    context: AppContextDep,
    response: Response,
    user_id: str = Query(default="", description="会话归属；留空表示不区分用户"),
    username: str = Query(default="", description="展示用的用户名"),
) -> SessionOut:
    """新建一个空会话。前端「新对话」按钮用它拿到 sessionId。"""
    session = await context.store.acreate(user_id=user_id, username=username)
    response.headers["Location"] = f"/api/sessions/{session.id}"
    return _session_out(session)


@router.get("")
async def list_sessions(
    context: AppContextDep,
    limit: int = Query(default=50, ge=1, le=200, description="最多返回多少条"),
    user_id: str | None = Query(default=None, description="只列这个用户的会话"),
) -> SessionListOut:
    summaries = await context.store.alist(limit=limit, user_id=user_id)
    return SessionListOut(
        records=[
            SessionSummaryOut(
                id=item.id,
                title=item.title,
                user_id=item.user_id,
                username=item.username,
                turn_count=item.turn_count,
                created_at=item.created_at,
                updated_at=item.updated_at,
            )
            for item in summaries
        ],
        total=len(summaries),
    )


@router.get("/{session_id}")
async def get_session(session_id: str, context: AppContextDep) -> SessionOut:
    session = await context.store.aget(session_id)
    if session is None:
        raise ParamError(
            f"会话 {session_id} 不存在",
            hint="会话可能已过期（内存实现有上限）；刷新列表看看还有哪些",
        )
    return _session_out(session)


@router.delete("/{session_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_session(session_id: str, context: AppContextDep) -> Response:
    if not await context.store.adelete(session_id):
        raise ParamError(f"会话 {session_id} 不存在", hint="刷新列表：它可能已经被删掉了")
    return Response(status_code=status.HTTP_204_NO_CONTENT)


def _session_out(session: Session) -> SessionOut:
    """实体 → 响应模型。消息在这里才转成前端能渲染的形状（含 role 推导）。"""
    return SessionOut(
        id=session.id,
        title=session.title,
        user_id=session.user_id,
        username=session.username,
        turn_count=session.turn_count,
        created_at=session.created_at,
        updated_at=session.updated_at,
        messages=(
            [MessageOut(**display_to_dict(item)) for item in session.display]  # type: ignore[arg-type]
            if session.display
            # 旧会话（或测试里直接塞 messages 的路径）没有 display：退回纯文本历史，
            # 总比给前端一个空对话好。
            else [MessageOut(**message_to_dict(message)) for message in session.messages]  # type: ignore[arg-type]
        ),
    )
