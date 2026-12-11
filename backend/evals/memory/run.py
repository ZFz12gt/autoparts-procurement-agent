"""跑记忆检索评测：``python -m evals.memory.run``。

指标是检索的老三样，不含模型调用，所以随时能跑、零成本：
- **recall@k**：正确答案落在前 k 条里的比例；
- **MRR**：正确答案排名倒数的均值（第 1 名得 1，第 2 名得 0.5…）；
- **空召回率**：一条都没召回的比例——最糟的情况，等于这段记忆白存了。
"""

from __future__ import annotations

import argparse
import json
from collections.abc import Sequence

from autoparts.agent.memory import InMemoryBackend, MemoryKeeper

from .dataset import CASES, MEMORIES, RecallCase


def build_keeper(memories: Sequence[str] = MEMORIES, user_id: str = "eval") -> MemoryKeeper:
    """把数据集里的每句话当作 ``remember`` 写过的一条记忆。"""
    keeper = MemoryKeeper(InMemoryBackend(), user_id)
    for text in memories:
        keeper.remember(text)
    return keeper


def evaluate(
    keeper: MemoryKeeper, cases: Sequence[RecallCase] = CASES, *, limit: int = 5
) -> dict[str, float]:
    hits = 0
    empty = 0
    reciprocal = 0.0
    for case in cases:
        ranking = [text for text, _ in keeper.search(case.query, k=limit)]
        if not ranking:
            empty += 1
            continue
        if case.expected in ranking:
            hits += 1
            reciprocal += 1 / (ranking.index(case.expected) + 1)
    total = len(cases) or 1
    return {
        "cases": len(cases),
        f"recall@{limit}": hits / total,
        "mrr": reciprocal / total,
        "empty_rate": empty / total,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="记忆检索评测")
    parser.add_argument("--limit", type=int, default=5)
    parser.add_argument("--json", action="store_true", help="只输出 JSON")
    args = parser.parse_args()

    metrics = evaluate(build_keeper(), limit=args.limit)
    if args.json:
        print(json.dumps(metrics, ensure_ascii=False))
        return
    print(f"# 记忆检索评测（{metrics['cases']} 条提问 / {len(MEMORIES)} 条记忆）\n")
    print(f"- recall@{args.limit}: {metrics[f'recall@{args.limit}']:.0%}")
    print(f"- MRR: {metrics['mrr']:.3f}")
    print(f"- 空召回: {metrics['empty_rate']:.0%}")
    print(
        "\n已知代价：召回靠字符二元组重叠，用户换成没有共同字的说法（「付款方式」vs「账期」）"
        "就召回不到。dataset.py 里留了三条这样的硬例，用来把这个代价固定可见。"
    )


if __name__ == "__main__":
    main()
