"""任务类型识别与「要不要评审」。

为什么用规则而不是让模型自己判断任务类型：这一步必须**便宜且确定**。每轮对话先花一次
模型调用去分类，等于给每个「你好」加一次延迟和一分钱；而且分类结果不稳定时，同一个
问题有时评审有时不评审，用户会觉得系统抽风。

规则的上限也要承认：关键词命中不了「这玩意儿还能用多久」这种说法，所以兜底是
``TaskType.DEFAULT`` + 长度阈值，而不是硬猜成某一类。宁可少评审一次，也不要走错分支。

评审触发的取舍：
- 写操作（订单）必须评审：错一单的代价远大于一次 grader 调用；
- 分析类必须评审：结论有没有数据支撑，只有回头看才知道；
- 其它类型一旦命中关键词也评审：「查一下 A 供应商信用」六个字也要评审；
- 落在 DEFAULT 里的动作词（生成/导出/执行/安装…）同样触发评审；
- 都没有命中的末被一道长度阈值兑住：长问题通常意味着多步推理。

宁可多评审一次，也不要漏掉一个写操作。
"""

from __future__ import annotations

import asyncio
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from .config import HarnessConfig, TaskType
from .rubrics import is_trivial

#: 分类器的输入。只给任务类型名和一句话，不给完整历史：这一步要便宜。
#: ``context`` 只在上文能决定这句话指什么时才传（「第二家呢」脱离上文没有任务类型）。
CLASSIFY_PROMPT = """判断这句采购咨询属于哪一类，只回答一个词：
order（下单/改单/状态变更）、analysis（分析/对比/统计/趋势）、inventory（库存/出入库）、
supplier（供应商）、default（其它，包括闲聊与概念问题）。
{context}
问题：{question}

只输出类型名。"""

#: 指代词。命中说明这句离不开上文，不能按「问题很短」跳过评审。
_REFERENCE = re.compile(r"继续|接着|再查|再说|第二家|第三家|下一家|上面|刚才|这个|那个|这家|那家")

#: 分类器签名：给提示词，返回模型输出。
Classifier = Callable[[str], Awaitable[str]]

__all__ = [
    "CLASSIFY_PROMPT",
    "Classifier",
    "RouteDecision",
    "classify",
    "detect_task_type",
    "route",
    "route_async",
    "should_review",
]

#: 同分时的优先级。写操作最危险，所以排前面；analysis 次之（结论容易被信以为真）。
_PRIORITY: tuple[TaskType, ...] = (
    TaskType.ORDER,
    TaskType.ANALYSIS,
    TaskType.INVENTORY,
    TaskType.SUPPLIER,
)

#: 无论多短都必须评审的任务类型。
_ALWAYS_REVIEWED = frozenset({TaskType.ORDER, TaskType.ANALYSIS})

#: 触发词表在 config 里（``DEFAULT_TRIGGER_KEYWORDS`` + yaml 可覆盖）：
#: 它是声明式流程的一部分，不应该是路由算法的私有细节。


@dataclass(frozen=True, slots=True)
class RouteDecision:
    task_type: TaskType
    should_review: bool
    matched_keywords: tuple[str, ...] = ()
    reason: str = ""
    #: 结论来源：rule / model / fallback（模型也判不准）/ explicit（mode 指定）
    source: str = "rule"


def _context_block(context: str) -> str:
    """分类器看到的上一轮摘要。空上下文不占一行。"""
    text = context.strip()
    return f"\n上文（理解「继续」「第二家」这类指代）：\n{text[:800]}\n" if text else ""


def detect_task_type(message: str, config: HarnessConfig) -> tuple[TaskType, tuple[str, ...]]:
    """按关键词命中数选任务类型；同分按优先级，都没有则 DEFAULT。"""
    text = message.strip().lower()
    if not text:
        return TaskType.DEFAULT, ()

    best: TaskType = TaskType.DEFAULT
    best_hits: tuple[str, ...] = ()
    for task_type in _PRIORITY:
        hits = tuple(
            keyword for keyword in config.keywords_of(task_type) if keyword.lower() in text
        )
        if len(hits) > len(best_hits):  # 严格大于：同分时先命中的（优先级高的）胜出
            best, best_hits = task_type, hits
    return best, best_hits


def should_review(
    task_type: TaskType, message: str, config: HarnessConfig, *, context: str = ""
) -> bool:
    policy = config.review
    if policy.mode == "never":
        return False
    if policy.mode == "always":
        return True
    # 寒暄与单一概念定义没有可验收的事实，评审它们只是白花钱
    if is_trivial(message):
        return False
    # 「第二家呢」六个字，脱离上文看不出任何东西；这类追问必须回头看一眼
    if context.strip() and _REFERENCE.search(message):
        return True
    if task_type in _ALWAYS_REVIEWED:
        return True
    # 命中了已知任务类型（inventory/supplier）也算强信号：即便问题很短
    if task_type is not TaskType.DEFAULT:
        return True
    text = message.strip().lower()
    if any(keyword in text for keyword in config.review.trigger_keywords):
        return True
    return len(message.strip()) >= policy.min_length


def route(message: str, config: HarnessConfig, *, context: str = "") -> RouteDecision:
    task_type, hits = detect_task_type(message, config)
    review = should_review(task_type, message, config, context=context)
    return RouteDecision(
        task_type=task_type,
        should_review=review,
        matched_keywords=hits,
        reason=_reason(task_type, hits, review, config, message, context=context),
        source="explicit" if config.review.mode != "auto" else "rule",
    )


async def classify(
    message: str, classifier: Classifier, *, deadline: float = 8.0, context: str = ""
) -> TaskType | None:
    """让模型判一次任务类型。判不出来（超时、格式不对、说了 uncertain）返回 None。

    为什么 ``None`` 表示「拿不准」而不是默认成某一类：拿不准时上层会保守地**进入评审**，
    这类代价是「多一次 grader」，而猜错的代价是「写操作没过审」。
    """
    try:
        raw = await asyncio.wait_for(
            classifier(CLASSIFY_PROMPT.format(question=message, context=_context_block(context))),
            deadline,
        )
    except (TimeoutError, asyncio.CancelledError):
        return None
    word = re.sub(r"[^a-z]", "", raw.strip().lower()[:20])
    for task_type in TaskType:
        if word.startswith(task_type.value):
            return task_type
    return None


async def route_async(
    message: str,
    config: HarnessConfig,
    classifier: Classifier | None = None,
    *,
    context: str = "",
) -> RouteDecision:
    """规则先判，拿不准再问模型（strategy=hybrid 且给了 classifier 时）。

    规则确定的情况**不问模型**：命中关键词说明意图明确，再花一次调用只是多一份延迟。
    只有「没命中任何关键词、但问题又不短」——也就是真的含糊——才值得问。
    """
    decision = route(message, config, context=context)
    if config.review.strategy != "hybrid" or classifier is None:
        return decision
    if config.review.mode != "auto":
        # always / never 是明确指令：分类结果也不可能改变结论，那这次调用纯属浪费
        return decision
    if decision.task_type is not TaskType.DEFAULT:
        return decision
    # 短追问也要问模型：长度只说明字数，指代说明的是「这句自己说不清」
    if len(message.strip()) < config.review.min_length and not (
        context.strip() and _REFERENCE.search(message)
    ):
        return decision

    guessed = await classify(
        message,
        classifier,
        deadline=config.review.router_timeout_seconds,
        context=context,
    )
    if guessed is None:
        return RouteDecision(
            task_type=TaskType.DEFAULT,
            should_review=True,
            matched_keywords=(),
            reason="模型也判不准，保守进入评审",
            source="fallback",
        )
    return RouteDecision(
        task_type=guessed,
        should_review=should_review(guessed, message, config) or guessed in _ALWAYS_REVIEWED,
        matched_keywords=(),
        reason=f"规则未命中，模型判为 {guessed.value}",
        source="model",
    )


def _reason(
    task_type: TaskType,
    hits: tuple[str, ...],
    review: bool,
    config: HarnessConfig,
    message: str = "",
    *,
    context: str = "",
) -> str:
    if config.review.mode == "never":
        return "评审已关闭（review.mode=never）"
    if config.review.mode == "always":
        return "评审强制开启（review.mode=always）"
    where = f"命中 {list(hits)}" if hits else "没有命中关键词"
    if review:
        if context.strip() and _REFERENCE.search(message):
            return f"{where}，但指代上文（{'、'.join(_REFERENCE.findall(message))}），需要评审"
        if is_trivial(message):
            return f"{where}，寒暄/概念问题，跳过评审"
        return f"{where}，按规则需要评审"
    return f"{where}，问题较短，跳过评审"
