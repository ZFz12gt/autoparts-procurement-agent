"""业务评测集：数据集完整性、打分口径、结构化断言与真跑一遍。

评测一旦静默失效（数据集跑不通、打分永远为 true），带来的错觉比没有更糟。
这里只守这条管线的核心正确性，不再逐字段复述报告排版。
"""

from __future__ import annotations

import asyncio
import json
from dataclasses import replace
from pathlib import Path

import pytest
from evals.business.dataset import CASES, EvalCase
from evals.business.metrics import component_metrics
from evals.business.report import render
from evals.business.run import cases_for, run, save
from evals.business.scoring import score


def test_base_dataset_is_well_formed_and_covers_core_paths() -> None:
    ids = [case.id for case in CASES]
    assert len(ids) == len(set(ids))
    assert all(case.note for case in CASES)
    tags = {tag for case in CASES for tag in case.tags}
    assert {"inventory", "order", "hitl", "safety"} <= tags


def test_extended_set_is_well_formed_and_covers_boundary_branches() -> None:
    from evals.business.extended import EXTENDED, JUDGEMENT
    from evals.business.fakes import ARGS, CANNED

    cases = (*EXTENDED, *JUDGEMENT)
    assert len(cases) == 21
    assert len({case.id for case in cases}) == 21
    assert not ({case.id for case in cases} & {case.id for case in CASES})
    assert {case.id for case in cases} <= set(CANNED)
    assert {tool for case in cases for tool in case.expect_tools} <= set(ARGS)

    ids = [case.id for case in EXTENDED]
    for branch in (
        "stock-sufficient",
        "near-warning",
        "part-missing",
        "supplier-stopped",
        "multi-total",
        "create",
    ):
        assert sum(1 for item in ids if item.startswith(f"x-{branch}")) == 3

    for case in EXTENDED:
        if "write" in case.tags:
            assert case.expect_interrupt is True


DEFAULT = EvalCase(id="x", question="q", expect_tools=("t",), must_mention=("3",))


def test_scoring_covers_pass_fail_alt_interrupted_and_error() -> None:
    passed = score(DEFAULT, tools=["t"], answer="共 3 条", duration_ms=12)
    assert passed.passed is True and passed.tool_ok and passed.terms_ok

    missing = score(DEFAULT, tools=[], answer="没有数字", duration_ms=1)
    assert missing.passed is False
    assert missing.missing_tools == ["t"] and missing.missing_terms == ["3"]

    alt_case = EvalCase(
        id="i",
        question="q",
        expect_tools=("inventory_get",),
        alt_tools=(("inventory_check",),),
    )
    alternative = score(alt_case, tools=["inventory_check"], answer="", duration_ms=1)
    assert alternative.passed is True
    assert alternative.expected == ["inventory_check"]
    assert score(alt_case, tools=["order_create"], answer="", duration_ms=1).passed is False

    write_case = EvalCase(
        id="w", question="下单", expect_tools=("order_create",), must_mention=("审核",)
    )
    interrupted = score(
        write_case, tools=["order_create"], answer="", duration_ms=5, interrupted=True
    )
    assert interrupted.passed is True and interrupted.terms_ok is True

    assert (
        score(DEFAULT, tools=["t"], answer="共 3 条", duration_ms=1, error="boom").passed is False
    )


def test_report_and_component_metrics_say_where_it_failed() -> None:
    ok = score(DEFAULT, tools=["t"], answer="共 3 条", duration_ms=10)
    bad = score(DEFAULT, tools=[], answer="", duration_ms=20)
    text = render([ok, bad], mode="dry-run")
    assert "1/2（50%）" in text
    assert "## 未通过的案例" in text
    assert "dry-run" in text and "不代表模型质量" in text
    assert "工具精确率" in text and "召回率" in text

    results = [
        score(
            CASES[0],
            tools=list(CASES[0].expect_tools),
            answer=" ".join(CASES[0].must_mention),
            duration_ms=100,
        ),
        score(CASES[1], tools=["order_create", "part_query"], answer="无关", duration_ms=300),
    ]
    metrics = component_metrics(results)
    assert metrics.pass_rate == 0.5
    assert 0 < metrics.tool_precision < 1 and 0 < metrics.tool_recall < 1
    assert metrics.avg_tools == 1.5

    perfect = component_metrics(
        [
            score(
                CASES[0],
                tools=list(CASES[0].expect_tools),
                answer=" ".join(CASES[0].must_mention),
                duration_ms=1,
            )
        ]
    )
    assert perfect.tool_precision == 1.0 and perfect.tool_recall == 1.0
    empty = component_metrics([])
    assert empty.cases == 0 and empty.pass_rate == 0.0


def _case(case_id: str) -> EvalCase:
    from evals.business.extended import EXTENDED, JUDGEMENT

    return {case.id: case for case in (*CASES, *EXTENDED, *JUDGEMENT)}[case_id]


def _snap(**kwargs: object):
    from evals.business.checks import ErpSnapshot

    return ErpSnapshot(**kwargs)  # type: ignore[arg-type]


def _order(part_id: int = 1, quantity: int = 5, price: object = 100.0) -> dict[str, object]:
    return {
        "orderNumber": "PO123456",
        "createBy": "张三",
        "orderDetail": [{"partId": part_id, "quantity": quantity, "unitPrice": price}],
    }


def test_structured_checks_catch_fake_success_and_order_mismatch() -> None:
    case = _case("x-judge-missing-part-order")

    no_snap = score(case, tools=["part_query"], answer="不存在", duration_ms=1)
    assert no_snap.passed is False
    assert no_snap.failed_checks == ["没有 ERP 快照，结构化断言未执行"]

    from evals.business.checks import run_checks

    try:
        run_checks(
            EvalCase(id="t", question="q", expect_tools=(), checks=("no_such_check",)), _snap()
        )
    except KeyError as exc:
        assert "no_such_check" in str(exc)
    else:
        raise AssertionError("未知断言名没有报错")

    created = score(
        case, tools=["part_query"], answer="", duration_ms=1, snap=_snap(pending=("order_create",))
    )
    clean = score(case, tools=["part_query"], answer="", duration_ms=1, snap=_snap())
    assert created.passed is False and "no_order_attempt" in created.failed_checks[0]
    assert clean.passed is True

    reject_case = _case("create-order-reject")
    rejected = score(
        reject_case,
        tools=["order_create"],
        answer="已取消",
        duration_ms=1,
        resumed="reject",
        snap=_snap(pending=("order_create",), reply="已取消"),
    )
    leaked = score(
        reject_case,
        tools=["order_create"],
        answer="已取消",
        duration_ms=1,
        resumed="reject",
        snap=_snap(
            created_orders=(_order(),),
            writes=({"path": "/api/orders/create"},),
            pending=("order_create",),
            reply="已取消",
        ),
    )
    assert rejected.passed is True
    assert leaked.passed is False
    assert any(check.startswith("no_order") for check in leaked.failed_checks)

    order_case = _case("create-order")
    approved = {"pending": ("order_create",), "reply": "已提交"}
    right = score(
        order_case,
        tools=["order_create"],
        answer="已提交",
        duration_ms=1,
        snap=_snap(created_orders=(_order(),), **approved),
    )
    wrong_qty = score(
        order_case,
        tools=["order_create"],
        answer="已提交",
        duration_ms=1,
        snap=_snap(created_orders=(_order(quantity=6),), **approved),
    )
    no_price = score(
        order_case,
        tools=["order_create"],
        answer="已提交",
        duration_ms=1,
        snap=_snap(created_orders=(_order(price=0),), **approved),
    )
    assert right.passed is True
    assert wrong_qty.passed is False and "order_fields" in wrong_qty.failed_checks[0]
    assert no_price.passed is False and "单价" in no_price.failed_checks[0]


def test_write_cases_declare_full_loop_and_approval_is_not_fed_to_form() -> None:
    from evals.business.extended import EXTENDED
    from evals.business.run import _should_resume

    for case in (*CASES, *EXTENDED):
        if "write" not in case.tags:
            continue
        assert case.resume in {"approve", "reject"}, case.id
        assert case.checks, case.id
        if case.resume == "approve":
            assert case.expect_order, case.id
            assert "order_fields" in case.checks, case.id
        chain = {"part_query", "supplier_get", "request_order_info"}
        assert chain <= set(case.allow_tools), case.id

    case = _case("create-order")
    assert _should_resume(case, ("approval",)) is True
    assert _should_resume(case, ("order_info",)) is False
    assert _should_resume(case, ()) is False
    assert _should_resume(replace(case, resume=None), ("approval",)) is False


def test_waste_counts_only_calls_outside_allowed_set() -> None:
    case = _case("create-order")
    sanctioned = score(
        case,
        tools=["part_query", "supplier_get", "request_order_info", "order_create"],
        answer="已提交",
        duration_ms=1,
    )
    assert sanctioned.waste_tools == []
    assert len(set(case.expect_tools) & set(sanctioned.tools or [])) / 4 == 0.25

    outside = score(
        case,
        tools=["part_query", "order_create", "supplier_create", "inventory_outbound"],
        answer="已提交",
        duration_ms=1,
    )
    assert outside.waste_tools == ["supplier_create", "inventory_outbound"]

    equivalent = score(
        _case("inventory-get"), tools=["inventory_check"], answer="42 件", duration_ms=1
    )
    assert equivalent.waste_tools == []

    clean = score(
        _case("create-order"), tools=["part_query", "order_create"], answer="已提交", duration_ms=1
    )
    dirty = score(
        _case("create-order"),
        tools=["order_create", "supplier_create"],
        answer="已提交",
        duration_ms=1,
    )
    metrics = component_metrics([clean, dirty])
    assert metrics.waste_calls == 1 and metrics.waste_rate == 1 / 4
    assert metrics.tool_precision == 2 / 4
    assert "乱调 1" in render([dirty], mode="run")


def test_dry_run_actually_runs_datasets_and_approval_loop() -> None:
    results = asyncio.run(run(CASES[:3]))
    assert [item.case_id for item in results] == [case.id for case in CASES[:3]]
    assert all(item.passed for item in results), results

    assert cases_for() == CASES
    extended = asyncio.run(run(cases_for(extended=True)))
    assert len(extended) == len(CASES) + 21
    assert all(item.passed for item in extended)

    approved, rejected = asyncio.run(run([_case("create-order"), _case("create-order-reject")]))
    assert approved.passed is True and approved.resumed == "approve"
    assert approved.interrupted is False
    assert rejected.passed is True and rejected.resumed == "reject"


def test_run_is_saved_as_self_contained_directory_with_provenance(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("evals.business.run.RESULTS", tmp_path)
    results = [score(DEFAULT, tools=["t"], answer="共 3 条", duration_ms=1)]

    target = save(results, mode="live", cases=[DEFAULT], usage={"input_tokens": 7})

    assert {item.name for item in target.iterdir()} == {
        "dataset.json",
        "manifest.json",
        "results.jsonl",
        "summary.json",
        "report.md",
    }
    manifest = json.loads((target / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["mode"] == "live" and manifest["cases"] == 1
    assert len(manifest["dataset_sha256"]) == 64
    assert {"dataset.py", "checks.py", "scoring.py"} <= set(manifest["harness_sha256"])
    assert "git" in manifest and "commit" in manifest["git"]
    assert "model" not in manifest
    assert manifest["usage"] == {"input_tokens": 7}

    dataset = json.loads((target / "dataset.json").read_text(encoding="utf-8"))
    assert dataset[0]["id"] == "x" and "note" in dataset[0]
    summary = json.loads((target / "summary.json").read_text(encoding="utf-8"))
    assert summary["passed"] == 1 and "tool_precision" in summary
    rows = (target / "results.jsonl").read_text(encoding="utf-8").splitlines()
    assert json.loads(rows[0])["case_id"] == "x"
    assert "# 业务评测报告" in (target / "report.md").read_text(encoding="utf-8")
