"""验收标准怎么拼：底线 + 任务模板 + 勾选项。

为什么要「拼」而不是每类任务写一份完整标准：完整标准会互相抄，抄着抄着就不一致了
——同一个「数字必须有出处」的底线，四份 rubric 里写着四种说法，评审器的判断就会漂。
所以拆成三层：

1. **BASELINE**：任何任务都适用的底线，不可覆盖（yaml 也改不动它）；
2. **任务模板**：该类任务额外关心的东西（分析要结论有支撑、下单要字段齐全）；
3. **CHECKS**：按需追加的检查项（有金额就加「算得对」、用了外部来源就加「标出处」）。

评审器每次拿到的都是「三层拼好的一段话」，而不是某一份模板的全文。
"""

from __future__ import annotations

import re
from collections.abc import Sequence

from .config import HarnessConfig, TaskType

__all__ = ["BASELINE", "CHECKS", "compose_rubric", "detect_checks", "is_trivial"]

#: 不可覆盖的底线。加一条之前先想清楚：它会让**每一次**评审都多一条判据。
BASELINE: str = """\
底线（任何回答都要满足）：
1. 直接回答用户问的那件事，不跑题
2. 涉及业务事实（数量、金额、状态、日期）时必须来自真实工具返回，不能凭印象
3. 没有数据就明说缺什么，不允许用「大约」「可能」填补空白
4. 不编造工具名、字段名或单号
"""

#: 可勾选的检查项。detect_checks 按上下文自动勾，也允许调用方显式传。
CHECKS: dict[str, str] = {
    "calculation": "涉及计算时，算式与结果一致，金额保留两位小数",
    "sources": "引用了外部或历史数据时，注明来自哪个工具/哪一次查询",
    "constraints": "遵守了用户给出的约束（数量、时间范围、指定供应商）",
    "comparison": "做对比时给出同一口径下的多个对象，不只说其中一方",
    "artifact": "生成了文件或图表时，说明文件名与用途",
}


def detect_checks(question: str, tool_names: Sequence[str] = ()) -> tuple[str, ...]:
    """按提问与已调工具自动勾选检查项。

    只用规则：这里每多一次模型调用，评审成本就翻一倍，而漏勾的代价只是「少一条判据」，
    比误勾（凭空要求它引用不存在的来源）小得多。
    """
    picked: list[str] = []
    text = question.lower()
    if any(word in text for word in ("多少", "合计", "总价", "金额", "算", "换算")):
        picked.append("calculation")
    if any(word in text for word in ("对比", "比较", "哪个更", "哪家")):
        picked.append("comparison")
    if any(word in text for word in ("指定", "只要", "仅限", "不超过", "以内")):
        picked.append("constraints")
    if any(name in {"web_search", "web_fetch"} for name in tool_names):
        picked.append("sources")
    artifact_tools = {"generate_document", "generate_table_report", "render_chart"}
    if any(name in artifact_tools for name in tool_names):
        picked.append("artifact")
    return tuple(picked)


def compose_rubric(
    task_type: TaskType,
    config: HarnessConfig,
    *,
    checks: Sequence[str] = (),
) -> str:
    """拼出这次评审用的完整标准。**顺序固定**：底线 → 模板 → 勾选项。"""
    parts = [BASELINE.rstrip(), config.rubric_for(task_type).strip()]
    extra = [CHECKS[name] for name in checks if name in CHECKS]
    if extra:
        parts.append("本次额外检查：\n" + "\n".join(f"- {item}" for item in extra))
    return "\n\n".join(parts)


#: 纯寒暄/感谢：评审它们纯属浪费一次模型调用。
_TRIVIAL = re.compile(
    r"^\s*(你好|您好|hi|hello|嗨|在吗|谢谢|谢了|thanks|thx|收到|好的|ok|嗯|早|"
    r"晚上好)[\s!！。.,，~～？?]*$",
    re.IGNORECASE,
)

#: 「X 是什么」这类单一概念定义：没有业务事实，也就没有可验收的东西。
#: 中间不许有标点：一旦有逗号，它就不是「单一概念」了（「什么是安全库存，
#: 我们够吗」是在问业务，不是在问定义）。
_DEFINITION = re.compile(r"^\s*(什么是|啥是|解释一下)\s*[^\s，。,.！!？?]{1,12}\s*[?？]?\s*$")


def is_trivial(message: str) -> bool:
    """这句话值不值得评审。只认两种明确形态，其余一律按「值得」处理。"""
    text = message.strip()
    if not text:
        return True
    return bool(_TRIVIAL.match(text) or _DEFINITION.match(text))
