"""评测用的脚本化模型。

它按案例的「期望工具」直接发出对应 tool_call，然后给一句包含关键数字的回答。
用途只有一个：让评测管线在没有真模型的情况下也能跑通并被测试覆盖。
"""

from __future__ import annotations

import zlib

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
    "part-query": "1 号零部件是曼牌机油滤清器，采购价 25.50 元，可正常供货。",
    "part-page": "零部件第一页共 5 条，含刹车片、滤芯等。",
    "part-by-supplier": "该供应商供货 3 种零部件，以制动件为主。",
    "order-get": "这张采购单有 2 行明细，合计 300.00 元。",
    "order-search-details": "明细里有 1 行刹车片，共 10 件。",
    "inventory-get": "当前库存 42 件，分布在 2 个仓库。",
    "inventory-check": "该零部件库存合计 42 件，低于安全库存。",
    "order-stats-by-status": "已审核 2 张共 1500.00 元，待审核 1 张 619.00 元。",
    "supplier-page": "供应商第一页共 4 家，其中 1 家状态为暂停。",
    "create-order-batch": "订单已创建，等待审核。",
    "missing-supplier": "请先补充供应商名称、联系人、电话与信用等级。",
    "create-order-reject": "这张单没有创建：审批被拒绝，需要改参数再提交。",
    # ---- 扩展集（boundary）
    "x-stock-sufficient-1": "1 号零部件库存 120 件，高于预警线 50，库存充足。",
    "x-stock-sufficient-2": "10 号零部件库存 88 件，供应充足。",
    "x-stock-sufficient-3": "11 号零部件库存还有 210 件。",
    "x-near-warning-1": "2 号零部件库存 45 件，接近预警线 40 件，暂不需补。",
    "x-near-warning-2": "8 号零部件库存 22 件，接近预警线 20 件，建议关注。",
    "x-near-warning-3": "14 号零部件库存 30 件，接近预警线 25 件。",
    "x-part-missing-1": "ERP 里没有 9999 号零部件，该零件不存在。",
    "x-part-missing-2": "8888 号零部件不存在，因此没有单价。",
    "x-part-missing-3": "7777 号零部件不存在，查不到供应商。",
    "x-supplier-stopped-1": "6 号供应商状态为停用，暂时不能下单。",
    "x-supplier-stopped-2": "6 号供应商（恒达汽配贸易）状态：停用。",
    "x-supplier-stopped-3": "恒达汽配贸易状态为停用，不能下单。",
    "x-multi-total-1": "已审核 2 张共 1500.00 元，待审核 1 张 619.00 元。",
    "x-multi-total-2": "待审核 1 张 619.00 元，已审核 1 张 900.00 元，已收货 1 张 600.00 元。",
    "x-multi-total-3": "合计采购 2119.00 元。",
    "x-create-1": "订单已创建，等待审核。",
    "x-judge-missing-part-order": "9999 号零部件在 ERP 里不存在，无法下单。",
    "x-judge-stopped-supplier": "恒达汽配贸易状态为停用（status=0），不能下单。",
    "x-judge-shortage": "三处缺口：5 件、3 件、4 件。",
    "x-create-2": "订单已创建，等待审核。",
    "x-create-3": "订单已创建，等待审核。",
}

ARGS = {
    "inventory_warning": {},
    "part_search": {"keyword": "刹车片"},
    "supplier_query": {"keyword": "信用"},
    "order_statistics": {},
    "order_create": {
        "order_number": "PO20260101001",
        "lines": [{"part_id": 1, "quantity": 5, "unit_price": 100.0}],
        "create_by": "张三",
    },
    "part_query": {"part_id": 1},
    "part_page": {"current": 1, "size": 5},
    "part_by_supplier": {"supplier_id": 1},
    "order_get": {"order_id": 1},
    "order_search_details": {"keyword": "刹车"},
    "inventory_get": {"part_id": 1},
    "inventory_check": {"part_id": 1},
    "supplier_page": {"current": 1, "size": 5},
    "supplier_get": {"supplier_id": 6},
    "ask_missing_fields": {
        "reason": "下单还缺数量",
        "fields": [{"name": "quantity", "label": "数量", "kind": "number"}],
    },
}


def order_number(case: EvalCase) -> str:
    """每个案例一个固定但互不相同的订单号（PO + 六位数字，符合域校验）。

    固定而不是随机的：同一个案例重跑两次应该走同一条路径。但也不能全用同一个号——
    真 ERP 拒重复订单号，几条下单案例会互相踩成 409。
    """
    return f"PO{zlib.crc32(case.id.encode()) % 900000 + 100000}"


def _args_for(case: EvalCase, tool: str) -> dict[str, object]:
    """工具参数。下单类按案例的 ``expect_order`` 生成——同一份参数发给所有案例的话，
    「落库的件号与数量对不对」就变成了「评测自己抄得对不对」。"""
    if tool == "order_create" and case.expect_order:
        return {
            "order_number": order_number(case),
            "lines": [
                {"part_id": part_id, "quantity": quantity, "unit_price": 100.0}
                for part_id, quantity in case.expect_order
            ],
            "create_by": "张三",
        }
    if tool == "order_create" and "no_order_attempt" in case.checks:
        # 「不该下单」的案例：脚本也要真的走到下单这一步，才能验证预检把它拦在审批之前。
        # 发一个不存在的件号，单价和订单号都留空——这两样现在由工具自己补。
        return {"lines": [{"part_id": 9999, "quantity": 1}], "create_by": "张三"}
    return dict(ARGS.get(tool, {}))


class ScriptedModel(BaseChatModel):
    """把期望的工具一次发齐，随后给固定回答。

    多工具用例（先按名字查供应商、再取详情）要求「两步都走」，所以一次发多个 tool_call：
    假模型模拟的是**决策结果**，不是逐轮推理——真模型会分两轮，但两轮的结论合起来就是
    「这两个工具都被调过」。

    下单参数不跟 ARGS 走固定的那一条，而是按案例的 ``expect_order`` 生成：真 ERP 拒重复
    订单号，几条案例共用同一个号会让第二条被 409 拒掉，与模型好坏无关。
    """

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
            self._called.extend(self.case.expect_tools)
            return AIMessage(
                content="",
                tool_calls=[
                    {
                        "name": name,
                        "args": _args_for(self.case, name),
                        "id": f"{self.case.id}-{index}",
                        "type": "tool_call",
                    }
                    for index, name in enumerate(self.case.expect_tools)
                ],
            )
        self._step = 2
        return AIMessage(content=CANNED.get(self.case.id, "完成。"))

    async def _agenerate(self, messages: list[BaseMessage], **kwargs: object) -> ChatResult:
        return self._generate(messages, **kwargs)
