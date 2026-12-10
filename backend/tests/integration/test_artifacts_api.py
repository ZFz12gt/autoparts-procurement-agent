"""文档工具的端到端路径：模型调工具 → 流里拿到下载地址 → 真能下回来。

为什么这条链路值得单独测：工具「成功」不代表用户「拿得到」。中间还隔着
信封序列化、SSE 预览截断、下载路由的 Content-Disposition —— 任何一处断了，
模型会说「已生成报告」，用户点不动。
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import httpx
import pytest
from fastmcp import FastMCP
from langchain_core.messages import AIMessage

from autoparts.api.app import create_app
from autoparts.api.session import InMemoryConversationStore
from fakes import ScriptedChatModel

DOC_ARGS: dict[str, Any] = {
    "title": "6 月采购分析",
    "content": "本月采购额 2119 元，共 3 张订单。",
    "format": "markdown",
}


@asynccontextmanager
async def api(mcp_server: FastMCP, model: ScriptedChatModel) -> AsyncIterator[httpx.AsyncClient]:
    app = create_app(tool_source=mcp_server, model=model, store=InMemoryConversationStore())
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://api.test") as client:
            yield client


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


def doc_model(
    tool_name: str = "generate_document", args: dict[str, Any] | None = None
) -> ScriptedChatModel:
    return ScriptedChatModel(
        responses=[
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "name": tool_name,
                        "args": args or DOC_ARGS,
                        "id": "c1",
                        "type": "tool_call",
                    }
                ],
            ),
            AIMessage(content="报告已生成，点下载即可。"),
        ]
    )


async def download_url_of(client: httpx.AsyncClient, model: ScriptedChatModel) -> str:
    async with client.stream("POST", "/api/chat", json={"message": "出一份采购分析报告"}) as r:
        assert r.status_code == 200
        events = await read_events(r)

    tool_end = next(data for name, data in events if name == "tool_end")
    assert tool_end["ok"] is True
    payload = json.loads(tool_end["preview"])
    return str(payload["data"]["artifact"]["downloadUrl"])


async def test_generated_document_can_be_downloaded(mcp_server: FastMCP) -> None:
    async with api(mcp_server, doc_model()) as client:
        url = await download_url_of(client, doc_model())
        response = await client.get(url)

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/markdown")
    assert response.content.decode("utf-8").startswith("# 6 月采购分析")
    # 中文文件名要走 RFC 5987，直接写 header 会在浏览器里变乱码
    assert "filename*=UTF-8''" in response.headers["content-disposition"]


async def test_artifact_list_shows_the_new_file(mcp_server: FastMCP) -> None:
    async with api(mcp_server, doc_model()) as client:
        await download_url_of(client, doc_model())
        listing = (await client.get("/api/artifacts")).json()

    assert listing["total"] == 1
    assert listing["records"][0]["filename"].endswith(".md")
    assert listing["records"][0]["size"] > 0


async def test_table_report_generates_csv(mcp_server: FastMCP) -> None:
    args = {
        "title": "供应商报价对比",
        "columns": ["供应商", "单价"],
        "rows": [["泰明顿", "120"], ["恒达", "98"]],
        "format": "csv",
    }
    async with api(mcp_server, doc_model("generate_table_report", args)) as client:
        url = await download_url_of(client, doc_model("generate_table_report", args))
        response = await client.get(url)

    assert response.headers["content-type"].startswith("text/csv")
    assert response.content.decode("utf-8").splitlines()[0] == "供应商,单价"


async def test_missing_artifact_returns_a_clear_error(mcp_server: FastMCP) -> None:
    async with api(mcp_server, doc_model()) as client:
        response = await client.get("/api/artifacts/not-a-real-id")

    assert response.status_code == 409
    assert "不存在" in response.json()["error"]["message"]
    assert response.json()["error"]["hint"]


async def test_unsafe_format_returns_a_failure_envelope(mcp_server: FastMCP) -> None:
    """模型要 PDF 时不能悄悄存成 markdown：要在工具结果里看到失败与 hint。

    失败走信封而不是打死回合：模型读到 hint 还能换个格式再试一次（见 ToolErrorMiddleware）。
    """
    args = {**DOC_ARGS, "format": "pdf"}
    async with api(mcp_server, doc_model(args=args)) as client:
        response = await client.post("/api/chat", json={"message": "导出 PDF"})

    assert response.status_code == 200
    events = await read_events(response)
    tool_end = next(data for name, data in events if name == "tool_end")
    assert tool_end["ok"] is False
    payload = json.loads(tool_end["preview"])
    assert payload["error_type"] == "param"
    assert "格式" in payload["message"]
    assert payload["hint"]
    # 回合照常收尾：模型还有机会换个格式重来
    assert any(name == "done" for name, _ in events)


@pytest.mark.parametrize("fmt", ["html", "json", "text", "csv"])
async def test_every_supported_format_renders(mcp_server: FastMCP, fmt: str) -> None:
    content = {
        "csv": "型号,数量\n刹车片,5",
        "json": '{"total": 3}',
        "html": "<p>正文</p>",
        "text": "要点一",
    }[fmt]
    args = {"title": f"导出_{fmt}", "content": content, "format": fmt}
    async with api(mcp_server, doc_model(args=args)) as client:
        url = await download_url_of(client, doc_model(args=args))
        response = await client.get(url)

    assert response.status_code == 200
    assert len(response.content) > 0
