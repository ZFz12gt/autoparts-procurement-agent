"""字段校验原语测试：它们决定了所有实体的报错质量。"""

from __future__ import annotations

import pytest

from autoparts.domain.errors import DomainError
from autoparts.domain.validation import require_id, require_int, require_text

# ---------------------------------------------------------------- require_text


def test_text_is_stripped() -> None:
    assert require_text("名称", "  机油滤清器  ") == "机油滤清器"


@pytest.mark.parametrize("value", ["", "   ", "\n\t"])
def test_blank_text_is_rejected(value: str) -> None:
    with pytest.raises(DomainError, match="不能为空"):
        require_text("名称", value)


@pytest.mark.parametrize("value", [None, 42, ["a"]])
def test_non_string_text_is_rejected(value: object) -> None:
    with pytest.raises(DomainError, match="必须是字符串"):
        require_text("名称", value)


def test_text_length_is_capped_with_actual_length() -> None:
    with pytest.raises(DomainError, match=r"超过 10 字符（实际 11）"):
        require_text("型号", "A" * 11, max_length=10)


# ---------------------------------------------------------------- require_int


def test_int_bounds_are_inclusive() -> None:
    assert require_int("数量", 1, minimum=1, maximum=2) == 1
    assert require_int("数量", 2, minimum=1, maximum=2) == 2


@pytest.mark.parametrize(
    ("value", "minimum", "maximum", "fragment"),
    [
        (0, 1, None, "必须 >= 1"),
        (11, None, 10, "必须 <= 10"),
        (2.5, None, None, "必须是整数"),
        ("3", None, None, "必须是整数"),
        (True, None, None, "布尔"),
    ],
)
def test_int_rejections(
    value: object, minimum: int | None, maximum: int | None, fragment: str
) -> None:
    with pytest.raises(DomainError, match=fragment):
        require_int("数量", value, minimum=minimum, maximum=maximum)


def test_no_bounds_accepts_any_int() -> None:
    assert require_int("数量", -999) == -999


# ---------------------------------------------------------------- require_id


def test_id_must_be_positive() -> None:
    assert require_id("零部件 id", 1) == 1


@pytest.mark.parametrize("value", [0, -1, True, "1", None])
def test_invalid_id_is_rejected(value: object) -> None:
    """ERP 用 0 表示「未设置」，漏拦会变成一条挂在不存在主键上的数据。"""
    with pytest.raises(DomainError, match="零部件 id"):
        require_id("零部件 id", value)
