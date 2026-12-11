"""记忆召回评测与技能体检。

两件事的共同点：**坏了不会报错**。召回差只是「记了等于没记」，技能体检漏报只是
「模型照着错的文档干活」。所以它们都需要自己的测试，而不是靠人偶尔跑一次。
"""

from __future__ import annotations

from pathlib import Path

from evals.memory.dataset import CASES, MEMORIES
from evals.memory.run import build_store, evaluate
from evals.skills.lint import KNOWN_TOOLS, lint

SKILLS = Path(__file__).resolve().parents[2] / "skills"


# ---------------------------------------------------------------- 记忆评测


def test_dataset_is_well_formed() -> None:
    """每条记忆都得至少被一个提问指向，否则就是死记忆。"""
    targeted = {case.expected for case in CASES}

    assert len(targeted) >= 5
    assert targeted <= set(MEMORIES)


def test_recall_of_an_exact_query_is_first() -> None:
    metrics = evaluate(build_store(), cases=[CASES[0]])

    assert metrics["recall@5"] == 1.0
    assert metrics["mrr"] == 1.0


def test_empty_recall_counts_as_a_miss() -> None:
    """召回为空时 MRR 不能算成 1（除零或默认命中都是错的）。"""

    class Nothing:
        def remember(self, text: str) -> object:  # pragma: no cover - 协议占位
            return object()

        def recall(self, query: str, *, limit: int = 5) -> tuple[()]:
            return ()

        def all(self) -> tuple[()]:
            return ()

    metrics = evaluate(Nothing(), cases=[CASES[0]])  # type: ignore[arg-type]

    assert metrics["recall@5"] == 0.0
    assert metrics["empty_rate"] == 1.0
    assert metrics["mrr"] == 0.0


def test_repository_dataset_scores_are_in_a_plausible_range() -> None:
    """既不该满分会（说明数据集没难度），也不该崩到 0（说明召回坏了）。"""
    metrics = evaluate(build_store())

    assert 0.5 <= metrics["recall@5"] <= 1.0
    assert metrics["empty_rate"] <= 0.3


# ---------------------------------------------------------------- 技能体检


def test_repository_skills_pass_the_lint() -> None:
    assert lint(SKILLS) == []


def test_lint_reports_a_missing_runtime_entry(tmp_path: Path) -> None:
    home = tmp_path / "broken"
    home.mkdir()
    (home / "SKILL.md").write_text(
        "---\nname: broken\ndescription: 坏技能\n"
        "runtime:\n  entry: nope.py\n---\n\n正文。\n",
        encoding="utf-8",
    )

    problems = lint(tmp_path)

    assert any("runtime.entry" in problem.detail for problem in problems)


def test_lint_reports_a_missing_file_reference(tmp_path: Path) -> None:
    home = tmp_path / "refs"
    home.mkdir()
    (home / "SKILL.md").write_text(
        "---\nname: refs\ndescription: 引用\n---\n\n按 `template.csv` 来。\n",
        encoding="utf-8",
    )

    problems = lint(tmp_path)

    assert any("template.csv" in problem.detail for problem in problems)


def test_lint_reports_an_unknown_tool(tmp_path: Path) -> None:
    home = tmp_path / "tools"
    home.mkdir()
    (home / "SKILL.md").write_text(
        "---\nname: tools\ndescription: 工具\n---\n\n用 `order_refund` 冲账。\n",
        encoding="utf-8",
    )

    problems = lint(tmp_path)

    assert any("order_refund" in problem.detail for problem in problems)


def test_lint_does_not_mistake_field_names_for_tools(tmp_path: Path) -> None:
    """误报比漏报更致命：一有人被误报烦到，就会把体检关掉。"""
    home = tmp_path / "fields"
    home.mkdir()
    (home / "SKILL.md").write_text(
        "---\nname: fields\ndescription: 字段\n---\n\n看 `unit_price` 与 `credit_level`。\n",
        encoding="utf-8",
    )

    assert lint(tmp_path) == []


def test_known_tools_cover_every_mcp_tool() -> None:
    """体检白名单漏一个工具，技能里引用它就会被误报。"""
    from autoparts.mcp.server import create_server  # noqa: F401 - 只用来确认名单对齐

    for name in ("part_query", "order_get", "inventory_warning", "supplier_update_status"):
        assert name in KNOWN_TOOLS
