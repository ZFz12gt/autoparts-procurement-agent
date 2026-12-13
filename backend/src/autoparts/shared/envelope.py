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
4. **全量不丢**。超预算时把完整结果落到磁盘，信封里只给 ``artifacts`` 引用：
   摘要进上下文，全量在外部。截断但不落盘等于把数据永久丢掉——模型只能重查，
   而重查往往又超预算。

预算不放进环境变量：它是产品决策而不是部署参数，改它必须走 code review。
落盘目录是部署参数（不同机器可写路径不同），所以走 ``configure_dump_dir``。
"""

from __future__ import annotations

import logging
import re
import time
from collections.abc import Callable, Coroutine
from dataclasses import dataclass
from functools import wraps
from inspect import signature
from pathlib import Path
from typing import Any
from uuid import uuid4

from pydantic import BaseModel, ConfigDict

from .errors import AppError, ErrorType, describe

__all__ = [
    "DEFAULT_BUDGET",
    "TRUNCATE_HINT",
    "Budget",
    "ToolResult",
    "active_budget",
    "configure_budget",
    "configure_dump_dir",
    "envelope",
    "estimate_tokens",
    "fit",
    "serialize",
]

logger = logging.getLogger("autoparts.tool")

_ROWS_KEYS = ("records", "list", "rows", "items")

_CJK = re.compile(r"[\u3400-\u9fff\uf900-\ufaff\u3000-\u303f\uff00-\uffef]")

#: 截断时给模型的话。以前写的是「结果已截断，快翻页」——实测把模型教成了苦力：
#: 搜「刹车片」命中 82 条只回了 20 条，它就一直翻页、拆词再翻，一条简单检索调了 13 次工具。
#: 截断的真实含义是「总共这么多，先给你这些」，不是「你丢了数据」。所以先让它判够不够，
#: 再决定翻不翻，并且只翻够用的那一页。
TRUNCATE_HINT = (
    "结果只给了一部分（meta.total 是总数，returned 是这次给了几条）。"
    "先判断够不够回答当前问题：够就按已看到的答，并说明总共有多少条；"
    "只有结论必须依赖没给到的那部分、或用户明确要全量时，才用对应的 *_page 翻页，"
    "翻到够用为止——不要为了凑齐把整个列表拉完"
)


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
    #: 超预算时全量结果的落盘引用（``name`` / ``path`` / ``bytes``）。
    #: 只有真的被裁剪过才出现——没有它说明 data 就是全量。
    artifacts: list[dict[str, Any]] | None = None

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
    """输出预算。按 token 估算是软上限，所以只用来兜底，不作为精确配额。

    ``dump_dir`` 留空时用 ``configure_dump_dir`` 设的全局目录；两者都空就不落盘
    （信封行为与没有这个能力时完全一致，避免测试和本地跑产生一堆临时文件）。
    """

    max_tokens: int = 3000
    max_chars: int = 8000
    clip_string: int = 800
    dump_dir: Path | None = None


DEFAULT_BUDGET = Budget()

#: 超预算结果的落盘目录。由装配层按部署环境设置（MCP Server 启动时读配置）。
_DUMP_DIR: Path | None = None

#: 生效中的预算。``configure_budget`` 改它，不动 ``DEFAULT_BUDGET``（那是常量）。
_BUDGET: Budget | None = None


def configure_dump_dir(path: Path | str | None) -> None:
    """设置超预算结果的落盘目录；传 None 表示关闭。空字符串按 None 处理。"""
    global _DUMP_DIR
    text = str(path).strip() if path is not None else ""
    _DUMP_DIR = Path(text) if text else None


def configure_budget(max_tokens: int | None = None, max_chars: int | None = None) -> None:
    """按部署配置调整输出预算；传 None 的项保持不变。

    预算是「多大的表格值得完整返回」这种部署级取舍，写死在代码里就只能改代码。
    """
    global _BUDGET
    base = _BUDGET or DEFAULT_BUDGET
    _BUDGET = Budget(
        max_tokens=base.max_tokens if max_tokens is None else int(max_tokens),
        max_chars=base.max_chars if max_chars is None else int(max_chars),
        clip_string=base.clip_string,
        dump_dir=base.dump_dir,
    )


def active_budget() -> Budget:
    """当前生效的预算（没配过就是 ``DEFAULT_BUDGET``）。"""
    return _BUDGET or DEFAULT_BUDGET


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


def _dump_artifact(name: str, text: str, budget: Budget) -> list[dict[str, Any]] | None:
    """全量落到磁盘，信封里只给引用：摘要进上下文，全量在外部。

    失败不影响工具本身：丢掉的是「还能重查」的便利，不是这次调用的结果。
    """
    directory = budget.dump_dir or _DUMP_DIR
    if directory is None:
        return None
    try:
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / f"{name}-{uuid4().hex[:8]}.json"
        path.write_text(text, encoding="utf-8")
        return [{"name": name, "path": str(path), "bytes": len(text.encode("utf-8"))}]
    except OSError as exc:
        logger.warning("dump artifact failed for %s: %s", name, exc)
        return None


def _compress_rows(
    result: ToolResult, budget: Budget, artifacts: list[dict[str, Any]] | None
) -> ToolResult | None:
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
            # total 必须给：只说「丢了几条」模型就会想补回来；说清「一共几条、给了几条」，
            # 它才能判断够不够回答。
            "total": len(rows),
            "returned": kept,
            "truncated": True,
            "dropped": len(rows) - kept,
        }
        trial.artifacts = artifacts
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


def _clip(result: ToolResult, budget: Budget, artifacts: list[dict[str, Any]] | None) -> ToolResult:
    """第二层降级：截超长字符串（通常是 description 这类字段）。"""
    counter = [0]
    clipped = result.model_copy(deep=True)
    clipped.data = _clip_strings(clipped.data, budget.clip_string, counter)
    meta = {**(result.meta or {}), "truncated": True}
    if counter[0]:
        meta["clipped_chars"] = counter[0]
    clipped.meta = meta
    clipped.artifacts = artifacts
    return _truncated_hint(clipped)


def _preview(
    result: ToolResult, budget: Budget, artifacts: list[dict[str, Any]] | None
) -> ToolResult:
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
        artifacts=artifacts,
    )


def fit(result: ToolResult, budget: Budget | None = None, *, name: str = "result") -> ToolResult:
    """把结果压进预算。逐级降级，任何一级满足就停。

    超预算的第一件事是落盘全量并用 ``artifacts`` 引用它，然后才降级：
    先存后裁，就不会出现「模型看到一条 hint、但数据已经没了」。
    没超预算就原封不动返回，连磁盘都不碰。
    """
    budget = budget or active_budget()
    if _within(result, budget):
        return result
    artifacts = _dump_artifact(name, serialize(result), budget)
    compressed = _compress_rows(result, budget, artifacts)
    if compressed is not None:
        return compressed
    clipped = _clip(result, budget, artifacts)
    if _within(clipped, budget):
        return clipped
    return _preview(clipped, budget, artifacts)


# ---------------------------------------------------------------- 装饰器

ToolFunction = Callable[..., Coroutine[Any, Any, Any]]


def envelope(fn: ToolFunction, *, budget: Budget | None = None) -> ToolFunction:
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
        return serialize(fit(result, budget or active_budget(), name=fn.__name__))

    # MCP 框架靠签名推断参数与返回类型；真正出站的是 JSON 字符串，所以把返回注解固定成 str
    wrapper.__signature__ = signature(fn).replace(return_annotation=str)  # type: ignore[attr-defined]
    return wrapper
