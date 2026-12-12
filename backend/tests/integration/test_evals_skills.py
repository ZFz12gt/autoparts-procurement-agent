"""技能评测：对照实验的判定器、预算算术，以及「不花钱也能跑」的那条路。

不联网：真模型那两臂由 ``FakeLlm`` 代跑，验的是实验管线本身（臂怎么建、答案怎么判、
token 怎么累加、失败怎么记），不是模型质量。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from evals.skills.run import (
    TASKS,
    budget,
    build_prompt,
    format_budget,
    group_scores,
    judge,
    main,
    parse_skill,
    report,
)

from autoparts.agent.skills import index_prompt, load_skills

SKILLS = Path(__file__).resolve().parents[2] / "skills"


def test_budget_says_the_index_is_much_smaller() -> None:
    """渐进披露的意义就在这个差值上：大部分正文不进提示词。"""
    data = budget(load_skills(SKILLS))

    assert data["skills"] == 10
    assert data["runnable"] == 2
    assert data["index_chars"] < data["full_chars"] / 3
    assert data["index_plus_one_avg"] < data["full_chars"]


def test_index_arm_is_exactly_what_we_inject() -> None:
    """index 臂必须就是线上那份索引：自己另拼一份，量出来的数就不作数了。"""
    skills = load_skills(SKILLS)

    assert build_prompt("index", skills) == index_prompt(skills)
    assert "run_skill" not in build_prompt("index", skills)  # 索引里不放执行入口


def test_full_arm_carries_every_body() -> None:
    full = build_prompt("full", load_skills(SKILLS))

    for skill in load_skills(SKILLS):
        assert skill.name in full
        assert skill.body.strip() in full


def test_unknown_arm_is_rejected() -> None:
    with pytest.raises(ValueError):
        build_prompt("nope", load_skills(SKILLS))


def test_parse_skill_tolerates_fences_and_chatter() -> None:
    assert parse_skill('{"skill": "web-scraper"}') == "web-scraper"
    assert parse_skill('```json\n{"skill": "price-comparison"}\n```') == "price-comparison"
    assert parse_skill('{"skill": "none"}') is None
    assert parse_skill('{"skill": "NONE"}') is None
    assert parse_skill("我觉得不需要") is None


def test_judge_handles_single_tuple_and_negative() -> None:
    assert judge("web-scraper", "builtin/web-scraper")
    assert judge(("a", "b"), "B")
    assert not judge("web-scraper", "price-comparison")
    assert judge(None, None)  # 负例：不该点名任何技能
    assert not judge(None, "price-comparison")
    assert not judge("web-scraper", None)


def test_group_scores_counts_per_group() -> None:
    rows = [
        {"note": "负例", "ok": True},
        {"note": "负例", "ok": False},
        {"note": "web-scraper", "ok": True},
    ]

    assert group_scores(rows) == {"负例": (1, 2), "web-scraper": (1, 1)}


def test_tasks_cover_every_skill_and_some_negatives() -> None:
    """一份技能至少一条任务，外加负例：否则这份手册在报告里没有任何信息量。"""
    expected = {case[1] for case in TASKS if case[1] is not None}

    assert expected == {skill.name for skill in load_skills(SKILLS)}
    assert sum(1 for case in TASKS if case[1] is None) >= 5


def test_format_budget_is_human_readable() -> None:
    text = format_budget(
        {
            "skills": 3,
            "runnable": 1,
            "full_chars": 1000,
            "index_chars": 200,
            "index_plus_one_avg": 466,
        }
    )

    assert "省 80%" in text
    assert "3 个" in text


class FakeReply:
    def __init__(self, skill: str | None) -> None:
        self.content = json.dumps({"skill": skill or "none"}, ensure_ascii=False)
        self.usage_metadata = {"total_tokens": 7}


class FakeLlm:
    """按顺序吐答案：够跑两臂，也够模拟一条失败。"""

    def __init__(self, answers: list[str | None], *, boom_at: int | None = None) -> None:
        self._answers = answers
        self._boom_at = boom_at
        self.calls: list[list[tuple[str, str]]] = []

    def invoke(self, messages: list[tuple[str, str]]) -> FakeReply:
        self.calls.append(messages)
        if self._boom_at is not None and len(self.calls) - 1 == self._boom_at:
            raise TimeoutError("端点没应答")
        index = min(len(self.calls) - 1, len(self._answers) - 1)
        return FakeReply(self._answers[index])


def test_two_arms_report_scores_and_tokens() -> None:
    llm = FakeLlm(["web-scraper"])

    data = report(SKILLS, limit=2, llm=llm)

    full, index = data["arms"]["full"], data["arms"]["index"]
    assert full["total"] == index["total"] == 2
    assert full["passed"] == 2  # 两条任务都期望 web-scraper
    assert full["tokens"] == 14  # 每条 7 token，两臂各自累计
    assert full["system_chars"] > index["system_chars"]  # 这就是省下来的量


def test_one_failed_call_does_not_kill_the_run() -> None:
    llm = FakeLlm(["web-scraper"], boom_at=0)

    data = report(SKILLS, limit=1, llm=llm)

    first = data["arms"]["full"]["results"][0]
    assert first["ok"] is False
    assert "TimeoutError" in str(first["error"])


def test_report_without_llm_is_budget_only() -> None:
    data = report(SKILLS)

    assert data["arms"] == {}
    assert data["budget"]["skills"] == 10


def test_cli_budget_only(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["--budget-only"]) == 0
    assert "省" in capsys.readouterr().out


def test_cli_budget_only_json(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["--budget-only", "--json"]) == 0
    payload: Any = json.loads(capsys.readouterr().out)
    assert payload["skills"] == 10
    assert isinstance(payload["per_skill"], list)


def test_build_llm_without_a_key_exits_2() -> None:
    """没密钥就别假装跑完了：退出码 2 + 一句怎么办，而不是 401 堆栈。

    显式传 Settings 而不是改环境变量：开发机上通常有 .env，改 env 会真的打网络。
    """
    from evals.skills.run import build_llm

    from autoparts.settings import Settings

    with pytest.raises(SystemExit) as excinfo:
        build_llm(Settings(deepseek_api_key=None))

    assert excinfo.value.code == 2
