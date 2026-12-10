"""ERP HTTP 客户端测试（respx 模拟网络，不打真实请求）。

重点不是「200 能解析」，而是失败怎么分类：
参数错重试无意义、5xx 该重试、鉴权失败告诉人别重试、ERP 用 200 包着业务失败也必须识别。
"""

from __future__ import annotations

import httpx
import pytest
import respx

from autoparts.infrastructure.erp.client import ErpClient
from autoparts.shared.errors import BusinessError, InfrastructureError, ParamError

BASE = "http://erp.test"


@pytest.fixture
async def client() -> ErpClient:
    erp = ErpClient(BASE, timeout=1.0, max_retries=2, backoff=0)
    try:
        yield erp
    finally:
        await erp.aclose()


# ---------------------------------------------------------------- 成功路径


@respx.mock
async def test_get_returns_parsed_body(client: ErpClient) -> None:
    route = respx.get(f"{BASE}/api/parts/get/1").mock(
        return_value=httpx.Response(200, json={"code": 200, "data": {"id": 1}})
    )

    body = await client.get("/api/parts/get/1")

    assert body["data"] == {"id": 1}
    assert route.called


@respx.mock
async def test_query_params_and_json_payload(client: ErpClient) -> None:
    get_route = respx.get(f"{BASE}/api/orders/page").mock(
        return_value=httpx.Response(200, json={"code": 200, "data": {}})
    )
    post_route = respx.post(f"{BASE}/api/orders/create").mock(
        return_value=httpx.Response(200, json={"code": 200, "data": {"id": 9}})
    )

    await client.get("/api/orders/page", params={"current": 1, "size": 10})
    await client.post("/api/orders/create", payload={"orderNumber": "PO20260101001"})

    assert get_route.calls[0].request.url.params["size"] == "10"
    assert b"PO20260101001" in post_route.calls[0].request.content


@respx.mock
async def test_success_codes_zero_and_two_hundred_are_both_ok(client: ErpClient) -> None:
    respx.get(f"{BASE}/a").mock(return_value=httpx.Response(200, json={"code": 0}))
    respx.get(f"{BASE}/b").mock(return_value=httpx.Response(200, json={"code": 200}))

    assert await client.get("/a") == {"code": 0}
    assert await client.get("/b") == {"code": 200}


@respx.mock
async def test_missing_code_field_is_treated_as_success(client: ErpClient) -> None:
    """老接口不套信封，直接返回数据，不能因此报错。"""
    respx.get(f"{BASE}/plain").mock(return_value=httpx.Response(200, json={"id": 3}))
    assert await client.get("/plain") == {"id": 3}


# ---------------------------------------------------------------- 错误分类


@respx.mock
async def test_400_is_param_error_and_not_retried(client: ErpClient) -> None:
    route = respx.get(f"{BASE}/bad").mock(
        return_value=httpx.Response(400, json={"message": "quantity 必须是正整数"})
    )

    with pytest.raises(ParamError) as excinfo:
        await client.get("/bad")

    assert "quantity 必须是正整数" in excinfo.value.message
    assert route.call_count == 1  # 参数错了重试一万次也还是错


@respx.mock
async def test_422_is_param_error(client: ErpClient) -> None:
    respx.post(f"{BASE}/create").mock(
        return_value=httpx.Response(422, json={"message": "字段格式错"})
    )
    with pytest.raises(ParamError):
        await client.post("/create", payload={})


@respx.mock
async def test_404_is_business_error(client: ErpClient) -> None:
    route = respx.get(f"{BASE}/missing").mock(
        return_value=httpx.Response(404, json={"message": "零部件不存在"})
    )
    with pytest.raises(BusinessError, match="零部件不存在"):
        await client.get("/missing")
    assert route.call_count == 1


@respx.mock
async def test_409_is_business_error(client: ErpClient) -> None:
    respx.post(f"{BASE}/create").mock(
        return_value=httpx.Response(409, json={"message": "订单号已存在"})
    )
    with pytest.raises(BusinessError, match="订单号已存在"):
        await client.post("/create", payload={})


@respx.mock
async def test_401_is_infrastructure_error_without_retry(client: ErpClient) -> None:
    """鉴权失败是配置问题，重试无效，hint 必须告诉人而不是让模型再试一次。"""
    route = respx.get(f"{BASE}/secure").mock(return_value=httpx.Response(401))
    with pytest.raises(InfrastructureError) as excinfo:
        await client.get("/secure")

    assert excinfo.value.hint
    assert route.call_count == 1


# ---------------------------------------------------------------- 重试


@respx.mock
async def test_5xx_is_retried_then_succeeds(client: ErpClient) -> None:
    route = respx.get(f"{BASE}/flaky").mock(
        side_effect=[
            httpx.Response(500),
            httpx.Response(502),
            httpx.Response(200, json={"code": 200, "data": {"ok": True}}),
        ]
    )

    body = await client.get("/flaky")

    assert body["data"] == {"ok": True}
    assert route.call_count == 3


@respx.mock
async def test_5xx_exhausts_retries(client: ErpClient) -> None:
    route = respx.get(f"{BASE}/down").mock(
        return_value=httpx.Response(503, json={"message": "维护中"})
    )

    with pytest.raises(InfrastructureError) as excinfo:
        await client.get("/down")

    assert route.call_count == 3  # 首次 + 2 次重试
    assert "已重试 2 次" in excinfo.value.message


@respx.mock
async def test_timeout_is_retried_then_reported(client: ErpClient) -> None:
    route = respx.get(f"{BASE}/slow").mock(side_effect=httpx.ConnectTimeout("timed out"))

    with pytest.raises(InfrastructureError):
        await client.get("/slow")

    assert route.call_count == 3


@respx.mock
async def test_connection_error_is_normalized(client: ErpClient) -> None:
    respx.get(f"{BASE}/unreachable").mock(side_effect=httpx.ConnectError("connection refused"))

    with pytest.raises(InfrastructureError):  # 不是裸的 httpx 异常
        await client.get("/unreachable")


@respx.mock
async def test_retry_can_be_disabled() -> None:
    erp = ErpClient(BASE, max_retries=0, backoff=0)
    route = respx.get(f"{BASE}/once").mock(return_value=httpx.Response(500))
    try:
        with pytest.raises(InfrastructureError):
            await erp.get("/once")
        assert route.call_count == 1
    finally:
        await erp.aclose()


# ---------------------------------------------------------------- 响应体异常


@respx.mock
async def test_business_code_inside_http_200_is_not_success(client: ErpClient) -> None:
    """ERP 有时 HTTP 200 但 body 里 code=409，这种绝不能当成成功。"""
    respx.post(f"{BASE}/create").mock(
        return_value=httpx.Response(200, json={"code": 409, "message": "订单号冲突"})
    )
    with pytest.raises(BusinessError, match="订单号冲突"):
        await client.post("/create", payload={})


@respx.mock
async def test_business_code_400_inside_body_is_param_error(client: ErpClient) -> None:
    respx.post(f"{BASE}/create").mock(
        return_value=httpx.Response(200, json={"code": 400, "message": "数量必须 > 0"})
    )
    with pytest.raises(ParamError, match="数量必须 > 0"):
        await client.post("/create", payload={})


@respx.mock
async def test_non_json_response_is_infrastructure_error(client: ErpClient) -> None:
    respx.get(f"{BASE}/html").mock(
        return_value=httpx.Response(200, text="<html>gateway</html>")
    )
    with pytest.raises(InfrastructureError, match="不是 JSON"):
        await client.get("/html")


@respx.mock
async def test_json_array_response_is_rejected(client: ErpClient) -> None:
    respx.get(f"{BASE}/array").mock(return_value=httpx.Response(200, json=[1, 2, 3]))
    with pytest.raises(InfrastructureError, match="JSON 对象"):
        await client.get("/array")


@respx.mock
async def test_error_body_without_message_falls_back_to_text(client: ErpClient) -> None:
    respx.get(f"{BASE}/plain-error").mock(return_value=httpx.Response(400, text="bad request"))
    with pytest.raises(ParamError, match="bad request"):
        await client.get("/plain-error")


# ---------------------------------------------------------------- 生命周期


@respx.mock
async def test_context_manager_closes_owned_client() -> None:
    async with ErpClient(BASE, backoff=0) as erp:
        respx.get(f"{BASE}/ping").mock(return_value=httpx.Response(200, json={"code": 0}))
        assert await erp.get("/ping") == {"code": 0}
    assert erp._client.is_closed


async def test_external_client_is_not_closed() -> None:
    """传入的 httpx client 由调用方负责关闭，客户端不能替别人做决定。"""
    external = httpx.AsyncClient(base_url=BASE)
    erp = ErpClient(BASE, client=external)
    await erp.aclose()
    assert external.is_closed is False
    await external.aclose()


@respx.mock
async def test_put_is_supported(client: ErpClient) -> None:
    route = respx.put(f"{BASE}/api/orders/1").mock(
        return_value=httpx.Response(200, json={"code": 200, "data": {"id": 1}})
    )

    body = await client.put("/api/orders/1", payload={"orderNumber": "PO20260101001"})

    assert body["data"] == {"id": 1}
    assert route.calls[0].request.method == "PUT"


@respx.mock
async def test_backoff_is_applied_between_retries(monkeypatch: pytest.MonkeyPatch) -> None:
    """退避时间必须真的作用在重试之间，否则一个抖动就会把 ERP 打穿。"""
    slept: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        slept.append(seconds)

    monkeypatch.setattr("autoparts.infrastructure.erp.client.asyncio.sleep", fake_sleep)
    erp = ErpClient(BASE, max_retries=2, backoff=0.5)
    respx.get(f"{BASE}/backoff").mock(
        side_effect=[
            httpx.Response(500),
            httpx.Response(500),
            httpx.Response(200, json={"code": 0}),
        ]
    )
    try:
        await erp.get("/backoff")
    finally:
        await erp.aclose()

    assert slept == [0.5, 1.0]  # 指数退避


@respx.mock
async def test_error_body_without_message_field_uses_whole_body(client: ErpClient) -> None:
    respx.get(f"{BASE}/odd-error").mock(
        return_value=httpx.Response(400, json={"error": "invalid part"})
    )
    with pytest.raises(ParamError, match="invalid part"):
        await client.get("/odd-error")


@respx.mock
async def test_error_body_that_is_a_json_array_is_still_reported(client: ErpClient) -> None:
    """网关有时用 JSON 数组返回校验错误，不能因此把 message 丢掉。"""
    respx.get(f"{BASE}/array-error").mock(
        return_value=httpx.Response(400, json=[{"field": "quantity", "msg": "invalid"}])
    )
    with pytest.raises(ParamError, match="quantity"):
        await client.get("/array-error")
