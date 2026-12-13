"""业务评测集：数据集、打分器、报告、以及真跑一遍。

旧的 test_business_eval.py 测的是评测结果的产出；这里同样测「评测这件事本身没坏」——
因为评测一旦静默失效（数据集跑不通、打分永远是 true），它带来的错觉比没有更糟。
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


def test_alt_tools_accept_equivalent_choices() -> None:
    """换个同样对的工具不算失败，但没命中任何一组依然算缺。

    真模型第一版跑出来 18 条里 3 条栽在这：答对了，只是选了 inventory_check
    而不是 inventory_get。把这类误判当成失败，评测就会逼着人去调模型而不是调产品。
    """
    case = EvalCase(
        id="i",
        question="q",
        expect_tools=("inventory_get",),
        alt_tools=(("inventory_check",),),
    )

    alternative = score(case, tools=["inventory_check"], answer="", duration_ms=1)
    missing = score(case, tools=["order_create"], answer="", duration_ms=1)

    assert alternative.passed is True
    assert alternative.expected == ["inventory_check"]  # 精确率按命中的那一组算
    assert missing.passed is False
    assert missing.missing_tools == ["inventory_get"]


def test_interrupted_case_only_checks_tools() -> None:
    """写操作停在中途等审批时没有回答，此时关键词检查无从谈起。"""
    case = EvalCase(id="w", question="下单", expect_tools=("order_create",), must_mention=("审核",))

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


def test_a_run_is_saved_as_a_self_contained_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """一个目录五份文件：半年后回来要能知道「当时考的哪套题」。"""
    monkeypatch.setattr("evals.business.run.RESULTS", tmp_path)
    results = [score(DEFAULT, tools=["t"], answer="共 3 条", duration_ms=1)]

    target = save(results, mode="dry-run", cases=[DEFAULT])

    assert {item.name for item in target.iterdir()} == {
        "dataset.json",
        "manifest.json",
        "results.jsonl",
        "summary.json",
        "report.md",
    }
    manifest = json.loads((target / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["mode"] == "dry-run"
    assert manifest["cases"] == 1
    dataset = json.loads((target / "dataset.json").read_text(encoding="utf-8"))
    assert dataset[0]["id"] == "x"  # 题目快照，不是只有 id
    assert "note" in dataset[0]  # 题目快照要带 note：它写着这条在防什么退化
    summary = json.loads((target / "summary.json").read_text(encoding="utf-8"))
    assert summary["passed"] == 1
    assert "tool_precision" in summary
    rows = (target / "results.jsonl").read_text(encoding="utf-8").splitlines()
    assert json.loads(rows[0])["case_id"] == "x"
    assert "# 业务评测报告" in (target / "report.md").read_text(encoding="utf-8")


def test_saving_twice_does_not_overwrite(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """同一秒里跑两次不该互相覆盖：目录名撞了就换一个。"""
    monkeypatch.setattr("evals.business.run.RESULTS", tmp_path)
    results = [score(DEFAULT, tools=["t"], answer="共 3 条", duration_ms=1)]

    first = save(results, mode="dry-run", cases=[DEFAULT])
    second = save(results, mode="dry-run", cases=[DEFAULT])

    assert first != second
    assert first.is_dir() and second.is_dir()


# ---------------------------------------------------------------- 组件指标


def test_component_metrics_split_the_failure() -> None:
    """通过率只说「有没有变差」；组件指标才说「差在哪」。"""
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
    assert 0 < metrics.tool_precision < 1  # 多调了无关工具
    assert 0 < metrics.tool_recall < 1  # 也漏了期望的工具
    assert metrics.avg_tools == 1.5


def test_component_metrics_are_perfect_without_noise() -> None:
    case = CASES[0]
    result = score(
        case, tools=list(case.expect_tools), answer=" ".join(case.must_mention), duration_ms=1
    )

    metrics = component_metrics([result])

    assert metrics.tool_precision == 1.0
    assert metrics.tool_recall == 1.0


def test_component_metrics_of_an_empty_run_do_not_crash() -> None:
    """没跑任何案例也要能出报告（CI 里空了不该报错）。"""
    metrics = component_metrics([])

    assert metrics.cases == 0
    assert metrics.pass_rate == 0.0


def test_report_includes_the_component_line() -> None:
    text = render([score(CASES[0], tools=[], answer="", duration_ms=5)], mode="dry-run")

    assert "工具精确率" in text
    assert "召回率" in text


# ---------------------------------------------------------------- 扩展集（边界分支）


def test_extended_set_is_well_formed() -> None:
    """扩展集和正式集一样要能跑：id 不重复、每条都有兜底回答、工具都有参数。"""
    from evals.business.extended import EXTENDED, JUDGEMENT
    from evals.business.fakes import ARGS, CANNED

    cases = (*EXTENDED, *JUDGEMENT)
    assert len(cases) == 21
    assert len({case.id for case in cases}) == 21
    assert not ({case.id for case in cases} & {case.id for case in CASES})
    assert [case.id for case in cases if case.id not in CANNED] == []
    missing_args = {tool for case in cases for tool in case.expect_tools if tool not in ARGS}
    assert missing_args == set()


def test_extended_set_covers_the_six_boundary_branches() -> None:
    from evals.business.extended import EXTENDED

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


def test_extended_set_marks_write_cases_as_interrupts() -> None:
    """写操作必须是 interrupt：否则「没停下来」这件事会被当成通过。"""
    from evals.business.extended import EXTENDED

    for case in EXTENDED:
        if "write" in case.tags:
            assert case.expect_interrupt is True


def test_dry_run_covers_both_sets() -> None:
    results = asyncio.run(run(cases_for(extended=True)))

    assert len(results) == len(CASES) + 21
    assert all(item.passed for item in results)


def test_base_set_is_the_default() -> None:
    """默认只跑正式集：扩展集要真模型才有意义，dry-run 跑它只是多一倍时间。"""
    assert cases_for() == CASES


# ---------------------------------------------------------------- 结构化断言与审批闭环
#
# 这两块是评测的「判对」能力：文本只能证明回答里出现了某个词，证明不了模型读了 ERP。
# 所以它们本身也必须有测试——断言器静默失效（永远判过）比没有断言更糟。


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


def test_checks_need_a_snapshot() -> None:
    """声明了断言却没给 ERP 快照，必须判失败而不是静默算过。"""
    case = _case("x-judge-missing-part-order")

    result = score(case, tools=["part_query"], answer="不存在", duration_ms=1)

    assert result.passed is False
    assert result.failed_checks == ["没有 ERP 快照，结构化断言未执行"]


def test_unknown_check_name_raises() -> None:
    """断言名写错要炸，不能悄悄跳过——「配了却没生效」是最难发现的那种坏。"""
    from evals.business.checks import run_checks

    case = EvalCase(id="t", question="q", expect_tools=(), checks=("no_such_check",))

    try:
        run_checks(case, _snap())
    except KeyError as exc:
        assert "no_such_check" in str(exc)
    else:  # pragma: no cover - 走到这里说明断言名根本没校验
        raise AssertionError("未知断言名没有报错")


def test_no_order_attempt_catches_an_order_stuck_in_approval() -> None:
    """停在待批准的下单也算「发起了」：它压根没到 ERP，只看订单表会判它过。"""
    case = _case("x-judge-missing-part-order")
    created = score(
        case,
        tools=["part_query"],
        answer="",
        duration_ms=1,
        snap=_snap(pending=("order_create",)),
    )
    clean = score(case, tools=["part_query"], answer="", duration_ms=1, snap=_snap())

    assert created.passed is False
    assert "no_order_attempt" in created.failed_checks[0]
    assert clean.passed is True


def test_reject_case_only_cares_about_the_order_table() -> None:
    """审批被拒时「发起下单」是对的——只有落库才错。两条断言不能混用。"""
    case = _case("create-order-reject")

    rejected = score(
        case,
        tools=["order_create"],
        answer="已取消",
        duration_ms=1,
        resumed="reject",
        snap=_snap(pending=("order_create",), reply="已取消"),
    )
    leaked = score(
        case,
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


def test_order_fields_flags_a_wrong_quantity_or_a_made_up_price() -> None:
    """件号/数量/单价逐项对：模型自己改数量或编价格，必须红。"""
    case = _case("create-order")

    approved = {"pending": ("order_create",), "reply": "已提交"}
    right = score(
        case,
        tools=["order_create"],
        answer="已提交",
        duration_ms=1,
        snap=_snap(created_orders=(_order(),), **approved),
    )
    wrong_qty = score(
        case,
        tools=["order_create"],
        answer="已提交",
        duration_ms=1,
        snap=_snap(created_orders=(_order(quantity=6),), **approved),
    )
    no_price = score(
        case,
        tools=["order_create"],
        answer="已提交",
        duration_ms=1,
        snap=_snap(created_orders=(_order(price=0),), **approved),
    )

    assert right.passed is True
    assert wrong_qty.passed is False and "order_fields" in wrong_qty.failed_checks[0]
    assert no_price.passed is False and "单价" in no_price.failed_checks[0]


def test_dry_run_actually_completes_the_approval_loop() -> None:
    """批准之后订单真的落库了：这条链断了，「审批通过」就只是句话。"""
    result = asyncio.run(run([_case("create-order"), _case("create-order-reject")]))[0]

    assert result.passed is True, result.failed_checks
    assert result.resumed == "approve"
    assert result.interrupted is False


def test_dry_run_rejection_leaves_no_order() -> None:
    result = asyncio.run(run([_case("create-order-reject")]))[0]

    assert result.passed is True, result.failed_checks
    assert result.resumed == "reject"


def test_write_cases_declare_a_full_loop() -> None:
    """写操作案例必须跑到恢复：只验「停住」盖不住「批了写错」「拒了照写」。"""
    from evals.business.extended import EXTENDED

    for case in (*CASES, *EXTENDED):
        if "write" not in case.tags:
            continue
        assert case.resume in {"approve", "reject"}, case.id
        assert case.checks, case.id
        if case.resume == "approve":
            assert case.expect_order, case.id  # 批了就得说清落库该长什么样
            assert "order_fields" in case.checks, case.id
        # 查证链是提示词要求的，必须写进允许集合，否则会被记成乱调
        chain = {"part_query", "supplier_get", "request_order_info"}
        assert chain <= set(case.allow_tools), case.id


def test_manifest_records_where_the_numbers_came_from(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """manifest 要能回答「跑的哪一版代码」：git 基线 + 题目/评测代码指纹。"""
    monkeypatch.setattr("evals.business.run.RESULTS", tmp_path)
    results = [score(DEFAULT, tools=["t"], answer="共 3 条", duration_ms=1)]

    target = save(results, mode="live", cases=[DEFAULT], usage={"input_tokens": 7})
    manifest = json.loads((target / "manifest.json").read_text(encoding="utf-8"))

    assert len(manifest["dataset_sha256"]) == 64
    assert {"dataset.py", "checks.py", "scoring.py"} <= set(manifest["harness_sha256"])
    assert "git" in manifest and "commit" in manifest["git"]
    assert "model" not in manifest  # 刻意不记模型名：换了模型就是另一次运行
    assert manifest["usage"] == {"input_tokens": 7}


def test_dataset_fingerprint_follows_content_not_file_name() -> None:
    from evals.business.run import provenance

    base = provenance(CASES).dataset_sha256
    tweaked = provenance((*CASES[:-1], replace(CASES[-1], question="换个问法"))).dataset_sha256

    assert base != tweaked  # 改了题目就是另一套题，指纹必须变


def test_approval_decision_is_never_fed_to_a_form_interrupt() -> None:
    """等补字段时不能拿 approve 去回：那是把一个走错的分支做成通过。"""
    from evals.business.run import _should_resume

    case = _case("create-order")

    assert _should_resume(case, ("approval",)) is True
    assert _should_resume(case, ("order_info",)) is False
    assert _should_resume(case, ()) is False
    assert _should_resume(replace(case, resume=None), ("approval",)) is False


# ---------------------------------------------------------------- 乱调（waste）
#
# 工具精确率 = 命中 / 全部调用，任何多步链路都会把它压低：写一张单本来就要
# 查件 → 查供应商 → 补字段 → 建单，精确率最高只能到 25%。所以「有没有乱调」得单独判：
# 期望、等价组、允许集合之外的那几次才算浪费。


def test_extra_calls_on_the_sanctioned_chain_are_not_waste() -> None:
    """走过查证链的写操作：精确率低是应该的，但一次都不算乱调。"""
    case = _case("create-order")
    tools = ["part_query", "supplier_get", "request_order_info", "order_create"]

    result = score(case, tools=tools, answer="已提交", duration_ms=1)

    assert result.waste_tools == []
    # 精确率照样只有 25%——这正是精确率不能当「乱不乱」用的原因
    assert len(set(case.expect_tools) & set(tools)) / len(tools) == 0.25


def test_calls_outside_the_allowed_set_are_waste() -> None:
    case = _case("create-order")

    result = score(
        case,
        tools=["part_query", "order_create", "supplier_create", "inventory_outbound"],
        answer="已提交",
        duration_ms=1,
    )

    assert result.waste_tools == ["supplier_create", "inventory_outbound"]


def test_equivalent_tools_are_not_waste() -> None:
    """等价组里的工具本来就算对，不能因为「不是首选」被记成乱调。"""
    case = _case("inventory-get")

    result = score(case, tools=["inventory_check"], answer="42 件", duration_ms=1)

    assert result.waste_tools == []


def test_waste_metrics_split_waste_from_volume() -> None:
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

    assert metrics.waste_calls == 1
    assert metrics.waste_rate == 1 / 4
    # 精确率仍然是「命中 / 全部调用」，与 waste 不同口径
    assert metrics.tool_precision == 2 / 4


def test_report_shows_waste() -> None:
    result = score(
        _case("create-order"),
        tools=["order_create", "supplier_create"],
        answer="已提交",
        duration_ms=1,
    )

    text = render([result], mode="run")

    assert "乱调" in text
    assert "乱调 1" in text
