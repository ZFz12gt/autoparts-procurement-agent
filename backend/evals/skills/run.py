"""渐进披露值不值：``python -m evals.skills.run``。

两个问题分开答：

1. **省了多少**：把所有技能正文塞进提示词 vs 只塞索引，字符数差多少。
   这个是纯计算，不用模型，任何一版都能跑；
2. **选得准不准**：给一个问题，能不能挑中该读的那份技能。用的是「技能名 + 描述」
   与提问的字面重叠打分——和线上渐进披露的第一步同一套机制，所以这个准确率
   就是线上第一步的准确率。

不测「读了正文之后答得对不对」：那需要真模型，属于 ``evals/business`` 的职责。
"""

from __future__ import annotations

import argparse
import json
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from autoparts.agent.memory.keeper import bigrams
from autoparts.agent.skills import index_prompt, load_skills

from .lint import SKILLS_DIR

__all__ = ["CASES", "ChoiceCase", "measure", "pick_skill", "report"]

#: 中文一个字约一个 token 的量级，用来给「省了多少」一个人能读的单位。
CHARS_PER_TOKEN = 1.6


@dataclass(frozen=True, slots=True)
class ChoiceCase:
    question: str
    expected: str


#: 能不能挑中该读的那份。挑错不致命（模型还能自己再读一份），但不能全错。
CASES: tuple[ChoiceCase, ...] = (
    ChoiceCase("这个月采购金额的趋势怎么样", "procurement-analysis"),
    ChoiceCase("这两家供应商报价哪个更合适", "price-comparison"),
    ChoiceCase("安全库存应该定多少", "inventory-optimizer"),
    ChoiceCase("这家供应商靠不靠谱", "supplier-analysis"),
    ChoiceCase("帮我把采购结果做成一份报告", "report-generator"),
    ChoiceCase("哪些零件低于预警线要补货", "inventory-replenish"),
)


def measure(directory: Path = SKILLS_DIR) -> dict[str, object]:
    skills = load_skills(directory)
    index = index_prompt(skills)
    full = "\n\n".join(f"# {skill.name}\n{skill.body}" for skill in skills)
    return {
        "skills": len(skills),
        "index_chars": len(index),
        "full_chars": len(full),
        "saved_ratio": round(1 - len(index) / len(full), 3) if full else 0.0,
        "index_tokens_est": round(len(index) / CHARS_PER_TOKEN),
        "full_tokens_est": round(len(full) / CHARS_PER_TOKEN),
    }


def pick_skill(question: str, directory: Path = SKILLS_DIR) -> str | None:
    """按字面重叠挑一份技能（与线上记忆检索同一套 bigram 切词）。"""
    target = bigrams(question)
    best: tuple[int, str] | None = None
    for skill in load_skills(directory):
        score = len(target & bigrams(f"{skill.name} {skill.description}"))
        if score and (best is None or score > best[0]):
            best = (score, skill.name)
    return best[1] if best else None


def report(directory: Path = SKILLS_DIR) -> dict[str, object]:
    metrics = measure(directory)
    hits = 0
    misses: list[dict[str, str]] = []
    for case in CASES:
        picked = pick_skill(case.question, directory)
        if picked == case.expected:
            hits += 1
        else:
            misses.append(
                {"question": case.question, "expected": case.expected, "picked": picked or ""}
            )
    metrics["choice_cases"] = len(CASES)
    metrics["choice_accuracy"] = round(hits / len(CASES), 3) if CASES else 0.0
    metrics["misses"] = misses
    return metrics


def render(metrics: dict[str, object]) -> str:
    misses = metrics.get("misses") or []
    accuracy = metrics.get("choice_accuracy", 0.0)
    cases = metrics.get("choice_cases", 0)
    lines = [
        "# 技能渐进披露评测",
        "",
        f"- 技能数：{metrics['skills']}",
        f"- 索引注入：{metrics['index_chars']} 字符（约 {metrics['index_tokens_est']} token）",
        f"- 全量正文：{metrics['full_chars']} 字符（约 {metrics['full_tokens_est']} token）",
        f"- 省下：{float(metrics['saved_ratio']):.0%}",
        f"- 挑中率：{float(accuracy):.0%}（{cases} 条）",
    ]
    if misses:
        lines.extend(["", "## 没挑中的", ""])
        for item in misses:  # type: ignore[union-attr]
            picked = item["picked"] or "空"
            lines.append(f"- 「{item['question']}」期望 {item['expected']}，实际 {picked}")
    return "\n".join(lines) + "\n"


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="技能渐进披露评测")
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--dir", type=Path, default=SKILLS_DIR)
    args = parser.parse_args(argv)

    metrics = report(args.dir)
    print(json.dumps(metrics, ensure_ascii=False) if args.json else render(metrics))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
