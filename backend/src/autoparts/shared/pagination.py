"""分页值对象。

约束：分页参数与分页结果都只在这里定义一次。各层自己拼 ``current/size`` 的结果是
「某处 1-based、某处 0-based」，这种错误只有翻到第二页才会暴露，而且极难排查。
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Generic, TypeVar

from .errors import InfrastructureError, ParamError

__all__ = ["MAX_PAGE_SIZE", "Page", "PageQuery", "max_page_size", "page_size_hint"]

T = TypeVar("T")
U = TypeVar("U")

#: 单页上限的默认值。放大 size 换「一次拿完」会直接把工具返回撑爆上下文预算，
#: 所以它是部署参数（``MCP_MAX_PAGE_SIZE``），不是调用参数：模型能改的只有 page。
MAX_PAGE_SIZE = 100


def max_page_size() -> int:
    """当前生效的单页上限。读配置（环境变量 ``MCP_MAX_PAGE_SIZE``）。

    每次调用都读一次缓存过的 ``Settings``：这样 MCP Server 与 API 两个进程用的是
    同一个值，也不会出现「import 时定死、改 env 不生效」。
    """
    try:
        from ..settings import get_settings
    except ImportError:  # pragma: no cover - 只可能出现在循环导入的极端情况
        return MAX_PAGE_SIZE
    return get_settings().mcp_max_page_size


def page_size_hint() -> str:
    """工具 schema 里的范围说明。写死在字符串里就会和真实校验不一致。"""
    return f"1..{max_page_size()}"


@dataclass(frozen=True, slots=True)
class PageQuery:
    """页码从 1 开始（与 ERP 对齐），大小 1..``max_page_size()``，可附带服务端筛选条件。

    ``filters`` 是 ``(名字, 值)`` 的元组而不是 dict：``PageQuery`` 是 frozen +
    可哈希的值对象，dict 会把这两条都破坏掉。空值/空白在构造时就丢掉——
    ``?part_name=`` 这种空参数会让 ERP 当成「筛一个空字符串」，返回 0 条。
    """

    current: int = 1
    size: int = 10
    filters: tuple[tuple[str, str], ...] = ()

    def __post_init__(self) -> None:
        if isinstance(self.current, bool) or not isinstance(self.current, int):
            raise ParamError(f"页码必须是整数，收到 {self.current!r}")
        if self.current < 1:
            raise ParamError(f"页码从 1 开始，收到 {self.current}")
        if isinstance(self.size, bool) or not isinstance(self.size, int):
            raise ParamError(f"每页条数必须是整数，收到 {self.size!r}")
        limit = max_page_size()
        if not 1 <= self.size <= limit:
            raise ParamError(
                f"每页条数必须在 1..{limit} 之间，收到 {self.size}；"
                f"需要更多数据请翻页，而不是放大 size"
            )
        for name, value in self.filters:
            if not name or not isinstance(value, str):
                raise ParamError(f"筛选条件必须是（非空名字, 字符串值），收到 {name!r}={value!r}")

    @property
    def offset(self) -> int:
        """0-based 偏移，给内存筛选/切片用。"""
        return (self.current - 1) * self.size

    def params(self) -> dict[str, object]:
        """拼给 ERP 的 query string。分页与筛选只在这里拼一次。"""
        base: dict[str, object] = {"current": self.current, "size": self.size}
        base.update({name: value for name, value in self.filters})
        return base


@dataclass(frozen=True, slots=True)
class Page(Generic[T]):
    """一页数据 + 总量。``total`` 是筛选后的总数，不是本页条数。"""

    items: tuple[T, ...]
    total: int
    current: int
    size: int

    def __post_init__(self) -> None:
        # 参数错（调用方能改）抛 ParamError；数据与分页参数对不上是适配器 bug，抛
        # InfrastructureError——两者错误类型不同，模型看到 hint 后的动作也不同。
        if isinstance(self.total, bool) or not isinstance(self.total, int):
            raise ParamError(f"总数必须是整数，收到 {self.total!r}")
        if self.total < 0:
            raise ParamError(f"总数不能为负，收到 {self.total}")
        if not isinstance(self.items, tuple):
            raise ParamError(f"items 必须是 tuple，收到 {type(self.items).__name__}")
        if len(self.items) > self.size:
            raise InfrastructureError(
                f"本页条数 {len(self.items)} 超过页大小 {self.size}，"
                f"适配器返回的数据与分页参数不一致"
            )

    @property
    def pages(self) -> int:
        """总页数。空结果集也算 0 页，不补一个虚假的第 1 页。"""
        return -(-self.total // self.size) if self.size else 0

    @property
    def is_empty(self) -> bool:
        return not self.items

    @property
    def has_next(self) -> bool:
        return self.current < self.pages

    def map(self, transform: Callable[[T], U]) -> Page[U]:
        """把每个元素换一种表示，分页元信息原样保留（映射器用它做批量转换）。"""
        return Page(
            items=tuple(transform(item) for item in self.items),
            total=self.total,
            current=self.current,
            size=self.size,
        )
