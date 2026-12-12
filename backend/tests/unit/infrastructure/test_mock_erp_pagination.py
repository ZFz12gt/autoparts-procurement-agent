"""假 ERP 的分页上限必须和 MCP 工具层用同一个数。

真实事故：工具按 MCP_MAX_PAGE_SIZE（默认 100）校验，假 ERP 每个分页端点写死 le=50，
于是 size=100 通过工具校验、在这里收到 422，模型按 hint 改参数重试，
51..100 这个区间永远过不去。
"""

from __future__ import annotations

import httpx

from autoparts.infrastructure.mock_erp.app import create_app
from autoparts.settings import get_settings


async def _call_page(size: int) -> httpx.Response:
    app = create_app()
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://erp.test") as client:
        return await client.get("/api/parts/page", params={"size": size})


async def test_mock_erp_accepts_the_configured_max_page_size() -> None:
    limit = get_settings().mcp_max_page_size

    response = await _call_page(limit)

    assert response.status_code == 200, response.text
    assert response.json()["data"]["size"] == limit


async def test_mock_erp_still_rejects_more_than_the_limit() -> None:
    limit = get_settings().mcp_max_page_size

    response = await _call_page(limit + 1)

    assert response.status_code == 400
