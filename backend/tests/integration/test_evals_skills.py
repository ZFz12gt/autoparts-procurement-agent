"""技能评测：省的字符数是事实，挑中率是线上第一步的准确率。"""

from __future__ import annotations

from pathlib import Path

from evals.skills.run import CASES, ChoiceCase, main, measure, pick_skill, render, report


def test_index_is_much_smaller_than_full_bodies() -> None:
    """渐进披露的意义就在这个差值上：78% 左右不进提示词。"""
    metrics = measure()

    assert metrics["skills"] == 10
    assert metrics["index_chars"] < metrics["full_chars"] / 3
    assert float(metrics["saved_ratio"]) > 0.7


def test_every_skill_is_reachable_by_name_or_description(tmp_path: Path) -> None:
    """挑中率满分的前提是「描述里真的写了人话」。这条同时守描述质量。"""
    metrics = report()

    assert metrics["choice_accuracy"] == 1.0
    assert metrics["misses"] == []


def test_pick_skill_returns_none_when_nothing_matches(tmp_path: Path) -> None:
    assert pick_skill("今天天气怎么样", tmp_path) is None


def test_pick_skill_prefers_the_closest_description(tmp_path: Path) -> None:
    (tmp_path / "a.md").write_text(
        "---\nname: stock-count\ndescription: 盘点差异处理\n---\n\n正文\n", encoding="utf-8"
    )
    (tmp_path / "b.md").write_text(
        "---\nname: price-report\ndescription: 报价趋势报告\n---\n\n正文\n", encoding="utf-8"
    )

    assert pick_skill("报价趋势报告怎么做", tmp_path) == "price-report"


def test_report_counts_misses(tmp_path: Path) -> None:
    (tmp_path / "only.md").write_text(
        "---\nname: only\ndescription: 唯一一份技能\n---\n\n正文\n", encoding="utf-8"
    )

    metrics = report(tmp_path)

    # 只有一份技能，六条用例指的都不是它 —— 全错，而且错因要落进 misses 里能看见
    assert metrics["choice_accuracy"] == 0.0
    assert len(metrics["misses"]) == len(CASES)
    assert metrics["misses"][0]["picked"] == "only" or metrics["misses"][0]["picked"] == ""


def test_render_mentions_savings_and_accuracy() -> None:
    text = render(measure())

    assert "省下" in text
    assert "挑中率" in text


def test_cli() -> None:
    assert main([]) == 0
    assert main(["--json"]) == 0


def test_cases_have_distinct_targets() -> None:
    """同一份技能被两条用例指着，等于只有一条在测。"""
    assert len({case.expected for case in CASES}) == len(CASES)
    assert all(isinstance(case, ChoiceCase) for case in CASES)
