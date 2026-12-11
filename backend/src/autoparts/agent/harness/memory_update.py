"""回合结束后从对话里抽取「值得记住的事」。

为什么是规则而不是让模型自己决定：记忆写入是**成本与污染**的双重入口。
- 成本：每轮多一次模型调用，聊十轮就多花十次；
- 污染：模型很容易把「这次要查的东西」当成「用户的长期偏好」记下来，
  之后每轮都在引用一个过期的事实。

所以这里只做最保守的抽取：用户话里有明确的长期标记（「以后」「默认」「不要」
「优先」「一直」）才写；同一句话重复出现只记一次；带上限定长度。
宁可漏记，也不要把一次性的业务数据写成偏好。
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from typing import Any

from langchain.agents.middleware import AgentMiddleware
from langchain_core.messages import BaseMessage, HumanMessage

from ...shared.log import get_logger
from ..memory import MAX_LENGTH, MemoryStore
from ..request_scope import current_user

__all__ = ["CUE_WORDS", "MemoryUpdateMiddleware", "extract_preference"]

logger = get_logger(__name__)

#: 出现这些词才可能值得记。全都不是的话，用户只是在描述这一轮要做的事。
CUE_WORDS: tuple[str, ...] = (
    "以后",
    "今后",
    "下次",
    "默认",
    "一直",
    "总是",
    "永远",
    "不要再",
    "别再用",
    "优先",
    "记住",
)

#: 太短的话（「以后再说」）没有信息量；太长的话是需求描述，不是偏好。
MIN_LENGTH = 6
MAX_SENTENCE = 80


def extract_preference(text: str) -> str | None:
    """从一句用户输入里抽出可记的那一句。抽不出返回 None。"""
    cleaned = " ".join(text.split())
    if not cleaned or len(cleaned) < MIN_LENGTH:
        return None
    if not any(word in cleaned for word in CUE_WORDS):
        return None
    # 只取含标记词的那一句：用户可能先说一堆背景，最后一句才是「以后都这样」
    for sentence in re.split(r"[。！？；\n]", cleaned):
        sentence = sentence.strip()
        if sentence and any(word in sentence for word in CUE_WORDS):
            return sentence[:MAX_LENGTH] if len(sentence) >= MIN_LENGTH else None
    return None


class MemoryUpdateMiddleware(AgentMiddleware):
    """回合结束后把新出现的长期偏好写进记忆。

    放在 ``after_agent`` 而不是工具里：这是**系统行为**，不该指望模型记得调用
    ``remember``。模型仍然可以显式调用（用户说「记住这个」时更可靠），
    两条路径写的是同一个 store，``MemoryStore.remember`` 自己去重。
    """

    def __init__(self, store: MemoryStore) -> None:
        super().__init__()
        self._store = store

    def after_agent(self, state: Any, runtime: Any) -> dict[str, Any] | None:
        self._consume(state)
        return None

    async def aafter_agent(self, state: Any, runtime: Any) -> dict[str, Any] | None:
        self._consume(state)
        return None

    def _consume(self, state: Any) -> None:
        user_id = current_user()
        messages: Sequence[BaseMessage] = (state or {}).get("messages") or []
        for message in messages:
            if not isinstance(message, HumanMessage):
                continue
            text = _text_of(message)
            candidate = extract_preference(text)
            if candidate is None:
                continue
            existing = {record.text for record in self._store.all(user_id=user_id)}
            if candidate in existing:
                continue
            try:
                self._store.remember(candidate, user_id=user_id)
            except Exception as exc:
                logger.warning("记忆写入失败，跳过：%s", exc)


def _text_of(message: HumanMessage) -> str:
    content = message.content
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return " ".join(
            str(block.get("text", "")) if isinstance(block, dict) else str(block)
            for block in content
        )
    return ""
