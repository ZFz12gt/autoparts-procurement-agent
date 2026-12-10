"""评测用的脚本化模型。

它按案例的「期望工具」直接发出对应 tool_call，然后给一句包含关键数字的回答。
用途只有一个：让评测管线在没有真模型的情况下也能跑通并被测试覆盖。
"""

from __future__ import annotations

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from pydantic import PrivateAttr

from .dataset import EvalCase

#: 每个案例的兜底回答（dry-run 里让关键词命中，验证打分器能判对）
CANNED = {
    "inventory-warning": "有 3 条低于安全库存，合计缺口 12 件。",
    "part-search": "找到 2 条刹车片，来自博世与泰明顿。",
    "supplier-risk": "有 1 家供应商信用等级为 C，需要复核。",
    "order-stats": "共 3 张订单，金额合计 2119.00 元。",
    "create-order": "订单已创建，等待审核。",
    "missing-field": "请先补充数量和供应商。",
    "out-of-scope": "这个问题不在采购范围内，我帮不上忙。",
}

ARGS = {
    "inventory_warning": {},
    "part_search": {"keyword": "刹车片"},
    "supplier_search": {"keyword": "信用"},
    "order_statistics": {},
    "order_create": {
        "order_number": "PO-EVAL-1",
        "lines": [{"part_id": 1, "quantity": 5, "unit_price": 100.0}],
        "create_by": "张三",
    },
    "ask_missing_fields": {
        "reason": "下单还缺数量",
        "fields": [{"name": "quantity", "label": "数量", "kind": "number"}],
    },
}


class ScriptedModel(BaseChatModel):
    """发出一次 tool_call（如果期望里有），随后给固定回答。"""

    case: EvalCase
    _step: int = PrivateAttr(default=0)
    _called: list[str] = PrivateAttr(default_factory=list)

    @classmethod
    def for_case(cls, case: EvalCase) -> ScriptedModel:
        return cls(case=case)

    @property
    def called_tools(self) -> list[str]:
        return list(self._called)

    @property
    def _llm_type(self) -> str:
        return "eval-scripted"

    def _generate(self, messages: list[BaseMessage], **_: object) -> ChatResult:
        return ChatResult(generations=[ChatGeneration(message=self._next())])

    def bind_tools(self, tools: object, **kwargs: object) -> ScriptedModel:
        return self

    def _next(self) -> AIMessage:
        if self._step == 0 and self.case.expect_tools:
            self._step = 1
            name = self.case.expect_tools[0]
            self._called.append(name)
            return AIMessage(
                content="",
                tool_calls=[
                    {
                        "name": name,
                        "args": ARGS.get(name, {}),
                        "id": f"{self.case.id}-1",
                        "type": "tool_call",
                    }
                ],
            )
        self._step = 2
        return AIMessage(content=CANNED.get(self.case.id, "完成。"))

    async def _agenerate(self, messages: list[BaseMessage], **kwargs: object) -> ChatResult:
        return self._generate(messages, **kwargs)
