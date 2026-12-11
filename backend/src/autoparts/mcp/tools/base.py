"""工具层参数校验。

领域校验器抛 ``DomainError``——它只说「这个值不合法」，不判断是谁的错。
工具层知道是谁的错：调用者传了错参数，属于 ``param``，模型改一改就能重试。
把它报成 ``system``，模型只会拿同样的参数再撞一次。

所以整个项目只有这一个地方做「领域校验 → ParamError」的翻译，工具函数里
不再出现 try/except，也就不会有某个工具漏翻一半的情况。
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

from ...domain.errors import DomainError
from ...domain.validation import require_id, require_int, require_text
from ...settings import get_settings
from ...shared.errors import ParamError
from ...shared.pagination import PageQuery

__all__ = [
    "as_param",
    "max_page_size",
    "page_of",
    "page_size_hint",
    "param_id",
    "param_int",
    "param_text",
]

_HINT = "参数不合法，修正后重试即可；不确定合法范围时先用对应的查询工具确认。"


def max_page_size() -> int:
    """当前生效的单页上限（部署参数 ``MCP_MAX_PAGE_SIZE``）。

    每次调用都读一次缓存过的 ``Settings``：MCP Server 与 API 两个进程用的是同一个值，
    也不会「import 时定死、改 env 不生效」。
    """
    return get_settings().mcp_max_page_size


def page_size_hint() -> str:
    """工具 schema 里的范围说明。写死在字符串里就会和真实校验不一致。"""
    return f"1..{max_page_size()}"


@contextmanager
def as_param(label: str) -> Iterator[None]:
    """把一段领域构造包起来：其中任何 DomainError 都算参数错。

    用于「一次性传很多字段」的工具（如新建零部件），比逐字段包装少一半噪音。
    """
    try:
        yield
    except DomainError as exc:
        raise ParamError(f"{label}：{exc}", hint=_HINT) from exc


def param_int(
    field: str,
    value: object,
    *,
    minimum: int | None = None,
    maximum: int | None = None,
) -> int:
    try:
        return require_int(field, value, minimum=minimum, maximum=maximum)
    except DomainError as exc:
        raise ParamError(str(exc), hint=_HINT) from exc


def param_id(field: str, value: object) -> int:
    try:
        return require_id(field, value)
    except DomainError as exc:
        raise ParamError(str(exc), hint=_HINT) from exc


def param_text(field: str, value: object, *, max_length: int = 255) -> str:
    try:
        return require_text(field, value, max_length=max_length)
    except DomainError as exc:
        raise ParamError(str(exc), hint=_HINT) from exc


def page_of(current: object, size: object, **filters: object) -> PageQuery:
    """构造分页参数。

    单页上限是**部署参数**（``MCP_MAX_PAGE_SIZE``），只能在这里判：``PageQuery``
    是领域层的值对象，不许为了知道 env 去 import 配置模块。
    ``filters`` 里值为 None / 空字符串的项直接丢掉：没填的筛选条件不该变成
    ``?part_name=``——ERP 会把它当成「筛一个空字符串」，返回 0 条而不是全部。
    """
    limit = max_page_size()
    if isinstance(size, int) and not isinstance(size, bool) and not 1 <= size <= limit:
        raise ParamError(
            f"每页条数必须在 1..{limit} 之间，收到 {size}；需要更多数据请翻页，而不是放大 size"
        )
    cleaned = tuple(
        (name, str(value).strip())
        for name, value in filters.items()
        if value is not None and str(value).strip()
    )
    return PageQuery(current=current, size=size, filters=cleaned)  # type: ignore[arg-type]
