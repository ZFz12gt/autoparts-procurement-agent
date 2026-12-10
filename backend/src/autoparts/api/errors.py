"""把异常翻成 HTTP 响应：整个 API 层唯一的 ``except`` 位置之一。

规则只有一条：``AppError`` 自带 ``http_status`` 与 ``to_dict()``，照搬即可；
其余异常一律 500 且**不回显内部信息**（栈、SQL、路径都是给攻击者的线索），
只给一个可对照日志的 request_id。
"""

from __future__ import annotations

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from ..shared.errors import AppError, InfrastructureError
from ..shared.log import get_logger

__all__ = ["install_error_handlers"]

logger = get_logger(__name__)


def install_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(AppError)
    async def _app_error(_: Request, exc: AppError) -> JSONResponse:
        return JSONResponse(status_code=exc.http_status, content={"error": exc.to_dict()})

    @app.exception_handler(Exception)
    async def _unexpected(_: Request, exc: Exception) -> JSONResponse:
        # 边界：这里必须吞掉异常，但必须留下完整堆栈——否则线上只剩一句 500
        logger.exception("unhandled error: %s", exc)
        error = InfrastructureError("服务内部错误", hint="请附上 request_id 反馈，我们会查日志")
        return JSONResponse(status_code=500, content={"error": error.to_dict()})
