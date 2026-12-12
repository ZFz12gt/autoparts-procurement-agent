"""ERP HTTP 客户端：只负责传输与错误归一。

职责边界：
- 管：URL 拼接、超时、重试、把 HTTP/ERP 响应归一成 ``shared.errors`` 里的三类异常、
  返回已解析的 dict。
- 不管：字段含义、领域实体转换（那是 mappers 的事）、业务分支（那是 repository 的事）。

重试策略刻意写得很保守：
- **只有 GET 重试**。POST/PUT 没有幂等键，重发一次就是再入库一次、再建一张单；
  超时也绝不重试——「超时」和「没执行」是两回事，ERP 那边可能已经落库了。
- 对网络错误和 5xx 重试，4xx 一律不重试（参数错了重试一万次也还是错）；
- 退避时间可注入（测试里传 0），不引第三方重试库——这段逻辑只有 15 行，
  引一个库反而要多读一份文档。
"""

from __future__ import annotations

import asyncio
from typing import Any

import httpx

from ...shared.errors import AppError, BusinessError, InfrastructureError, ParamError
from ...shared.log import get_logger

__all__ = ["ErpClient"]

logger = get_logger("autoparts.infra.erp")

#: 幂等或可安全重试的失败：网络层 + 5xx + 限流
_RETRYABLE_STATUS = frozenset({429, 500, 502, 503, 504})

#: ERP 业务码的成功值（不同接口既用 0 也用 200）
_OK_CODES = frozenset({0, 200})


def _classify_code(code: int) -> type[AppError]:
    """把 ERP 的业务码翻成我们的四类异常。

    HTTP 404/409 与 ERP 自带的 code=404/409 走同一套规则：同一个语义不该因为
    它出现在 header 还是 body 里就有两种处理方式。
    """
    if code in (400, 422):
        return ParamError
    if code in (401, 403, 405, 429):
        # 鉴权/方法/限流都不是模型能修的，归到 system 让它别再重试改参数
        return InfrastructureError
    if code >= 500:
        return InfrastructureError
    return BusinessError


class ErpClient:
    """ERP 后端的异步 HTTP 客户端。"""

    def __init__(
        self,
        base_url: str,
        *,
        timeout: float = 15.0,
        max_retries: int = 2,
        backoff: float = 0.2,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._max_retries = max(0, max_retries)
        self._backoff = backoff
        self._client = client or httpx.AsyncClient(base_url=self._base_url, timeout=timeout)
        self._owns_client = client is None

    # ---------- 生命周期 ----------
    @property
    def base_url(self) -> str:
        """所连接的 ERP 根地址（诊断工具与日志都会用到）。"""
        return self._base_url

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    async def __aenter__(self) -> ErpClient:
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        await self.aclose()

    # ---------- 公开方法 ----------
    async def get(self, path: str, *, params: dict[str, Any] | None = None) -> dict[str, Any]:
        return await self._request("GET", path, params=params)

    async def post(self, path: str, *, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        return await self._request("POST", path, payload=payload)

    async def put(self, path: str, *, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        return await self._request("PUT", path, payload=payload)

    # ---------- 内部 ----------
    async def _request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        payload: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        last_error: Exception | None = None
        # 写请求不重试：ERP 的 POST/PUT 没有幂等键，重发就会重复落库。
        max_retries = self._max_retries if method.upper() == "GET" else 0

        for attempt in range(max_retries + 1):
            if attempt and self._backoff:
                await asyncio.sleep(self._backoff * 2 ** (attempt - 1))
            try:
                response = await self._client.request(method, path, params=params, json=payload)
            except httpx.TimeoutException as exc:
                last_error = exc
                logger.warning(
                    "erp request timed out", method=method, path=path, attempt=attempt + 1
                )
                continue
            except httpx.HTTPError as exc:
                last_error = exc
                logger.warning(
                    "erp request failed",
                    method=method,
                    path=path,
                    attempt=attempt + 1,
                    error=type(exc).__name__,
                )
                continue

            if response.status_code in _RETRYABLE_STATUS and attempt < max_retries:
                last_error = httpx.HTTPStatusError(
                    f"ERP 返回 {response.status_code}", request=response.request, response=response
                )
                logger.warning(
                    "erp retryable status",
                    method=method,
                    path=path,
                    status=response.status_code,
                    attempt=attempt + 1,
                )
                continue

            return self._handle_response(response, method, path, attempts=attempt + 1)

        raise InfrastructureError(
            f"ERP 请求失败（{method} {path}，已尝试 {max_retries + 1} 次）："
            f"{type(last_error).__name__}: {last_error}",
            context={"method": method, "path": path},
        )

    def _handle_response(
        self, response: httpx.Response, method: str, path: str, *, attempts: int
    ) -> dict[str, Any]:
        if response.status_code >= 400:
            self._raise_for_status(response, method, path, attempts=attempts)

        try:
            body = response.json()
        except ValueError as exc:
            raise InfrastructureError(
                f"ERP 返回的不是 JSON（{method} {path}）",
                hint="检查 ERP 网关是否把请求转发到了错误的服务",
                context={"status": response.status_code},
            ) from exc

        if not isinstance(body, dict):
            raise InfrastructureError(
                f"ERP 响应结构异常：期望 JSON 对象，收到 {type(body).__name__}",
                hint="检查 MCP/ERP 版本是否匹配",
            )

        self._raise_for_business_code(body, method, path)
        return body

    def _raise_for_status(
        self, response: httpx.Response, method: str, path: str, *, attempts: int
    ) -> None:
        message = self._backend_message(response)
        error_class = _classify_code(response.status_code)
        retried = f"（已重试 {attempts - 1} 次）" if attempts > 1 else ""
        logger.warning(
            "erp error response",
            method=method,
            path=path,
            status=response.status_code,
            attempts=attempts,
            error_class=error_class.__name__,
        )
        raise error_class(
            f"ERP {response.status_code}（{method} {path}）：{message}{retried}",
            context={"status": response.status_code, "path": path, "attempts": attempts},
        )

    def _raise_for_business_code(self, body: dict[str, Any], method: str, path: str) -> None:
        """ERP 有时 HTTP 200 但 body 里 code 表示失败，这种也不能当成成功。"""
        raw_code = body.get("code")
        if raw_code is None or not isinstance(raw_code, int) or raw_code in _OK_CODES:
            return
        message = str(body.get("message") or "未知业务错误")
        error_class = _classify_code(raw_code)
        raise error_class(
            f"ERP 业务错误 {raw_code}（{method} {path}）：{message}",
            context={"code": raw_code, "path": path},
        )

    @staticmethod
    def _backend_message(response: httpx.Response) -> str:
        """优先取 ERP 自己的 message，取不到再退回响应文本（截断，别把 HTML 塞进上下文）。"""
        try:
            body = response.json()
        except ValueError:
            return response.text[:300] or "<空响应>"
        if isinstance(body, dict):
            message = body.get("message")
            if message:
                return str(message)[:300]
        return str(body)[:300]
