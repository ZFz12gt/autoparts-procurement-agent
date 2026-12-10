"""分页值对象测试。

分页最容易出两类事故：页码 1-based / 0-based 混用（只有翻到第二页才暴露），
以及「本页条数超过页大小」（适配器把全量数据塞进一页，上下文直接爆）。
"""

from __future__ import annotations

import pytest

from autoparts.shared.errors import InfrastructureError, ParamError
from autoparts.shared.pagination import MAX_PAGE_SIZE, Page, PageQuery

# ---------------------------------------------------------------- PageQuery


def test_defaults() -> None:
    query = PageQuery()
    assert (query.current, query.size) == (1, 10)
    assert query.offset == 0


@pytest.mark.parametrize(
    ("current", "size", "offset"), [(1, 10, 0), (2, 10, 10), (3, 20, 40), (5, 1, 4)]
)
def test_offset_is_zero_based(current: int, size: int, offset: int) -> None:
    assert PageQuery(current=current, size=size).offset == offset


@pytest.mark.parametrize(
    ("current", "size"),
    [(0, 10), (-1, 10), (1, 0), (1, MAX_PAGE_SIZE + 1), (True, 10), (1, 1.5)],
)
def test_invalid_page_query(current: object, size: object) -> None:
    with pytest.raises(ParamError):
        PageQuery(current=current, size=size)  # type: ignore[arg-type]


def test_size_error_tells_you_to_paginate_instead_of_enlarging() -> None:
    with pytest.raises(ParamError, match="翻页"):
        PageQuery(size=MAX_PAGE_SIZE + 1)


# ---------------------------------------------------------------- Page


def test_pages_is_ceiling_division() -> None:
    assert Page(items=(), total=0, current=1, size=10).pages == 0
    assert Page(items=(1,), total=21, current=1, size=10).pages == 3
    assert Page(items=(1,) * 10, total=20, current=2, size=10).pages == 2


def test_navigation_flags() -> None:
    first = Page(items=(1, 2), total=5, current=1, size=2)
    last = Page(items=(5,), total=5, current=3, size=2)

    assert first.has_next is True
    assert last.has_next is False
    assert first.is_empty is False
    assert Page(items=(), total=0, current=1, size=10).is_empty is True


def test_total_is_not_page_length() -> None:
    """total 是筛选后的总数。用 len(items) 当 total，前端永远显示「共 10 条」。"""
    page = Page(items=(1, 2, 3), total=137, current=1, size=10)
    assert page.total == 137
    assert len(page.items) == 3


@pytest.mark.parametrize(
    ("total", "items"),
    [
        (-1, ()),
        (10, [1, 2]),  # 非 tuple
        (True, ()),
    ],
)
def test_invalid_page(total: object, items: object) -> None:
    with pytest.raises(ParamError):
        Page(items=items, total=total, current=1, size=2)  # type: ignore[arg-type]


def test_items_exceeding_size_is_reported_as_adapter_bug() -> None:
    """条数超页大小不是模型能修的问题，必须归到 system 而不是 param。"""
    with pytest.raises(InfrastructureError, match="适配器"):
        Page(items=(1, 2, 3), total=3, current=1, size=2)


def test_map_keeps_pagination_metadata() -> None:
    page = Page(items=(1, 2), total=7, current=2, size=2)
    mapped = page.map(lambda item: item * 10)

    assert mapped.items == (10, 20)
    assert (mapped.total, mapped.current, mapped.size) == (7, 2, 2)
