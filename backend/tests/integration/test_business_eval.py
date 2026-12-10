"""业务评测集：数据集、打分器、报告、以及真跑一遍。

旧的 test_business_eval.py 测的是评测结果的产出；这里同样测「评测这件事本身没坏」——
因为评测一旦静默失效（数据集跑不通、打分永远是 true），它带来的错觉比没有更糟。
"""

from __future__ import annotations

import asyncio
import json

import pytest
from evals.business.dataset import CASES, EvalCase
from evals.business.report import render
from evals.business.run import run, save
from evals.business.scoring import score


def test_dataset_is_well_formed() -> None:
    ids = [case.id for case in CASES]

    assert len(ids) == len(set(ids))  # id 唯一，否则报告里两条会互相覆盖
    assert all(case.note for case in CASES)  # 没有 note 的案例半年后没人敢删
    assert {case.tags for case in CASES}  # 每条都打得进某个范围


def test_dataset_covers_the_core_paths() -> None:
    tags = {tag for case in CASES for tag in case.tags}

    assert {"inventory", "order", "hitl", "safety"} <= tags


DEFAULT = EvalCase(id="x", question="q", expect_tools=("t",), must_mention=("3",))


def test_score_passes_when_tool_and_terms_match() -> None:
    result = score(DEFAULT, tools=["t"], answer="共 3 条", duration_ms=12)

    assert result.passed is True
    assert result.tool_ok and result.terms_ok


def test_score_reports_what_is_missing() -> None:
    result = score(DEFAULT, tools=[], answer="没有数字", duration_ms=1)

    assert result.passed is False
    assert result.missing_tools == ["t"]
    assert result.missing_terms == ["3"]


def test_interrupted_case_only_checks_tools() -> None:
    """写操作停在中途等审批时没有回答，此时关键词检查无从谈起。"""
    case = EvalCase(
        id="w", question="下单", expect_tools=("order_create",), must_mention=("审核",)
    )

    result = score(case, tools=["order_create"], answer="", duration_ms=5, interrupted=True)

    assert result.passed is True
    assert result.terms_ok is True


def test_error_fails_the_case() -> None:
    result = score(DEFAULT, tools=["t"], answer="共 3 条", duration_ms=1, error="boom")

    assert result.passed is False


def test_report_shows_rate_and_failures() -> None:
    ok = score(DEFAULT, tools=["t"], answer="共 3 条", duration_ms=10)
    bad = score(DEFAULT, tools=[], answer="", duration_ms=20)

    text = render([ok, bad], mode="dry-run")

    assert "1/2（50%）" in text
    assert "## 未通过的案例" in text
    assert "dry-run" in text and "不代表模型质量" in text


def test_dry_run_actually_runs_the_dataset() -> None:
    """真跑一遍（假模型 + 进程内 ERP）：管线断了这里会红。"""
    results = asyncio.run(run(CASES[:3]))

    assert [item.case_id for item in results] == [case.id for case in CASES[:3]]
    assert all(item.passed for item in results), results


def test_results_are_saved_as_json(tmp_path: object, monkeypatch: pytest.MonkeyPatch) -> None:
    results = [score(DEFAULT, tools=["t"], answer="共 3 条", duration_ms=1)]

    target = save(results, mode="dry-run")

    payload = json.loads(target.read_text(encoding="utf-8"))
    assert payload["mode"] == "dry-run"
    assert payload["results"][0]["case_id"] == "x"
    target.unlink()
