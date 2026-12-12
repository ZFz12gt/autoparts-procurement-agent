"""Harness 声明式配置：阶段标签、评审策略、任务类型关键词、评审标准、可观测开关。

「改流程不改代码」是这里唯一的动机。但声明式配置有个通病：**写错了没人知道**——
少一个空格、阶段顺序颠倒，程序要么用默认值悄悄跑起来，要么在运行时炸在无关的地方。

所以约定是：**校验失败就降级，并且必须说出来**。
- 降级：用内置默认配置继续跑，一次配置写错不该让整个服务起不来；
- 必须说出来：``config.problems`` 里逐条记录哪一项不合法，启动日志打 ERROR。
  「配置写了但静默不生效」比「起不来」更难查，所以降级绝不等于沉默。

任务类型词表也在这里：它是配置的键（yaml 里 task_types 的 key），不是路由算法的私有
细节。路由（C29）只负责「按这张表匹配」，不负责定义有哪些类型。
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Literal

import yaml

from ...settings import Settings, get_settings
from ...shared.log import get_logger
from .phases import PHASE_LABELS, PHASE_ORDER, Phase

__all__ = [
    "DEFAULT_CONFIG",
    "DEFAULT_TRIGGER_KEYWORDS",
    "HarnessConfig",
    "ReviewPolicy",
    "TaskType",
    "load_harness_config",
]

logger = get_logger(__name__)

ReviewMode = Literal["auto", "always", "never"]
ReviewStrategy = Literal["rules", "hybrid"]


class TaskType(StrEnum):
    """任务类型。决定用哪份评审标准，也决定要不要评审。"""

    DEFAULT = "default"
    ANALYSIS = "analysis"
    ORDER = "order"
    INVENTORY = "inventory"
    SUPPLIER = "supplier"


#: 内置默认评审标准。yaml 里没写时用它——评审标准缺失等于没有验收条件。
DEFAULT_RUBRIC = """\
1. 完整回答用户的问题，未遗漏关键信息
2. 涉及业务事实时必须有真实工具证据；概念说明不强制调用 ERP
3. 输出用 Markdown；列表数据用表格（前端按 Markdown 渲染）
4. 金额保留两位小数，日期用 yyyy-MM-dd
5. 结论有依据，建议仅在用户要求时给出
"""


#: 触发评审的关键词。命中任意一个就要评审。
#:
#: 为什么要这张表：任务类型词表只能盖住「库存/供应商/订单/分析」这四类，而真正需要
#: 回头看一眼的还有「生成报告」「导出文件」「安装脚本」这些落在 DEFAULT 里的动作。
#: 只看长度阈值不够——「统计库存预警」只有六个字，恰好低于阈值，就这么白白跳过评审。
DEFAULT_TRIGGER_KEYWORDS: tuple[str, ...] = (
    "查询",
    "搜索",
    "获取",
    "列出",
    "统计",
    "分析",
    "对比",
    "比较",
    "评估",
    "报表",
    "报告",
    "图表",
    "下单",
    "采购",
    "订单",
    "审批",
    "创建",
    "修改",
    "删除",
    "库存",
    "入库",
    "出库",
    "盘点",
    "预警",
    "供应商",
    "供货",
    "价格",
    "报价",
    "生成",
    "导出",
    "下载",
    "上传",
    "安装",
    "配置",
    "执行",
    "调用",
    "脚本",
    "代码",
    "文件",
    "批量",
    "验证",
    "检查",
    "审查",
    "复核",
    "评审",
    "验收",
    "完整",
    "详细",
    "请帮我做",
)


@dataclass(frozen=True, slots=True)
class ReviewPolicy:
    """评审策略。数值范围在这里守，越界就是配置错，不是「运行期再看」。"""

    mode: ReviewMode = "auto"
    strategy: ReviewStrategy = "hybrid"
    #: grader 的超时。评审挂在这里就是挂，但不能拖住用户。
    timeout_seconds: float = 8.0
    #: 分类器的超时。它比 grader 急：多等一秒只是让「要不要评审」晚一点知道，
    #: 而用户在等第一帧。所以两个值分开配。
    router_timeout_seconds: float = 8.0
    max_iterations: int = 3
    min_length: int = 50
    #: grader 用的模型名（不写＝THINKING_PROFILE 的默认）。评审是单次调用，
    #: 没有必须用推理模型的理由：换成便宜的对话模型能省钱不少。
    model: str | None = None
    trigger_keywords: tuple[str, ...] = DEFAULT_TRIGGER_KEYWORDS


@dataclass(frozen=True, slots=True)
class HarnessConfig:
    """一份可用的 Harness 配置。``source`` 与 ``problems`` 说明它是怎么来的。"""

    labels: Mapping[Phase, str]
    review: ReviewPolicy
    task_types: Mapping[TaskType, tuple[str, ...]]
    rubrics: Mapping[str, str]
    #: 阶段流转要不要落 trace。关掉只是不再存，不影响对话——排查线上问题时
    #: 想临时止血，不用改代码重发版。
    trace_phase_transitions: bool = True
    source: Literal["file", "default"] = "default"
    problems: tuple[str, ...] = ()

    @property
    def degraded(self) -> bool:
        return bool(self.problems)

    def rubric_for(self, task_type: TaskType) -> str:
        return self.rubrics.get(task_type.value, self.rubrics["default"])

    def keywords_of(self, task_type: TaskType) -> tuple[str, ...]:
        return self.task_types.get(task_type, ())


DEFAULT_TASK_TYPES: dict[TaskType, tuple[str, ...]] = {
    TaskType.ANALYSIS: ("分析", "对比", "统计", "趋势", "报表", "报告", "评估", "为什么"),
    TaskType.ORDER: ("下单", "采购单", "创建订单", "修改订单", "审批", "发货", "收货"),
    TaskType.INVENTORY: ("库存", "入库", "出库", "盘点", "预警", "缺货"),
    TaskType.SUPPLIER: ("供应商", "供货", "信用", "交期", "货源"),
}

DEFAULT_RUBRICS: dict[str, str] = {
    "default": DEFAULT_RUBRIC,
    "analysis": """\
1. 如需 ERP 数据，通过工具获取并说明数据来源
2. 对数据做了清洗与汇总，给出关键指标（总量/均值/异常项）
3. 结论有明确的数据支撑，不只罗列数字
4. 建议可执行（说到具体零部件或订单）
""",
    "order": """\
1. 订单字段完整：订单号、明细、数量、单价
2. 缺失字段时向用户询问，未擅自假设
3. 数量 >= 1、单价 > 0、零部件 ID 有效
4. 写操作已进入人工审批，未绕过
""",
    "inventory": """\
1. 使用库存工具获取真实数据，未凭经验估算
2. 涉及预警时准确识别低于安全库存的项，并给出缺口数量
3. 涉及出入库时核对了数量与库存余量
""",
    "supplier": """\
1. 使用供应商工具获取真实数据
2. 展示了信用评级、合作状态、交期等决策相关字段
3. 涉及对比时给出明确维度，未只给结论
""",
}

DEFAULT_CONFIG = HarnessConfig(
    labels=PHASE_LABELS,
    review=ReviewPolicy(),
    task_types=DEFAULT_TASK_TYPES,
    rubrics=DEFAULT_RUBRICS,
)


def load_harness_config(
    path: Path | str | None = None,
    *,
    settings: Settings | None = None,
) -> HarnessConfig:
    """读配置。任何问题都降级到默认值，并把原因写进 ``problems``。"""
    target = Path(path) if path is not None else Path((settings or get_settings()).harness_config)

    if not target.is_file():
        return _degrade(f"配置文件不存在：{target}")

    try:
        raw = yaml.safe_load(target.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as exc:
        return _degrade(f"配置文件无法解析：{exc}")

    if not isinstance(raw, dict):
        return _degrade("配置文件顶层必须是 mapping（阶段/评审/任务类型/标准）")

    return _build(raw)


def _build(raw: Mapping[str, object]) -> HarnessConfig:
    """分四段校验，每段各自收集问题：一段写坏不该掩盖另一段的问题。"""
    labels, phase_problems = _parse_phases(raw.get("phases"))
    review, review_problems = _parse_review(raw.get("review"))
    task_types, task_problems = _parse_task_types(raw.get("task_types"))
    rubrics, rubric_problems = _parse_rubrics(raw.get("rubrics"))
    trace_phase_transitions, obs_problems = _parse_observability(raw.get("observability"))

    problems = [
        *phase_problems,
        *review_problems,
        *task_problems,
        *rubric_problems,
        *obs_problems,
    ]
    if problems:
        return _degrade(*problems)
    return HarnessConfig(
        labels=labels,
        review=review,
        task_types=task_types,
        rubrics=rubrics,
        trace_phase_transitions=trace_phase_transitions,
        source="file",
    )


def _degrade(*problems: str) -> HarnessConfig:
    for problem in problems:
        logger.error("harness 配置不合法，已降级为默认值：%s", problem)
    return HarnessConfig(
        labels=DEFAULT_CONFIG.labels,
        review=DEFAULT_CONFIG.review,
        task_types=DEFAULT_CONFIG.task_types,
        rubrics=DEFAULT_CONFIG.rubrics,
        source="default",
        problems=tuple(problems),
    )


# ---------------------------------------------------------------- 各段校验


def _parse_phases(value: object) -> tuple[Mapping[Phase, str], list[str]]:
    problems: list[str] = []
    if not isinstance(value, list) or not value:
        return PHASE_LABELS, ["phases 必须是非空列表"]

    names: list[str] = []
    labels: dict[Phase, str] = {}
    for index, item in enumerate(value):
        if not isinstance(item, dict) or "name" not in item:
            problems.append(f"phases[{index}] 必须是含 name 的 mapping")
            continue
        names.append(str(item["name"]))
        label = str(item.get("label") or "").strip()
        try:
            phase = Phase(str(item["name"]))
        except ValueError:
            problems.append(f"phases[{index}].name 不是已知阶段：{item['name']!r}")
            continue
        labels[phase] = label or PHASE_LABELS[phase]

    expected = [phase.value for phase in PHASE_ORDER]
    if names and names != expected:
        problems.append(f"phases 必须恰好是 {expected}（顺序即流转顺序），收到 {names}")
    return (labels or PHASE_LABELS), problems


def _parse_review(value: object) -> tuple[ReviewPolicy, list[str]]:
    problems: list[str] = []
    if value is None:
        return DEFAULT_CONFIG.review, problems
    if not isinstance(value, dict):
        return DEFAULT_CONFIG.review, ["review 必须是 mapping"]

    mode = str(value.get("mode", "auto"))
    if mode not in ("auto", "always", "never"):
        problems.append(f"review.mode 只能是 auto/always/never，收到 {mode!r}")

    strategy = str(value.get("strategy", "hybrid"))
    if strategy not in ("rules", "hybrid"):
        problems.append(f"review.strategy 只能是 rules/hybrid，收到 {strategy!r}")

    timeout = _number(value.get("timeout_seconds", 8), "review.timeout_seconds", problems)
    if timeout is not None and not 0.5 <= timeout <= 60:
        problems.append(f"review.timeout_seconds 必须在 0.5~60 之间，收到 {timeout}")

    router_timeout = _number(
        value.get("router_timeout_seconds", 8), "review.router_timeout_seconds", problems
    )
    if router_timeout is not None and not 0.5 <= router_timeout <= 60:
        problems.append(f"review.router_timeout_seconds 必须在 0.5~60 之间，收到 {router_timeout}")

    iterations = _integer(value.get("max_iterations", 3), "review.max_iterations", problems)
    if iterations is not None and not 1 <= iterations <= 5:
        problems.append(f"review.max_iterations 必须在 1~5 之间，收到 {iterations}")

    min_length = _integer(value.get("min_length", 50), "review.min_length", problems)
    if min_length is not None and min_length < 0:
        problems.append(f"review.min_length 不能为负，收到 {min_length}")

    # 写错的模型名拦不住（要到打分时才会 404），但空字符串/非字符串一定拦：
    # 它只会让 grader 莫名地不说话。
    raw_model = value.get("model")
    model: str | None = None
    if raw_model is not None:
        if not isinstance(raw_model, str) or not raw_model.strip():
            problems.append(f"review.model 必须是模型名或 null，收到 {raw_model!r}")
        else:
            model = raw_model.strip()

    trigger_keywords = _parse_trigger_keywords(value.get("trigger_keywords"), problems)

    if problems:
        return DEFAULT_CONFIG.review, problems
    return ReviewPolicy(
        mode=mode,  # type: ignore[arg-type]
        strategy=strategy,  # type: ignore[arg-type]
        timeout_seconds=float(timeout if timeout is not None else 8.0),
        router_timeout_seconds=float(router_timeout if router_timeout is not None else 8.0),
        max_iterations=int(iterations if iterations is not None else 3),
        min_length=int(min_length if min_length is not None else 50),
        model=model,
        trigger_keywords=(
            trigger_keywords if trigger_keywords is not None else DEFAULT_TRIGGER_KEYWORDS
        ),
    ), problems


def _parse_trigger_keywords(value: object, problems: list[str]) -> tuple[str, ...] | None:
    """触发词表。不写就用内置表；写了就必须是一串非空字符串。"""
    if value is None:
        return None
    if not isinstance(value, list):
        problems.append("review.trigger_keywords 必须是关键词列表")
        return None
    cleaned = tuple(str(word).strip() for word in value if str(word).strip())
    if not cleaned:
        problems.append("review.trigger_keywords 是空的：空表等于关掉「关键词触发评审」")
        return None
    return cleaned


def _parse_task_types(value: object) -> tuple[Mapping[TaskType, tuple[str, ...]], list[str]]:
    problems: list[str] = []
    if value is None:
        return DEFAULT_TASK_TYPES, problems
    if not isinstance(value, dict):
        return DEFAULT_TASK_TYPES, ["task_types 必须是 mapping"]

    parsed: dict[TaskType, tuple[str, ...]] = {}
    for key, keywords in value.items():
        try:
            task_type = TaskType(str(key))
        except ValueError:
            problems.append(f"task_types 出现未知任务类型：{key!r}")
            continue
        if task_type is TaskType.DEFAULT:
            problems.append("task_types 不能给 default 配关键词（它是兜底类型）")
            continue
        if not isinstance(keywords, list) or not keywords:
            problems.append(f"task_types.{key} 必须是非空关键词列表")
            continue
        cleaned = tuple(str(word).strip() for word in keywords if str(word).strip())
        if not cleaned:
            problems.append(f"task_types.{key} 的关键词全是空白")
            continue
        parsed[task_type] = cleaned

    return (parsed or DEFAULT_TASK_TYPES), problems


def _parse_rubrics(value: object) -> tuple[Mapping[str, str], list[str]]:
    problems: list[str] = []
    if value is None:
        return DEFAULT_RUBRICS, problems
    if not isinstance(value, dict):
        return DEFAULT_RUBRICS, ["rubrics 必须是 mapping"]

    parsed = dict(DEFAULT_RUBRICS)
    for key, text in value.items():
        body = str(text or "").strip()
        if not body:
            problems.append(f"rubrics.{key} 是空的：没有验收标准的评审等于没有评审")
            continue
        parsed[str(key)] = body

    return parsed, problems


def _parse_observability(value: object) -> tuple[bool, list[str]]:
    """可观测开关。缺省为开：默认行为不该因为少写一段配置而悄悄变。"""
    problems: list[str] = []
    if value is None:
        return DEFAULT_CONFIG.trace_phase_transitions, problems
    if not isinstance(value, dict):
        return DEFAULT_CONFIG.trace_phase_transitions, ["observability 必须是 mapping"]

    flag = value.get("trace_phase_transitions", True)
    if not isinstance(flag, bool):
        problems.append(f"observability.trace_phase_transitions 必须是布尔值，收到 {flag!r}")
        return DEFAULT_CONFIG.trace_phase_transitions, problems
    return flag, problems


def _number(value: object, field: str, problems: list[str]) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        problems.append(f"{field} 必须是数字，收到 {value!r}")
        return None
    return float(value)


def _integer(value: object, field: str, problems: list[str]) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int):
        problems.append(f"{field} 必须是整数，收到 {value!r}")
        return None
    return value
