"""联网工具：解析、内网拦截、截断。

用假网络（注入 fetcher），所以这些用例不需要真的上网——但覆盖的是真会出事的路径。
"""

from __future__ import annotations

import json
from typing import Any

import pytest

from autoparts.agent.web import (
    MAX_TEXT,
    fetch_tool,
    parse_hits,
    plain_text,
    search_tool,
)
from autoparts.shared.errors import ParamError

SEARCH_HTML = """
<div class="result">
  <a href="https://example.com/a" class="result__a">博世<b>刹车片</b>型号对照</a>
  <a class="result__snippet" href="https://example.com/a">博世刹车片常见型号有 …</a>
</div>
<div class="result">
  <a href="https://example.com/b" class="result__a">采购公告</a>
  <a class="result__snippet" href="https://example.com/b">某公司发布采购公告</a>
</div>
"""

PAGE = (
    "<html><head><style>.x{}</style></head><body>"
    "<h1>标题</h1><script>alert(1)</script><p>正文一段。</p></body></html>"
)


def fake_network(status: int = 200, body: str = "") -> Any:
    calls: list[str] = []

    async def get(url: str) -> tuple[int, str]:
        calls.append(url)
        return status, body

    return get, calls


def test_plain_text_drops_scripts_and_tags() -> None:
    text = plain_text(PAGE)

    assert "alert(1)" not in text
    assert "<p>" not in text
    assert "正文一段。" in text


def test_parse_hits_extracts_title_url_snippet() -> None:
    hits = parse_hits(SEARCH_HTML)

    assert [hit.title for hit in hits] == ["博世 刹车片 型号对照", "采购公告"]
    assert hits[0].url == "https://example.com/a"
    assert hits[0].snippet.startswith("博世刹车片")


async def test_search_returns_results() -> None:
    get, calls = fake_network(body=SEARCH_HTML)
    tool = search_tool(get)

    payload = json.loads(await tool.ainvoke({"query": "博世 刹车片", "max_results": 2}))

    assert payload["ok"] is True
    assert len(payload["data"]["results"]) == 2
    assert "html.duckduckgo.com" in calls[0]


async def test_search_without_results_says_so() -> None:
    get, _ = fake_network(body="<html>nothing</html>")
    tool = search_tool(get)

    payload = json.loads(await tool.ainvoke({"query": "不存在的型号"}))

    assert payload["data"]["results"] == []
    assert "没有搜到" in payload["data"]["hint"]


async def test_empty_query_is_rejected() -> None:
    tool = search_tool(fake_network()[0])

    with pytest.raises(ParamError):
        await tool.ainvoke({"query": "   "})


async def test_fetch_rejects_private_addresses() -> None:
    """SSRF 的经典路径：让服务端去请求内网元数据接口。"""
    tool = fetch_tool(fake_network()[0])

    targets = (
        "http://127.0.0.1/admin",
        "http://169.254.169.254/latest/meta-data",
        "file:///etc/passwd",
    )
    for url in targets:
        with pytest.raises(ParamError):
            await tool.ainvoke({"url": url})


async def test_fetch_returns_trimmed_text() -> None:
    get, _ = fake_network(body=PAGE)
    tool = fetch_tool(get)

    payload = json.loads(await tool.ainvoke({"url": "https://example.com/page"}))

    assert payload["data"]["text"].startswith("标题")
    assert payload["data"]["truncated"] is False


async def test_long_page_is_truncated() -> None:
    get, _ = fake_network(body="<p>" + "字" * (MAX_TEXT + 500) + "</p>")
    tool = fetch_tool(get)

    payload = json.loads(await tool.ainvoke({"url": "https://example.com/long"}))

    assert len(payload["data"]["text"]) <= MAX_TEXT
    assert payload["data"]["truncated"] is True


async def test_fetch_honours_an_explicit_max_chars() -> None:
    get, _ = fake_network(body="<p>" + "字" * 500 + "</p>")
    tool = fetch_tool(get)

    payload = json.loads(await tool.ainvoke({"url": "https://example.com/long", "max_chars": 100}))

    assert len(payload["data"]["text"]) == 100
    assert payload["data"]["truncated"] is True


async def test_fetch_clamps_a_silly_max_chars() -> None:
    """模型给个负数或天文数字时不能炸，也不能真把整站搬回来。"""
    get, _ = fake_network(body="<p>" + "字" * 500 + "</p>")
    tool = fetch_tool(get)

    tiny = json.loads(await tool.ainvoke({"url": "https://example.com/a", "max_chars": -5}))
    huge = json.loads(await tool.ainvoke({"url": "https://example.com/b", "max_chars": 10**9}))

    assert len(tiny["data"]["text"]) == 1
    assert len(huge["data"]["text"]) == 500


async def test_http_error_becomes_a_failure_envelope() -> None:
    get, _ = fake_network(status=404, body="not found")
    tool = fetch_tool(get)

    payload = json.loads(await tool.ainvoke({"url": "https://example.com/missing"}))

    assert payload["ok"] is False
    assert "404" in payload["message"]
    assert payload["hint"]
