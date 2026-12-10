"""仓储公共件：ERP 信封解包与「查不到」的语义。

ERP 的统一信封是 ``{code, message, data}``，code 的成功/失败已由客户端判定过，
这里只负责把 ``data`` 取出来——只在一个地方做，避免每个仓储各写一遍 ``body["data"]``
然后在某个接口上忘了。
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from ...shared.errors import BusinessError
from .client import ErpClient

__all__ = ["get_or_none", "unwrap"]


def unwrap(body: Mapping[str, Any]) -> Any:
    """取信封里的 data；不套信封的接口原样返回。"""
    return body.get("data", body)


async def get_or_none(client: ErpClient, path: str) -> Any:
    """单对象查询：404 视为「不存在」，返回 None；其他错误照常上抛。

    只对单对象查询做这个转换。列表查询遇到 404 说明路径配错了，那是 bug，
    不能悄悄变成「没有数据」。
    """
    try:
        body = await client.get(path)
    except BusinessError as exc:
        if exc.context.get("status") == 404:
            return None
        raise
    return unwrap(body) or None
