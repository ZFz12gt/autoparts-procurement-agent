"""MCP 工具的统一返回信封 + 输出预算。

为什么需要信封：23 个工具如果各自拼 JSON，模型看到的就是 23 种结构——有的把错误
塞进 data、有的直接返回字符串、有的抛异常。模型没法形成稳定预期，只能靠猜。

三层约定：

1. **只有一个出口**。工具只写业务逻辑并返回 ``ToolResult``，序列化、异常归一、
   日志计时全在装饰器里，业务代码里不会出现 ``json.dumps``。
2. **错误分三类**（沿用 ``shared.errors``）：``param`` 模型自己能改 /
   ``business`` 业务拒绝 / ``system`` 传输或内部故障。``hint`` 是模型唯一的决策入口。
3. **输出预算**。超预算先压行数、再截长字符串、最后一层给首尾预览，
   任何一层都不破坏 JSON 结构，并且都塞一条 ``hint`` 告诉模型「还有数据、去翻页」。
   没有 hint 的截断等于让模型以为查完了。

预算不放进环境变量：它是产品决策而不是部署参数，改它必须走 code review。
"""

from __future__ import annotations

import logging
import re
import time
from collections.abc import Callable, Coroutine
from dataclasses import dataclass
from functools import wraps
from inspect import signature
from typing import Any

from pydantic import BaseModel, ConfigDict

from .errors import AppError, ErrorType, describe

__all__ = [
    "DEFAULT_BUDGET",
    "TRUNCATE_HINT",
    "Budget",
    "ToolResult",
    "envelope",
    "estimate_tokens",
    "fit",
    "serialize",
]

logger = logging.getLogger("autoparts.tool")

_ROWS_KEYS = ("records", "list", "rows", "items")

_CJK = re.compile(r"[\u3400-\u9fff\uf900-\ufaff\u3000-\u303f\uff00-\uffef]")

TRUNCATE_HINT = "结果已截断：用对应的 *_page 翻页，或缩小查询条件取剩余数据；不要假设已看到全部"


class ToolResult(BaseModel):
    """所有 MCP 工具的唯一返回结构。空字段在序列化时被丢掉。"""

    model_config = ConfigDict(extra="forbid")

    ok: bool
    code: int = 0
    error_type: ErrorType | None = None
    message: str | None = None
    hint: str | None = None
    data: Any = None
    meta: dict[str, Any] | None = None

    # ---------- 构造 ----------
    @classmethod
    def success(cls, data: Any = None, *, meta: dict[str, Any] | None = None) -> ToolResult:
        return cls(ok=True, data=data, meta=_with_returned(data, meta))

    @classmethod
    def failure(cls, error: AppError) -> ToolResult:
        payload = error.to_dict()
        return cls(
            ok=False,
            code=error.http_status,
            error_type=error.error_type,
            message=payload.get("message"),
            hint=payload.get("hint"),
            meta=payload.get("context"),
        )

    @classmethod
    def unexpected(cls, exc: BaseException) -> ToolResult:
        payload = describe(exc)
        return cls(
            ok=False,
            code=500,
            error_type="system",
            message=payload.get("message"),
            hint=payload.get("hint"),
        )


@dataclass(frozen=True, slots=True)
class Budget:
    """输出预算。按 token 估算是软上限，所以只用来兜底，不作为精确配额。"""

    max_tokens: int = 1500
    max_chars: int = 6000
    clip_string: int = 800


DEFAULT_BUDGET = Budget()


def serialize(result: ToolResult) -> str:
    """紧凑 JSON，去掉所有空字段。

    不做 indent：缩进和换行在中文内容上会白烧 30%~40% 的 token，而模型并不需要它。
    """
    return result.model_dump_json(exclude_none=True)


def estimate_tokens(text: str) -> int:
    """粗估 token：中日韩字符约 1.5 token/字，其余约 0.25 token/字符。

    不引第三方 tokenizer：这里只需要一个偏保守的量级判断，多一个依赖不划算。
    """
    cjk = len(_CJK.findall(text))
    return (cjk * 3) // 2 + (len(text) - cjk) // 4


# ---------------------------------------------------------------- 元信息


def _rows_key(data: Any) -> tuple[str | None, list[Any] | None]:
    if isinstance(data, dict):
        for key in _ROWS_KEYS:
            if isinstance(data.get(key), list):
                return key, data[key]
        return None, None
    if isinstance(data, list):
        return "", data
    return None, None


def _with_returned(data: Any, meta: dict[str, Any] | None) -> dict[str, Any] | None:
    """给模型「一共多少条」——比截断本身更重要，否则它不知道该不该翻页。"""
    _key, rows = _rows_key(data)
    if rows is None:
        return meta
    merged = dict(meta or {})
    merged.setdefault("returned", len(rows))
    if isinstance(data, dict):
        for field in ("total", "current", "size", "pages"):
            if data.get(field) is not None:
                merged.setdefault(field, data[field])
    return merged


# ---------------------------------------------------------------- 预算


def _within(result: ToolResult, budget: Budget) -> bool:
    text = serialize(result)
    return len(text) <= budget.max_chars and estimate_tokens(text) <= budget.max_tokens


def _truncated_hint(result: ToolResult) -> ToolResult:
    return result.model_copy(update={"hint": result.hint or TRUNCATE_HINT})


def _compress_rows(result: ToolResult, budget: Budget) -> ToolResult | None:
    """第一层降级：行数折半。保留结构，只丢掉一部分行。"""
    key, rows = _rows_key(result.data)
    if rows is None or len(rows) < 2:
        return None

    kept = len(rows)
    while kept > 1:
        kept //= 2
        trial = result.model_copy(deep=True)
        if key == "":
            trial.data = rows[:kept]
        else:
            trial.data = {**result.data, str(key): rows[:kept]}
        trial.meta = {
            **(result.meta or {}),
            "returned": kept,
            "truncated": True,
            "dropped": len(rows) - kept,
        }
        candidate = _truncated_hint(trial)
        if _within(candidate, budget):
            return candidate
    return None


def _clip_strings(value: Any, limit: int, counter: list[int]) -> Any:
    if isinstance(value, str):
        if len(value) <= limit:
            return value
        counter[0] += len(value) - limit
        return f"{value[:limit]}…(+{len(value) - limit}字符)"
    if isinstance(value, list):
        return [_clip_strings(item, limit, counter) for item in value]
    if isinstance(value, dict):
        return {key: _clip_strings(item, limit, counter) for key, item in value.items()}
    return value


def _clip(result: ToolResult, budget: Budget) -> ToolResult:
    """第二层降级：截超长字符串（通常是 description 这类字段）。"""
    counter = [0]
    clipped = result.model_copy(deep=True)
    clipped.data = _clip_strings(clipped.data, budget.clip_string, counter)
    meta = {**(result.meta or {}), "truncated": True}
    if counter[0]:
        meta["clipped_chars"] = counter[0]
    clipped.meta = meta
    return _truncated_hint(clipped)


def _preview(result: ToolResult, budget: Budget) -> ToolResult:
    """最后一层：只给首尾预览，仍然是合法 JSON（预览放在字符串字段里）。"""
    text = serialize(result)
    head = text[: int(budget.max_chars * 0.6)]
    tail = text[-int(budget.max_chars * 0.3) :]
    dropped = len(text) - len(head) - len(tail)
    return ToolResult(
        ok=result.ok,
        code=result.code,
        error_type=result.error_type,
        message=result.message,
        data={"preview": f"{head}\n…[truncated {dropped} chars]…\n{tail}"},
        meta={**(result.meta or {}), "truncated": True, "truncated_chars": dropped},
        hint=TRUNCATE_HINT,
    )


def fit(result: ToolResult, budget: Budget = DEFAULT_BUDGET) -> ToolResult:
    """把结果压进预算。逐级降级，任何一级满足就停。"""
    if _within(result, budget):
        return result
    compressed = _compress_rows(result, budget)
    if compressed is not None:
        return compressed
    clipped = _clip(result, budget)
    if _within(clipped, budget):
        return clipped
    return _preview(clipped, budget)


# ---------------------------------------------------------------- 装饰器

ToolFunction = Callable[..., Coroutine[Any, Any, Any]]


def envelope(fn: ToolFunction, *, budget: Budget = DEFAULT_BUDGET) -> ToolFunction:
    """统一的工具出口：异常归一、预算控制、耗时日志都在这。

    工具函数应当返回 ``ToolResult``（想省事也可以直接返回 data，会被包成成功信封）。

    注意装饰顺序（``mcp.tool()`` 必须在最外层）：

        @mcp.tool()
        @envelope
        async def part_page(current: int = 1) -> ToolResult:
            ...
    """

    @wraps(fn)
    async def wrapper(*args: Any, **kwargs: Any) -> str:
        started = time.perf_counter()
        try:
            outcome = await fn(*args, **kwargs)
        except AppError as exc:
            result = ToolResult.failure(exc)
        except Exception as exc:  # 兜底：绝不把 traceback 丢给模型
            logger.exception("tool %s failed", fn.__name__)
            result = ToolResult.unexpected(exc)
        else:
            result = outcome if isinstance(outcome, ToolResult) else ToolResult.success(outcome)

        elapsed_ms = int((time.perf_counter() - started) * 1000)
        logger.info(
            "tool=%s ok=%s code=%s error_type=%s duration_ms=%s",
            fn.__name__,
            result.ok,
            result.code,
            result.error_type,
            elapsed_ms,
        )
        return serialize(fit(result, budget))

    # MCP 框架靠签名推断参数与返回类型；真正出站的是 JSON 字符串，所以把返回注解固定成 str
    wrapper.__signature__ = signature(fn).replace(return_annotation=str)  # type: ignore[attr-defined]
    return wrapper
