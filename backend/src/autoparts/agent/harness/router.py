"""任务类型识别与「要不要评审」。

为什么用规则而不是让模型自己判断任务类型：这一步必须**便宜且确定**。每轮对话先花一次
模型调用去分类，等于给每个「你好」加一次延迟和一分钱；而且分类结果不稳定时，同一个
问题有时评审有时不评审，用户会觉得系统抽风。

规则的上限也要承认：关键词命中不了「这玩意儿还能用多久」这种说法，所以兜底是
``TaskType.DEFAULT`` + 长度阈值，而不是硬猜成某一类。宁可少评审一次，也不要走错分支。

评审触发的取舍：
- 写操作（订单）必须评审：错一单的代价远大于一次 grader 调用；
- 分析类必须评审：结论有没有数据支撑，只有回头看才知道；
- 单点查询（库存/供应商）默认不评审：模型只要照抄工具返回就是对的；
- 但**长问题**一律评审：长问题通常意味着多步推理，风险不按类型分布。
"""

from __future__ import annotations

from dataclasses import dataclass

from .config import HarnessConfig, TaskType

__all__ = ["RouteDecision", "detect_task_type", "route", "should_review"]

#: 同分时的优先级。写操作最危险，所以排前面；analysis 次之（结论容易被信以为真）。
_PRIORITY: tuple[TaskType, ...] = (
    TaskType.ORDER,
    TaskType.ANALYSIS,
    TaskType.INVENTORY,
    TaskType.SUPPLIER,
)

#: 无论多短都必须评审的任务类型。
_ALWAYS_REVIEWED = frozenset({TaskType.ORDER, TaskType.ANALYSIS})


@dataclass(frozen=True, slots=True)
class RouteDecision:
    task_type: TaskType
    should_review: bool
    matched_keywords: tuple[str, ...] = ()
    reason: str = ""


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


def should_review(task_type: TaskType, message: str, config: HarnessConfig) -> bool:
    policy = config.review
    if policy.mode == "never":
        return False
    if policy.mode == "always":
        return True
    if task_type in _ALWAYS_REVIEWED:
        return True
    return len(message.strip()) >= policy.min_length


def route(message: str, config: HarnessConfig) -> RouteDecision:
    task_type, hits = detect_task_type(message, config)
    review = should_review(task_type, message, config)
    return RouteDecision(
        task_type=task_type,
        should_review=review,
        matched_keywords=hits,
        reason=_reason(task_type, hits, review, config),
    )


def _reason(
    task_type: TaskType, hits: tuple[str, ...], review: bool, config: HarnessConfig
) -> str:
    if config.review.mode == "never":
        return "评审已关闭（review.mode=never）"
    if config.review.mode == "always":
        return "评审强制开启（review.mode=always）"
    where = f"命中 {list(hits)}" if hits else "没有命中关键词"
    if review:
        return f"{where}，按规则需要评审"
    return f"{where}，单点查询且问题较短，跳过评审"
