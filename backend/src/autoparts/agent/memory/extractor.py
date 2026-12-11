"""从对话里抽取记忆（纯规则、确定性、零 LLM 调用）。

覆盖 ``STABLE_PREFERENCE_KEYS`` 声明的全部偏好维度，外加 recent_suppliers /
recent_queries。抽不到的字段不会出现在返回的 dict 里。

为什么不让模型自己决定记什么：记忆写入是**成本与污染**的双重入口——
每轮多一次模型调用是成本，把「这次要查的东西」记成「长期偏好」是污染，
之后每一轮都在引用一个过期的事实。规则会漏记，但不会瞎记。
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import Any

from .config import DEFAULT_MEMORY_CONFIG, MemoryConfig

__all__ = [
    "CHART_KEYWORDS",
    "OUTPUT_KEYWORDS",
    "PREFERENCE_TRIGGERS",
    "extract_preferences",
    "summarize_episode",
]

# ---------------------------------------------------------------- 关键词表

CHART_KEYWORDS = {
    "饼图": "pie",
    "饼状图": "pie",
    "环形图": "donut",
    "圆环图": "donut",
    "柱状图": "bar",
    "柱图": "bar",
    "条形图": "bar",
    "折线图": "line",
    "趋势图": "line",
    "曲线图": "line",
    "散点图": "scatter",
    "雷达图": "radar",
    "热力图": "heatmap",
    "面积图": "area",
}

OUTPUT_KEYWORDS = {
    "表格": "table",
    "json": "json",
    "markdown": "markdown",
    "列表": "list",
    "图表": "chart",
}

CURRENCY_KEYWORDS = {
    "美元": "USD",
    "美金": "USD",
    "usd": "USD",
    "人民币": "CNY",
    "cny": "CNY",
    "rmb": "CNY",
    "元": "CNY",
}

LANGUAGE_KEYWORDS = {
    "英文": "en",
    "english": "en",
    "英语": "en",
    "中文": "zh",
    "汉语": "zh",
    "chinese": "zh",
}

#: 明确的「这是一个长期偏好」的信号词
PREFERENCE_TRIGGERS = (
    "以后",
    "默认",
    "总是",
    "都用",
    "统一",
    "改成",
    "换成",
    "改为",
    "别用",
    "不要再用",
    "记住",
    "记住了",
    "prefer",
)

#: 祈使/指令性语境，配合关键词即可判定为偏好
IMPERATIVE_HINTS = (
    "用",
    "输出",
    "展示",
    "生成",
    "画",
    "来",
    "给我",
    "按",
    "格式",
    "结算",
    "计价",
)

#: 否定/临时语境：这些子句里的关键词不能当成偏好写下来。
_NEGATIVE = re.compile(
    r"不要|别用|不用|不想|不喜欢|不再|不能|无需|这次|本次|临时|仅此|don't|do not"
)

_SUPPLIER_SPLIT_RE = re.compile(r"[，。；！？、,.;!?\s和及与()（）:：]+")
_SUPPLIER_NAME_RE = re.compile(r"([\u4e00-\u9fffA-Za-z0-9]{2,12})(?:供应商|公司|厂家|集团)")
#: "钱江摩托这两家供应商" 里的"这两家"是指示/量词，不是名字的一部分
_SUPPLIER_TRAILING_NOISE = "这两那的几家等了的"


# ---------------------------------------------------------------- 消息工具


def _role_of(message: Any) -> str:
    role = getattr(message, "type", None)
    if isinstance(role, str) and role:
        return role
    role = getattr(message, "role", None)
    if isinstance(role, str) and role:
        return str(role)
    return str(message.__class__.__name__).lower()


def _content_of(message: Any) -> str:
    content = getattr(message, "content", None)
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for block in content:
            if isinstance(block, str):
                parts.append(block)
            elif isinstance(block, dict) and isinstance(block.get("text"), str):
                parts.append(block["text"])
        return " ".join(parts)
    return ""


def _tool_calls_of(message: Any) -> list[dict[str, Any]]:
    calls = getattr(message, "tool_calls", None)
    if isinstance(calls, list):
        return [call for call in calls if isinstance(call, dict)]
    return []


def _tool_name_of(message: Any) -> str:
    name = getattr(message, "name", None)
    return str(name) if isinstance(name, str) else ""


# ---------------------------------------------------------------- 偏好抽取


def _has_trigger(text: str) -> bool:
    return any(trigger in text for trigger in PREFERENCE_TRIGGERS)


def _has_imperative(text: str) -> bool:
    return any(hint in text for hint in IMPERATIVE_HINTS)


def _pick(text: str, table: Mapping[str, str], *, require_trigger: bool) -> str | None:
    """在一段文本里按关键词表取值。

    长键优先匹配（"饼状图" 要先于 "饼图"），避免子串误命中。
    """
    explicit = _has_trigger(text)
    if require_trigger and not explicit:
        return None
    if not explicit and not _has_imperative(text):
        return None
    selected = None
    # 优先取最后一个肯定子句；否定/临时语境不写进记忆。
    for clause in re.split(r"[，。；！？,;!?]|改成|改为|换成", text):
        if _NEGATIVE.search(clause):
            continue
        for keyword in sorted(table, key=len, reverse=True):
            if keyword in clause:
                selected = str(table[keyword])
                break
    return selected


def _extract_supplier_names(text: str) -> list[str]:
    """从用户原话里兜底抽供应商名。

    优先使用工具调用参数（见 ``_collect_tool_entities``），这里只在拿不到参数时用：
    先按分隔符切片段，再匹配「X + 供应商/公司/厂家/集团」，最后剥掉指示词。
    宁可少抽，也不抽出一长串废话。
    """
    names: list[str] = []
    for chunk in _SUPPLIER_SPLIT_RE.split(text or ""):
        if not chunk:
            continue
        for match in _SUPPLIER_NAME_RE.finditer(chunk):
            name = match.group(1).strip(_SUPPLIER_TRAILING_NOISE)
            if len(name) >= 2 and name not in names:
                names.append(name)
    return names


def _collect_tool_entities(messages: Sequence[Any]) -> dict[str, list[str]]:
    """从工具调用参数里收集实体（供应商、零部件），比正则稳。"""
    suppliers: list[str] = []
    parts: list[str] = []
    for message in messages:
        for call in _tool_calls_of(message):
            name = str(call.get("name") or "").lower()
            args = call.get("args")
            if not isinstance(args, dict):
                continue
            for arg_key, value in args.items():
                if not isinstance(value, str) or not value.strip():
                    continue
                low = arg_key.lower()
                text = value.strip()
                if "supplier" in name or "supplier" in low:
                    if text not in suppliers:
                        suppliers.append(text)
                elif ("part" in name or "part" in low) and text not in parts:
                    parts.append(text)
    return {"suppliers": suppliers, "parts": parts}


def extract_preferences(
    messages: Sequence[Any],
    config: MemoryConfig | None = None,
    max_messages: int = 30,
) -> dict[str, Any]:
    """从最近的消息里抽取偏好增量，只返回**确实抽到**的字段。"""
    cfg = config or DEFAULT_MEMORY_CONFIG
    window = list(messages or [])[-max_messages:] if messages else []
    if not window:
        return {}

    updates: dict[str, Any] = {}

    for message in window:
        if _role_of(message) not in ("human", "user"):
            continue
        text = _content_of(message).strip()
        if not text:
            continue
        lowered = text.lower()

        for field, table in (
            ("preferred_chart_type", CHART_KEYWORDS),
            ("preferred_output", OUTPUT_KEYWORDS),
            ("preferred_currency", CURRENCY_KEYWORDS),
            ("preferred_language", LANGUAGE_KEYWORDS),
        ):
            picked = _pick(lowered, table, require_trigger=False)
            if picked:
                updates[field] = picked

    # 最近查询：用户原话（去重、截断）
    recent_queries: list[str] = []
    for message in reversed(window):
        if _role_of(message) not in ("human", "user"):
            continue
        text = _content_of(message).strip().replace("\n", " ")
        if not text or text in recent_queries:
            continue
        recent_queries.append(text[:60])
        if len(recent_queries) >= cfg.max_recent_queries:
            break
    if recent_queries:
        updates["recent_queries"] = recent_queries

    # 最近供应商：优先取工具调用参数，其次回落到正则
    entities = _collect_tool_entities(window)
    suppliers: list[str] = list(entities.get("suppliers", []))
    if not suppliers:
        for message in window:
            if _role_of(message) not in ("human", "user"):
                continue
            for name in _extract_supplier_names(_content_of(message)):
                if name not in suppliers:
                    suppliers.append(name)
    if suppliers:
        updates["recent_suppliers"] = suppliers[: cfg.max_recent_suppliers]

    return updates


# ---------------------------------------------------------------- 情节摘要


def _classify(text: str, task_types: Mapping[str, Sequence[str]]) -> str:
    for task_type, keywords in task_types.items():
        if any(keyword in text for keyword in keywords):
            return str(task_type)
    return "general"


def summarize_episode(
    messages: Sequence[Any],
    config: MemoryConfig | None = None,
    thread_id: str = "",
    task_types: Mapping[str, Sequence[str]] | None = None,
) -> dict[str, Any]:
    """把一轮会话压成一条情节记忆。"""
    cfg = config or DEFAULT_MEMORY_CONFIG
    window = list(messages or [])
    if not window:
        return {}

    goal = ""
    for message in window:
        if _role_of(message) in ("human", "user"):
            goal = _content_of(message).strip().replace("\n", " ")
            break

    outcome = ""
    for message in reversed(window):
        if _role_of(message) in ("ai", "assistant"):
            text = _content_of(message).strip().replace("\n", " ")
            if text:
                outcome = text
                break

    tools: list[str] = []
    for message in window:
        for call in _tool_calls_of(message):
            name = str(call.get("name") or "")
            if name and name not in tools:
                tools.append(name)
        standalone = _tool_name_of(message)
        if standalone and _role_of(message) == "tool" and standalone not in tools:
            tools.append(standalone)

    limit = max(80, cfg.episode_summary_chars)
    summary_parts: list[str] = []
    if goal:
        summary_parts.append(f"目标：{goal[:120]}")
    if outcome:
        summary_parts.append(f"结论：{outcome[:limit]}")
    summary = " ｜ ".join(summary_parts) or "（无有效内容）"

    task_type = _classify(f"{goal} {outcome}", task_types or {})
    tags = [task_type]
    if tools:
        tags.append("tools")

    return {
        "goal": goal[:200],
        "summary": summary,
        "task_type": task_type,
        "tags": tags,
        "tools": tools[:20],
        "turns": sum(1 for message in window if _role_of(message) in ("human", "user")),
        "thread_id": thread_id,
    }
