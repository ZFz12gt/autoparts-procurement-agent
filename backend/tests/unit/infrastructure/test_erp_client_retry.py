"""写请求不重试：POST/PUT 没有幂等键，重发就是重复落库。

真实事故：入库请求超时 → 客户端重试两次 → 库存 +300；建单第一次已成功、
第二次撞 409 → 工具回「订单号已存在」，模型以为没建成，又下一张。
"""

from __future__ import annotations

import httpx
import pytest

from autoparts.infrastructure.erp.client import ErpClient
from autoparts.shared.errors import InfrastructureError


class CountingTransport(httpx.AsyncBaseTransport):
    """记录每个请求，并永远用给定的方式失败。"""

    def __init__(self, fail: str) -> None:
        self.calls: list[str] = []
        self._fail = fail

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        self.calls.append(request.method)
        if self._fail == "timeout":
            raise httpx.ConnectTimeout("boom", request=request)
        return httpx.Response(503, json={"code": 503, "message": "boom"})


def _client(transport: CountingTransport) -> ErpClient:
    return ErpClient(
        "http://erp.test",
        max_retries=2,
        backoff=0,
        client=httpx.AsyncClient(base_url="http://erp.test", transport=transport),
    )


@pytest.mark.parametrize(
    ("method", "call"),
    [
        ("GET", lambda c: c.get("/api/parts/page")),
        ("POST", lambda c: c.post("/api/inventory/inbound", payload={"id": 1})),
        ("PUT", lambda c: c.put("/api/orders/status/1", payload={"status": 2})),
    ],
)
@pytest.mark.parametrize("fail", ["timeout", "503"])
async def test_only_get_is_retried(method: str, call: object, fail: str) -> None:
    transport = CountingTransport(fail)
    client = _client(transport)

    with pytest.raises(InfrastructureError):
        await call(client)  # type: ignore[operator]

    expected = 3 if method == "GET" else 1
    assert transport.calls == [method] * expected
