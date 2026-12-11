"""验收标准的三层拼装，与「什么不值得评审」。"""

from __future__ import annotations

from dataclasses import replace

from autoparts.agent.harness.config import DEFAULT_CONFIG, ReviewPolicy, TaskType
from autoparts.agent.harness.rubrics import (
    BASELINE,
    CHECKS,
    compose_rubric,
    detect_checks,
    is_trivial,
)


def config(**review: object):
    return replace(DEFAULT_CONFIG, review=replace(ReviewPolicy(), **review))  # type: ignore[arg-type]


# ---------------------------------------------------------------- 拼装


def test_rubric_always_starts_with_the_baseline() -> None:
    text = compose_rubric(TaskType.ORDER, DEFAULT_CONFIG)

    assert text.startswith(BASELINE.rstrip())
    assert "工具" in text  # 底线里「业务事实必须有工具证据」


def test_rubric_includes_the_task_template() -> None:
    order = compose_rubric(TaskType.ORDER, DEFAULT_CONFIG)
    analysis = compose_rubric(TaskType.ANALYSIS, DEFAULT_CONFIG)

    assert order != analysis
    assert order.split(BASELINE.rstrip())[1] != analysis.split(BASELINE.rstrip())[1]


def test_checks_are_appended_and_unknown_ones_ignored() -> None:
    text = compose_rubric(TaskType.DEFAULT, DEFAULT_CONFIG, checks=("calculation", "nope"))

    assert CHECKS["calculation"] in text
    assert "nope" not in text


def test_no_checks_means_no_extra_section() -> None:
    assert "本次额外检查" not in compose_rubric(TaskType.DEFAULT, DEFAULT_CONFIG)


def test_extra_checks_do_not_override_the_baseline() -> None:
    """底线不可覆盖：yaml 改不动它，勾选项更不行。"""
    text = compose_rubric(TaskType.DEFAULT, config(), checks=("sources",))

    assert text.startswith(BASELINE.rstrip())


# ---------------------------------------------------------------- 自动勾选


def test_money_questions_add_the_calculation_check() -> None:
    assert "calculation" in detect_checks("这批件合计多少钱")


def test_comparisons_add_the_comparison_check() -> None:
    assert "comparison" in detect_checks("这两家供应商哪个更靠谱")


def test_web_tools_add_the_sources_check() -> None:
    assert "sources" in detect_checks("随便问问", ["web_search"])


def test_artifact_tools_add_the_artifact_check() -> None:
    assert "artifact" in detect_checks("出个报告", ["generate_document"])


def test_plain_question_adds_nothing() -> None:
    assert detect_checks("这个件还能用吗") == ()


# ---------------------------------------------------------------- trivial 放行


def test_greetings_and_thanks_are_trivial() -> None:
    for text in ("你好", "您好！", "thanks", "谢谢", "好的。", "在吗？"):
        assert is_trivial(text) is True


def test_single_concept_definition_is_trivial() -> None:
    assert is_trivial("什么是安全库存？") is True


def test_a_real_question_is_never_trivial() -> None:
    for text in ("库存还有多少", "帮我看下这家供应商", "下单", "什么是安全库存，我们够吗"):
        assert is_trivial(text) is False


def test_empty_message_is_trivial() -> None:
    assert is_trivial("   ") is True
