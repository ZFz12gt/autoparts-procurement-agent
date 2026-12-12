"""订单补字段工具的纯函数部分。

中断回路本身在 ``tests/integration/test_chat_stream.py`` 里端到端测过；
这里只测「解析用户补充」和「校验规则」，因为它们决定了要问几轮、会不会问错字段。
"""

from __future__ import annotations

import pytest

from autoparts.agent.harness.order_info import (
    _fill_defaults,
    _merge,
    _parse_supplement,
    _problems_of,
    interrupt_allowed,
)


def _draft(**overrides: object) -> dict[str, object]:
    base: dict[str, object] = {
        "order_number": "PO20260101001",
        "create_by": "张三",
        "expected_arrival_date": "",
        "lines": [],
    }
    base.update(overrides)
    return base


def test_missing_lines_is_reported_as_one_problem() -> None:
    problems = _problems_of(_draft())

    assert problems == [{"field": "lines", "message": "还没有任何采购明细（至少一行）"}]


def test_bad_quantity_points_at_the_line_not_the_whole_order() -> None:
    """报错要精确到行：只写「订单不合法」用户不知道该改哪一行。"""
    problems = _problems_of(_draft(lines=[{"part_id": 1, "quantity": 0, "unit_price": 1}]))

    assert len(problems) == 1
    assert problems[0]["field"] == "lines[0]"
    assert "数量" in problems[0]["message"]


def test_duplicate_part_is_rejected() -> None:
    """同一零件两行：财务和仓库会看到两个事实，必须合并。"""
    line = {"part_id": 7, "quantity": 1, "unit_price": 2}
    problems = _problems_of(_draft(lines=[line, dict(line)]))

    assert any("出现了多次" in item["message"] for item in problems)


def test_order_number_and_creator_are_filled_instead_of_asked() -> None:
    """这两项能推导，问了只是多一轮。"""
    filled, generated = _fill_defaults(_draft(order_number="", create_by=""), "create")

    assert filled["order_number"].startswith("PO")
    assert generated == ["order_number"]


def test_free_text_supplement_is_parsed() -> None:
    """「零件ID=5 数量100 单价25.5」是现场最常见的说法。"""
    patch = _parse_supplement("零件ID=5 数量100 单价25.5")

    assert patch == {"lines": [{"part_id": 5, "quantity": 100, "unit_price": 25.5}]}


def test_naked_numbers_are_not_guessed() -> None:
    """「买 100 个」不知道属于哪个字段——猜错比再问一句贵得多。"""
    assert _parse_supplement("买 100 个") is None


def test_lines_are_replaced_not_appended() -> None:
    """用户补明细是「这张单的明细」，追加会让同件重复，白跑一轮。"""
    merged = _merge(
        _draft(lines=[{"part_id": 1, "quantity": 1, "unit_price": 1}]),
        {"lines": [{"partId": 2, "quantity": 3, "unitPrice": 4}]},
    )

    assert merged["lines"] == [{"part_id": 2, "quantity": 3, "unit_price": 4}]


# ---------------------------------------------------------------- 只读护栏


@pytest.mark.parametrize(
    "text",
    ["只查询一下这个月的采购额", "算一下合计就行，不用下单", "仅计算总价", "不要下单"],
)
def test_read_only_requests_never_interrupt(text: str) -> None:
    """只读任务弹补字段卡会把会话挂住：宁可拒绝一次，让它改用查询工具。"""
    allowed, why = interrupt_allowed(text)

    assert allowed is False
    assert why


@pytest.mark.parametrize("text", [None, "", "给零件 1 下单 10 件", "帮我建个采购单"])
def test_missing_or_order_like_request_is_allowed(text: str | None) -> None:
    """没传原话时放行：不能凭「没传」就断定它是只读。"""
    assert interrupt_allowed(text) == (True, "")


def test_total_amount_uses_the_same_decimal_math_as_the_order() -> None:
    """总额必须和真正建单的金额一致：2.675 × 4 = 10.72，不是 float 的 10.70。"""
    from autoparts.agent.harness.order_info import _result

    payload = _result(
        _draft(lines=[{"part_id": 1, "quantity": 4, "unit_price": "2.675"}]),
        [],
    )

    assert payload["totalAmount"] == 10.72
    assert payload["lines"][0]["unit_price"] == 2.68  # 单价按分四舍五入，行金额一致


def test_total_amount_sums_lines_not_the_raw_products() -> None:
    from autoparts.agent.harness.order_info import _result

    payload = _result(
        _draft(
            lines=[
                {"part_id": 1, "quantity": 3, "unit_price": "0.335"},
                {"part_id": 2, "quantity": 3, "unit_price": "0.335"},
            ]
        ),
        [],
    )

    # 每行 3 × 0.34 = 1.02；用 float 直接算会得到 2.01
    assert payload["totalAmount"] == 2.04
