"""前后端契约测试：前端 types.ts 的联合类型必须覆盖后端的全部取值。

为什么要跨语言读源码：这份契约漂移的典型表现是「界面上少一个阶段/一条待办状态」，
没有任何报错，也不会有测试变红——后端多了一个枚举值，前端 switch 落进 default 就
静默丢掉了。所以这里直接读 TypeScript 文件里的联合类型原文，两边对不上就失败。

只读不跑：前端构建另有 ``npm run check``，这里只钉住「取值集合一致」这一条底线。
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from autoparts.agent.harness.phases import PHASE_ORDER
from autoparts.agent.harness.review_gate import Verdict
from autoparts.agent.harness.todos import TodoStatus

LIB = Path(__file__).resolve().parents[3] / "frontend" / "src" / "lib"
TYPES = LIB / "types.ts"
TODOS = LIB / "todos.ts"

pytestmark = pytest.mark.skipif(
    not (TYPES.is_file() and TODOS.is_file()), reason="前端源码不在本仓库"
)


def union_of(path: Path, name: str) -> set[str]:
    """抠出 ``export type X = "a" | "b";`` 里的字面量集合。"""
    match = re.search(rf"export\s+type\s+{name}\s*=([\s\S]*?);", path.read_text("utf-8"))
    assert match is not None, f"{path.name} 里找不到 export type {name}"
    return set(re.findall(r'"([^"]+)"', match.group(1)))


def test_phase_union_matches_the_dsl_phases() -> None:
    """thinking 故意不在前端 Phase 里：它不走 phase 事件，而是独立的 thinking 帧。"""
    assert union_of(TYPES, "Phase") == {phase.value for phase in PHASE_ORDER}


def test_review_verdict_union_matches_the_backend() -> None:
    assert union_of(TYPES, "ReviewVerdict") == {verdict.value for verdict in Verdict}


def test_todo_status_union_matches_the_backend() -> None:
    assert union_of(TODOS, "TodoStatus") == {status.value for status in TodoStatus}
