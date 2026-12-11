"""审批接口的端到端行为：一问一答被中断、点批准/拒绝、继续同一回合。

这里用真的 MCP 工具链（写操作真的会打到假 ERP），断言的是**用户能看见的东西**：
流里最后的帧是什么、会话里存了什么、被拒绝后 ERP 有没有被改。
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import httpx
import pytest
from fastmcp import Client, FastMCP
from langchain_core.messages import AIMessage

from autoparts.api.app import create_app
from autoparts.api.session import InMemoryConversationStore
from autoparts.shared.errors import BusinessError
from fakes import ScriptedChatModel

ORDER_ARGS = {
    "order_number": "PO20260601999",
    "lines": [{"part_id": 1, "quantity": 5, "unit_price": 120.0}],
    "create_by": "张三",
}


def ordering_model(answer: str) -> ScriptedChatModel:
    return ScriptedChatModel(
        responses=[
            AIMessage(
                content="",
                tool_calls=[
                    {"name": "order_create", "args": ORDER_ARGS, "id": "c1", "type": "tool_call"}
                ],
            ),
            AIMessage(content=answer),
        ]
    )


@asynccontextmanager
async def api(
    mcp_server: FastMCP, model: ScriptedChatModel
) -> AsyncIterator[tuple[httpx.AsyncClient, InMemoryConversationStore]]:
    store = InMemoryConversationStore()
    app = create_app(tool_source=mcp_server, model=model, store=store)
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://api.test") as client:
            yield client, store


async def read_events(response: httpx.Response) -> list[tuple[str, dict[str, Any]]]:
    events: list[tuple[str, dict[str, Any]]] = []
    name: str | None = None
    async for line in response.aiter_lines():
        if line.startswith("event: "):
            name = line.removeprefix("event: ")
        elif line.startswith("data: ") and name:
            events.append((name, json.loads(line.removeprefix("data: "))))
            name = None
    return events


async def _orders_with_number(mcp_server: FastMCP, number: str) -> int:
    """直接查 ERP：审批的全部意义就是「有没有真的写进去」。"""
    async with Client(mcp_server) as mcp:
        raw = await mcp.call_tool("order_page", {"size": 50})
    payload = json.loads(raw.content[0].text)
    rows = payload["data"]["records"]
    return sum(1 for row in rows if row["orderNumber"] == number)


def last(events: list[tuple[str, dict[str, Any]]]) -> tuple[str, dict[str, Any]]:
    return events[-1]


async def start_turn(client: httpx.AsyncClient, message: str = "给 1 号件下 5 个") -> tuple[
    str, list[tuple[str, dict[str, Any]]]
]:
    async with client.stream("POST", "/api/chat", json={"message": message}) as response:
        assert response.status_code == 200
        events = await read_events(response)
    session_id = events[0][1]["sessionId"]
    return str(session_id), events


async def vote(
    client: httpx.AsyncClient, session_id: str, approval_id: str, decision: str
) -> list[tuple[str, dict[str, Any]]]:
    async with client.stream(
        "POST",
        "/api/chat/approval",
        json={"session_id": session_id, "approval_id": approval_id, "decision": decision},
    ) as response:
        assert response.status_code == 200
        return await read_events(response)


async def test_write_tool_stops_the_stream_for_approval(mcp_server: FastMCP) -> None:
    async with api(mcp_server, ordering_model("已下单")) as (client, store):
        session_id, events = await start_turn(client)

    name, data = last(events)
    assert name == "approval"
    assert data["tool"] == "order_create"
    assert data["reason"] == "创建采购订单（会产生应付金额）"
    assert data["approvalId"]
    assert data["arguments"]["order_number"] == "PO20260601999"
    # 流停在审批上：没有 done，也没有把半个答案存进历史
    assert "done" not in [event for event, _ in events]
    session = store.get(session_id)
    assert session is not None
    assert [message.type for message in session.messages] == ["human"]


async def test_approval_continues_the_same_turn(mcp_server: FastMCP) -> None:
    async with api(mcp_server, ordering_model("已下单")) as (client, store):
        session_id, events = await start_turn(client)
        approval_id = last(events)[1]["approvalId"]
        frames = await vote(client, session_id, approval_id, "approve")

        tokens = "".join(data["text"] for name, data in frames if name == "token")
        assert tokens == "已下单"
        assert last(frames)[0] == "done"

        assert await _orders_with_number(mcp_server, "PO20260601999") == 1

        session = store.get(session_id)
        assert session is not None
        assert [message.type for message in session.messages] == ["human", "ai"]


async def test_resumed_turn_is_recorded_with_an_explicit_route(mcp_server: FastMCP) -> None:
    """恢复轮不走路由（是人点的按钮），但 trace 里要留一笔。

    不留的话，汇总里这批回合的 route 是空的，看起来像丢数据。
    """
    async with api(mcp_server, ordering_model("已下单")) as (client, _store):
        session_id, events = await start_turn(client)
        approval_id = last(events)[1]["approvalId"]
        await vote(client, session_id, approval_id, "approve")

        traces = (await client.get("/api/traces", params={"sessionId": session_id})).json()

    resumed = [item for item in traces["records"] if item["phases"] or item["toolCount"]]
    assert resumed, traces
    assert any(
        (item.get("route") or {}).get("source") == "explicit" for item in traces["records"]
    ), traces


async def test_rejection_skips_the_write_and_finishes_the_turn(mcp_server: FastMCP) -> None:
    async with api(mcp_server, ordering_model("好的，已取消")) as (client, store):
        session_id, events = await start_turn(client)
        approval_id = last(events)[1]["approvalId"]
        frames = await vote(client, session_id, approval_id, "reject")

        assert last(frames)[0] == "done"
        assert last(frames)[1]["answer"] == "好的，已取消"

        # 拒绝了就不能有副作用
        assert await _orders_with_number(mcp_server, "PO20260601999") == 0

        session = store.get(session_id)
        assert session is not None
        assert [message.type for message in session.messages] == ["human", "ai"]


async def test_second_vote_is_rejected(mcp_server: FastMCP) -> None:
    """重复点批准：第一次已经消化了这次中断，第二次必须明确告诉用户。"""
    async with api(mcp_server, ordering_model("已下单")) as (client, _):
        session_id, events = await start_turn(client)
        approval_id = last(events)[1]["approvalId"]
        await vote(client, session_id, approval_id, "approve")

        response = await client.post(
            "/api/chat/approval",
            json={"session_id": session_id, "approval_id": approval_id, "decision": "approve"},
        )

    assert response.status_code == 409
    assert "没有等待审批" in response.json()["error"]["message"]


async def test_stale_approval_id_is_rejected(mcp_server: FastMCP) -> None:
    """页面过期（还挂着上一轮的审批卡）：不能按新中断处理。"""
    async with api(mcp_server, ordering_model("已下单")) as (client, _):
        session_id, _ = await start_turn(client)

        response = await client.post(
            "/api/chat/approval",
            json={"session_id": session_id, "approval_id": "stale", "decision": "approve"},
        )

    assert response.status_code == 409
    assert "审批编号不匹配" in response.json()["error"]["message"]


async def test_new_message_while_pending_is_refused(mcp_server: FastMCP) -> None:
    """还有写操作没批又发新消息：图状态会打架，所以提前拦下并给出下一步。"""
    async with api(mcp_server, ordering_model("已下单")) as (client, _):
        session_id, _ = await start_turn(client)

        response = await client.post(
            "/api/chat", json={"message": "算了我再问个别的", "session_id": session_id}
        )

    assert response.status_code == 409
    assert "等待审批" in response.json()["error"]["message"]
    assert response.json()["error"]["hint"]


async def test_unknown_session_cannot_vote(mcp_server: FastMCP) -> None:
    async with api(mcp_server, ordering_model("已下单")) as (client, _):
        response = await client.post(
            "/api/chat/approval",
            json={"session_id": "nope", "approval_id": "x", "decision": "approve"},
        )

    assert response.status_code == 409


@pytest.mark.parametrize("decision", ["maybe", "", "APPROVE"])
async def test_decision_must_be_one_of_two(mcp_server: FastMCP, decision: str) -> None:
    """只接受 approve/reject 两个值：拼错的请求在 schema 层就被拒，不会走到 fail-closed。"""
    async with api(mcp_server, ordering_model("已下单")) as (client, _):
        session_id, events = await start_turn(client)
        approval_id = last(events)[1]["approvalId"]

        response = await client.post(
            "/api/chat/approval",
            json={"session_id": session_id, "approval_id": approval_id, "decision": decision},
        )

    assert response.status_code == 422


async def test_read_only_turn_never_asks_for_approval(mcp_server: FastMCP) -> None:
    """只读工具不受审批影响：这是审批白名单最基本的承诺。"""
    model = ScriptedChatModel(
        responses=[
            AIMessage(
                content="",
                tool_calls=[
                    {"name": "inventory_warning", "args": {}, "id": "c1", "type": "tool_call"}
                ],
            ),
            AIMessage(content="当前有 3 条低库存，合计缺口 12 件。"),
        ]
    )
    async with api(mcp_server, model) as (client, _):
        _, events = await start_turn(client, "查一下低库存")

    assert "approval" not in [event for event, _ in events]
    assert last(events)[0] == "done"


async def test_second_write_in_the_same_turn_asks_again(mcp_server: FastMCP) -> None:
    """一轮里两个写操作 = 两次审批。批准第一个不等于批准第二个。"""
    model = ScriptedChatModel(
        responses=[
            AIMessage(
                content="",
                tool_calls=[
                    {"name": "order_create", "args": ORDER_ARGS, "id": "c1", "type": "tool_call"}
                ],
            ),
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "name": "inventory_inbound",
                        "args": {"id": 1, "quantity": 5},
                        "id": "c2",
                        "type": "tool_call",
                    }
                ],
            ),
            AIMessage(content="订单已建，库存已补。"),
        ]
    )
    async with api(mcp_server, model) as (client, _):
        session_id, events = await start_turn(client)
        first_id = last(events)[1]["approvalId"]

        frames = await vote(client, session_id, first_id, "approve")

    assert last(frames)[0] == "approval"
    assert last(frames)[1]["tool"] == "inventory_inbound"
    assert last(frames)[1]["approvalId"] != first_id


async def test_empty_answer_after_approval_is_reported(mcp_server: FastMCP) -> None:
    """批准了但模型一个字都没吐：给一帧 error，而不是一条空回答。"""
    model = ScriptedChatModel(
        responses=[
            AIMessage(
                content="",
                tool_calls=[
                    {"name": "order_create", "args": ORDER_ARGS, "id": "c1", "type": "tool_call"}
                ],
            ),
            AIMessage(content=""),
        ]
    )
    async with api(mcp_server, model) as (client, store):
        session_id, events = await start_turn(client)
        frames = await vote(client, session_id, last(events)[1]["approvalId"], "approve")

    assert last(frames)[0] == "error"
    assert "没有给出回答" in str(last(frames)[1]["message"])
    session = store.get(session_id)
    assert session is not None
    assert [message.type for message in session.messages] == ["human"]  # 只有提问，没有空回答


class CrashAfterApproval(ScriptedChatModel):
    """第一次调用正常（发起审批），恢复之后的上游调用直接 502。"""

    def _generate(
        self, messages: Any, stop: Any = None, run_manager: Any = None, **kwargs: Any
    ) -> Any:
        if self.calls:
            raise RuntimeError("上游模型 502")
        return super()._generate(messages, stop, run_manager, **kwargs)


async def test_crash_after_approval_becomes_an_error_frame(mcp_server: FastMCP) -> None:
    """审批通过后模型崩了：流里必须是一帧 error，而不是一条半截的 done。"""
    model = CrashAfterApproval(
        responses=[
            AIMessage(
                content="",
                tool_calls=[
                    {"name": "order_create", "args": ORDER_ARGS, "id": "c1", "type": "tool_call"}
                ],
            ),
        ]
    )
    async with api(mcp_server, model) as (client, _):
        session_id, events = await start_turn(client)
        frames = await vote(client, session_id, last(events)[1]["approvalId"], "approve")

    assert last(frames)[0] == "error"
    assert last(frames)[1]["errorType"] == "system"
    assert last(frames)[1]["hint"]


class AppErrorAfterApproval(ScriptedChatModel):
    """恢复后的上游调用抛出我们自己的业务异常：error_type 必须原样透传。"""

    def _generate(
        self, messages: Any, stop: Any = None, run_manager: Any = None, **kwargs: Any
    ) -> Any:
        if self.calls:
            raise BusinessError("配额用尽", hint="明天再试")
        return super()._generate(messages, stop, run_manager, **kwargs)


async def test_app_error_after_approval_keeps_its_type(mcp_server: FastMCP) -> None:
    model = AppErrorAfterApproval(
        responses=[
            AIMessage(
                content="",
                tool_calls=[
                    {"name": "order_create", "args": ORDER_ARGS, "id": "c1", "type": "tool_call"}
                ],
            ),
        ]
    )
    async with api(mcp_server, model) as (client, _):
        session_id, events = await start_turn(client)
        frames = await vote(client, session_id, last(events)[1]["approvalId"], "approve")

    assert last(frames)[0] == "error"
    assert last(frames)[1]["errorType"] == "business"
    assert last(frames)[1]["hint"] == "明天再试"


async def test_state_endpoint_reports_a_pending_approval(mcp_server: FastMCP) -> None:
    """刷新页面后前端要能恢复「有一张审批卡在等我」——SSE 流早就断了。"""
    model = ordering_model("订单已创建，等待审核。")

    async with api(mcp_server, model) as (client, _store):
        response = await client.post("/api/chat", json={"message": "给 1 号零部件下 5 件"})
        events = await read_events(response)
        session_id = events[0][1]["sessionId"]
        await response.aclose()

        state = (await client.get(f"/api/chat/{session_id}/state")).json()

    assert state["interrupted"] is True
    assert state["pending"]["kind"] == "approval"


async def test_state_endpoint_of_a_clean_session(mcp_server: FastMCP) -> None:
    async with api(mcp_server, ordering_model("ok")) as (client, _store):
        created = await client.post("/api/sessions")
        session_id = created.json()["id"]

        state = (await client.get(f"/api/chat/{session_id}/state")).json()

    assert state == {
        "sessionId": session_id,
        "interrupted": False,
        "pending": None,
        "review": None,
    }


async def test_state_endpoint_of_an_unknown_session(mcp_server: FastMCP) -> None:
    async with api(mcp_server, ordering_model("ok")) as (client, _store):
        response = await client.get("/api/chat/nope/state")

    assert response.status_code == 409  # 业务错误
