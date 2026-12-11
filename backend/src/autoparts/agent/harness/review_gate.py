"""评审门：回答是否满足验收标准。

三档判定，含义都是「接下来干什么」：
- ``pass``：放行，把答案交给用户；
- ``revise``：打回重做，把原因喂给模型（这是回路，不是失败）；
- ``timeout``：评审自己没给出结论（超时/报错/输出看不懂）→ **放行**。

最后一档是刻意选的。评审是个附加保障，不是主流程：为了它把一个已经生成的答案丢掉，
用户看到的是一次「莫名其妙的重试」。所以评审挂掉时降级放行，只在日志里留证据——
**宁可漏审一次，也不要让评审器成为新的故障源**。

策略分两档（来自配置）：
- ``rules``：只用本地规则，不额外调模型（省钱、零延迟）；
- ``hybrid``：规则能判的当场判（空答案、说要数字却一个数字都没有），判不了的才问模型。
  「规则先判」不只是省钱：它保证了最基础的事实（回答里有数字）不依赖任何模型。
"""

from __future__ import annotations

import asyncio
import json
import re
import time
from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Any, Protocol

from langchain_core.messages import HumanMessage, SystemMessage

from ...shared.errors import AppError
from ...shared.log import get_logger
from .config import HarnessConfig, TaskType
from .rubrics import compose_rubric, detect_checks

__all__ = ["ReviewGate", "ReviewOutcome", "Verdict"]

logger = get_logger(__name__)

#: 判定输出从这里抠 JSON：模型常在 JSON 前后加「好的，结论如下」这类话。
_JSON_BLOCK = re.compile(r"\{.*\}", re.S)

#: 数字（含两位小数金额）。用于「说要数据，却一个数都没有」这条规则。
_NUMBER = re.compile(r"\d")


class Verdict(StrEnum):
    # RUF/S 的「硬编码密码」误报：这三个是判定结果，不是凭据
    PASS = "pass"  # noqa: S105
    REVISE = "revise"
    TIMEOUT = "timeout"


@dataclass(frozen=True, slots=True)
class ReviewOutcome:
    verdict: Verdict
    reason: str = ""
    latency_ms: int = 0
    by: str = "rules"
    #: 逐条标准的命中情况：``[{"text": 标准, "satisfied": bool}]``。
    #: 拿不到就空——只给结论不给依据，用户无法判断「它到底按什么标准打回」。
    criteria: tuple[dict[str, Any], ...] = ()

    @property
    def passed(self) -> bool:
        """timeout 也算通过：评审器自身的故障不该惩罚用户。"""
        return self.verdict is not Verdict.REVISE


class ChatInvoker(Protocol):
    """只要求 ``ainvoke``：评审不需要流式、不需要绑工具，也不该因此绑定具体模型类。"""

    async def ainvoke(self, input: Any, **kwargs: Any) -> Any: ...


GRADER_PROMPT = """你是采购系统的评审员。判断「回答」是否满足「验收标准」。

只输出一个 JSON 对象，不要任何解释：
{{"verdict": "pass" 或 "revise", "reason": "一句话说明原因",
  "criteria": [{{"index": 1, "satisfied": true}}, ...]}}

``criteria`` 按验收标准的序号逐条给判断（1 开始），不要多写不要少写。

判断原则：
- 验收标准里明确要求的事实缺失（例如要求金额却没给金额）→ revise；
- 只是措辞、格式、详略程度不满意 → pass（这是采购助手，不是作文比赛）；
- 拿不准时选 pass：宁可少打回一次，也不要让用户无限重试。

【验收标准】
{rubric}

【用户问题】
{question}

【回答】
{answer}
"""


class ReviewGate:
    """按配置判定一次回答。"""

    def __init__(self, config: HarnessConfig, *, grader: ChatInvoker | None = None) -> None:
        self._config = config
        self._grader = grader

    async def evaluate(
        self,
        *,
        question: str,
        answer: str,
        task_type: TaskType = TaskType.DEFAULT,
        tool_names: Sequence[str] = (),
    ) -> ReviewOutcome:
        policy = self._config.review
        if policy.mode == "never":
            return ReviewOutcome(Verdict.PASS, "评审已关闭", by="policy")

        problem = _rule_problem(question, answer)
        if problem is not None:
            return ReviewOutcome(Verdict.REVISE, problem, by="rules")

        if policy.strategy == "rules" or self._grader is None:
            return ReviewOutcome(Verdict.PASS, "本地规则未发现问题", by="rules")

        # 评审标准按「底线 + 任务模板 + 本次勾选项」临时拼：勾选项取决于这轮实际调了什么工具，
        # 固定 rubric 要么漏判（没要求出处）要么误判（要求了不存在的产物说明）。
        rubric = compose_rubric(task_type, self._config, checks=detect_checks(question, tool_names))
        return await self._ask_model(question, answer, rubric)

    async def _ask_model(self, question: str, answer: str, rubric: str) -> ReviewOutcome:
        if self._grader is None:  # pragma: no cover - 由 evaluate 保证
            raise AssertionError("grader 未注入")

        prompt = GRADER_PROMPT.format(rubric=rubric, question=question, answer=answer)
        started = time.perf_counter()
        try:
            messages = [
                SystemMessage(content="你是严格的评审员，只输出 JSON。"),
                HumanMessage(content=prompt),
            ]
            response = await asyncio.wait_for(
                self._grader.ainvoke(messages),
                timeout=self._config.review.timeout_seconds,
            )
        except TimeoutError:
            return _degraded(started, f"评审超时（>{self._config.review.timeout_seconds}s）")
        except AppError as exc:
            return _degraded(started, f"评审失败：{exc.message}")
        except Exception as exc:
            logger.warning("review grader failed: %s", exc)
            return _degraded(started, f"评审异常：{exc}")

        return _parse_outcome(response, started, rubric)


def _parse_outcome(response: Any, started: float, rubric: str = "") -> ReviewOutcome:
    """解析模型输出。看不懂就放行——见模块文档里的理由。"""
    text = getattr(response, "content", response)
    if not isinstance(text, str):
        text = str(text)
    match = _JSON_BLOCK.search(text)
    if match is None:
        logger.warning("review grader returned no JSON: %s", text[:200])
        return _degraded(started, "评审输出无法解析，放行")

    try:
        payload = json.loads(match.group(0))
    except ValueError:
        return _degraded(started, "评审输出不是合法 JSON，放行")

    verdict = str(payload.get("verdict", "")).strip().lower()
    reason = str(payload.get("reason", "")).strip()
    criteria = _criteria_of(payload.get("criteria"), rubric)
    latency = int((time.perf_counter() - started) * 1000)
    if verdict == "revise":
        return ReviewOutcome(
            Verdict.REVISE,
            reason or "回答未满足验收标准",
            latency,
            by="model",
            criteria=criteria,
        )
    if verdict == "pass":
        return ReviewOutcome(
            Verdict.PASS, reason or "评审通过", latency, by="model", criteria=criteria
        )
    return _degraded(started, f"评审给出未知判定 {verdict!r}，放行")


def _criteria_of(raw: object, rubric: str) -> tuple[dict[str, Any], ...]:
    """把模型给的逐条判断与验收标准原文对上。

    对不上就丢掉那一条——序号错位的 criteria 比没有 criteria 更误导人。
    """
    if not isinstance(raw, list):
        return ()
    lines = [
        line.strip()
        for line in rubric.splitlines()
        if line.strip() and line.strip()[0].isdigit()
    ]
    items: list[dict[str, Any]] = []
    for entry in raw:
        if not isinstance(entry, dict):
            continue
        index = entry.get("index")
        satisfied = entry.get("satisfied")
        if not isinstance(index, int) or not isinstance(satisfied, bool):
            continue
        if not 1 <= index <= len(lines):
            continue
        items.append({"index": index, "text": lines[index - 1], "satisfied": satisfied})
    return tuple(items)


def _degraded(started: float, reason: str) -> ReviewOutcome:
    latency = int((time.perf_counter() - started) * 1000)
    return ReviewOutcome(Verdict.TIMEOUT, reason, latency, by="model")


def _rule_problem(question: str, answer: str) -> str | None:
    """本地规则：只判「确定错」的情况，判不了就返回 None 交给下一档。"""
    text = answer.strip()
    if not text:
        return "回答为空"
    if len(text) < 8:
        return "回答过短，没有实际内容"

    needs_numbers = any(word in question for word in ("库存", "多少", "价格", "金额", "统计"))
    if needs_numbers and not _NUMBER.search(text):
        return "问题涉及数字，但回答里没有任何数据（可能没调用工具）"
    return None
