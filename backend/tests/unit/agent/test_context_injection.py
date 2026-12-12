"""运行期事实每轮只注入一次，且必须按**轮**判，不是按**会话**判。

真实事故：state 跨轮保留，注入判据扫的是全部历史，于是会话在 1 月 31 日 23:50 开始、
0:10 继续问「本月采购了多少」时，模型仍被告知「今天是 2026-01-31」；
低库存预热同理，三天后的回答还在用首轮抓到的数字。
"""

from __future__ import annotations

from datetime import date

from langchain_core.messages import HumanMessage, SystemMessage

from autoparts.agent.harness.config import DEFAULT_CONFIG
from autoparts.agent.harness.middlewares import ContextInjectionMiddleware


def _context(today: date) -> ContextInjectionMiddleware:
    return ContextInjectionMiddleware(DEFAULT_CONFIG, today=lambda: today)


def test_injects_on_the_first_turn() -> None:
    middleware = _context(date(2026, 1, 31))

    update = middleware.before_agent({"messages": [HumanMessage("查库存")]}, None)

    assert update is not None
    assert isinstance(update["messages"][0], SystemMessage)


def test_does_not_inject_twice_in_the_same_turn() -> None:
    """同一轮里钩子会跑多次（图节点重入），重复注入会占上下文预算。"""
    middleware = _context(date(2026, 1, 31))
    state = {
        "messages": [
            HumanMessage("查库存"),
            SystemMessage(content=middleware.note({"messages": [HumanMessage("查库存")]})),
        ]
    }

    assert middleware.before_agent(state, None) is None


def test_injects_again_on_a_later_turn_with_the_new_date() -> None:
    """跨了一天：日期必须重新注入，否则「本月」会按昨天算。"""
    middleware = _context(date(2026, 2, 1))
    state = {
        "messages": [
            HumanMessage("查库存"),
            SystemMessage(
                content="[运行上下文]\n今天是 2026-01-31（涉及「本月/上个月/最近」时以它为准）。"
            ),
            SystemMessage(content="上一轮的回答"),
            HumanMessage("本月采购了多少"),
        ]
    }

    update = middleware.before_agent(state, None)

    assert update is not None
    assert "2026-02-01" in update["messages"][0].content
