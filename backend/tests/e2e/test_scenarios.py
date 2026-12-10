"""三个端到端场景。

每个用例都是一条完整的用户旅程，断言两件事：
1. 用户在 SSE 里看到了什么（阶段、工具卡片、答案、审批卡）；
2. 数据库/ERP 里真的变了什么（订单多了没有、会话存了几条）。

第 2 条是重点：界面显示「已下单」和库里真有单，是两件事。
"""

from __future__ import annotations

import pytest
from fastmcp import FastMCP
from langchain_core.messages import AIMessage

from conftest import all_of, chat_client, names, payload_of
from fakes import ScriptedChatModel

pytestmark = pytest.mark.e2e


# ---------------------------------------------------------------- 场景一：查数据


async def test_scenario_query_inventory_warning(mcp_server: FastMCP) -> None:
    """「哪些件缺货了」：一次工具调用 → 基于真实数据的回答。"""
    model = ScriptedChatModel(
        responses=[
            AIMessage(
                content="",
                tool_calls=[
                    {"name": "inventory_warning", "args": {}, "id": "c1", "type": "tool_call"}
                ],
            ),
            AIMessage(content="当前有 3 条低于安全库存，合计缺口 12 件。"),
        ]
    )
    async with chat_client(mcp_server, model) as chat:
        events = await chat.say("哪些件缺货了")
        session_id = events[0][1]["sessionId"]
        session = await chat.session(session_id)

    # 用户看到的：阶段从规划走到完成，工具卡片成功，答案里有数字
    phases = [data["phase"] for data in all_of(events, "phase")]
    assert phases[0] == "planning"
    assert phases[-1] == "result"
    tool_end = payload_of(events, "tool_end")
    assert tool_end["ok"] is True
    assert '"total":3' in str(tool_end["preview"])
    assert payload_of(events, "done")["answer"] == "当前有 3 条低于安全库存，合计缺口 12 件。"
    assert "approval" not in names(events)  # 只读不审批

    # 库里存的：一问一答，没有工具消息
    assert [message["role"] for message in session["messages"]] == ["user", "assistant"]
    assert session["turn_count"] == 1


# ---------------------------------------------------------------- 场景二：写操作审批


ORDER_ARGS = {
    "order_number": "PO20260601777",
    "lines": [{"part_id": 1, "quantity": 5, "unit_price": 120.0}],
    "create_by": "张三",
}


def order_model(answer: str) -> ScriptedChatModel:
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


async def test_scenario_approved_order_reaches_erp(mcp_server: FastMCP) -> None:
    """下单 → 停在审批 → 批准 → ERP 里真有这张单。"""
    async with chat_client(mcp_server, order_model("已为你创建订单，等待审核。")) as chat:
        started = await chat.say("给 1 号件下 5 个")
        session_id = started[0][1]["sessionId"]

        # 停下来等人：流里最后一帧是审批卡，没有 done
        approval = payload_of(started, "approval")
        assert approval["tool"] == "order_create"
        assert "done" not in names(started)
        assert await chat.order_count("PO20260601777") == 0  # 还没执行

        resumed = await chat.decide(session_id, approval["approvalId"], "approve")
        assert payload_of(resumed, "done")["answer"] == "已为你创建订单，等待审核。"

        assert await chat.order_count("PO20260601777") == 1
        session = await chat.session(session_id)
        assert [message["role"] for message in session["messages"]] == ["user", "assistant"]


async def test_scenario_rejected_order_changes_nothing(mcp_server: FastMCP) -> None:
    """拒绝之后 ERP 里必须查不到——审批的意义就是「不点就什么都不发生」。"""
    async with chat_client(mcp_server, order_model("好的，已取消。")) as chat:
        started = await chat.say("给 1 号件下 5 个")
        session_id = started[0][1]["sessionId"]
        approval = payload_of(started, "approval")

        resumed = await chat.decide(session_id, approval["approvalId"], "reject")

    assert payload_of(resumed, "done")["answer"] == "好的，已取消。"
    assert await chat.order_count("PO20260601777") == 0


# ---------------------------------------------------------------- 场景三：缺字段 → 补全 → 下单


async def test_scenario_missing_fields_then_order(mcp_server: FastMCP) -> None:
    """一句话信息不全：先给表单 → 用户补全 → 再下单 → 审批 → 落库。"""
    model = ScriptedChatModel(
        responses=[
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "name": "ask_missing_fields",
                        "args": {
                            "reason": "下单还缺数量",
                            "fields": [
                                {"name": "quantity", "label": "数量", "kind": "number"}
                            ],
                        },
                        "id": "c1",
                        "type": "tool_call",
                    }
                ],
            ),
            AIMessage(content="请先补一下数量。"),
            # 第二轮：用户补了数量之后，模型去下单
            AIMessage(
                content="",
                tool_calls=[
                    {"name": "order_create", "args": ORDER_ARGS, "id": "c2", "type": "tool_call"}
                ],
            ),
            AIMessage(content="已按 5 件下单，等待审核。"),
        ]
    )
    async with chat_client(mcp_server, model) as chat:
        first = await chat.say("给 1 号件下单")
        session_id = first[0][1]["sessionId"]

        form = payload_of(first, "tool_end")
        assert '"kind":"form"' in str(form["preview"])
        assert payload_of(first, "done")["answer"] == "请先补一下数量。"

        # 用户填完表单，前端把它拼成一句话发回来
        second = await chat.say("补充信息——数量：5", session_id)
        approval = payload_of(second, "approval")
        await chat.decide(session_id, approval["approvalId"], "approve")

    assert await chat.order_count("PO20260601777") == 1


# ---------------------------------------------------------------- 跨场景的一致性


async def test_scenario_history_lists_the_conversation(mcp_server: FastMCP) -> None:
    """聊完能在历史里找到它——标题就是第一句提问。"""
    model = ScriptedChatModel(
        responses=[
            AIMessage(
                content="",
                tool_calls=[
                    {"name": "inventory_warning", "args": {}, "id": "c1", "type": "tool_call"}
                ],
            ),
            AIMessage(content="当前有 3 条低于安全库存。"),
        ]
    )
    async with chat_client(mcp_server, model) as chat:
        await chat.say("哪些件缺货了")
        response = await chat.http.get("/api/sessions")
        listing = response.json()

    assert listing["total"] == 1
    assert listing["records"][0]["title"] == "哪些件缺货了"
    assert listing["records"][0]["turn_count"] == 1


async def test_scenario_tool_counts_are_visible_to_the_ui(mcp_server: FastMCP) -> None:
    """done 里的 toolCalls 与工具卡片数量一致——前端用它显示「查了 N 次」。"""
    model = ScriptedChatModel(
        responses=[
            AIMessage(
                content="",
                tool_calls=[
                    {"name": "part_query", "args": {"id": 1}, "id": "c1", "type": "tool_call"},
                    {
                        "name": "inventory_check",
                        "args": {"part_id": 1},
                        "id": "c2",
                        "type": "tool_call",
                    },
                ],
            ),
            AIMessage(content="1 号件库存 8 件，安全库存 8 件。"),
        ]
    )
    async with chat_client(mcp_server, model) as chat:
        events = await chat.say("1 号件库存够吗")

    assert len(all_of(events, "tool_start")) == 2
    assert payload_of(events, "done")["toolCalls"] == 2
