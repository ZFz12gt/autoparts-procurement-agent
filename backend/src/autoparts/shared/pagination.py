"""分页值对象。

约束：分页参数与分页结果都只在这里定义一次。各层自己拼 ``current/size`` 的结果是
「某处 1-based、某处 0-based」，这种错误只有翻到第二页才会暴露，而且极难排查。
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Generic, TypeVar

from .errors import InfrastructureError, ParamError

__all__ = ["MAX_PAGE_SIZE", "Page", "PageQuery"]

T = TypeVar("T")
U = TypeVar("U")

#: 值对象的硬天花板。放大 size 换「一次拿完」会直接把工具返回撑爆上下文预算。
#: 这里只表达「合法域有多大」，与 ``Settings.mcp_max_page_size`` 的 ``le`` 对齐；
#: 这台机器实际生效的上限是**部署参数**，在入口层判（``mcp/tools/base.py:page_of``）
#: ——值对象一旦自己读 env，``domain`` 就会顺着它依赖到 pydantic。
MAX_PAGE_SIZE = 1000


@dataclass(frozen=True, slots=True)
class PageQuery:
    """页码从 1 开始（与 ERP 对齐），大小 1..``MAX_PAGE_SIZE``，可附带服务端筛选条件。

    真正生效的上限是 ``MCP_MAX_PAGE_SIZE``，由工具入口层校验：值对象不知道
    这台机器的部署参数，也不该为了知道它去 import 配置模块。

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
        limit = MAX_PAGE_SIZE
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
