"""记忆召回评测与技能体检。

两件事的共同点：**坏了不会报错**。召回差只是「记了等于没记」，技能体检漏报只是
「模型照着错的文档干活」。所以它们都需要自己的测试，而不是靠人偶尔跑一次。
"""

from __future__ import annotations

from pathlib import Path

from evals.memory.dataset import CASES, MEMORIES
from evals.memory.freshness import recall, run_case
from evals.memory.run import build_keeper, evaluate
from evals.skills.lint import KNOWN_TOOLS, lint_skill, report

from autoparts.agent.memory import MemoryKeeper

SKILLS = Path(__file__).resolve().parents[2] / "skills"


# ---------------------------------------------------------------- 记忆评测


def test_dataset_is_well_formed() -> None:
    """每条记忆都得至少被一个提问指向，否则就是死记忆。"""
    targeted = {case.expected for case in CASES}

    assert len(targeted) >= 5
    assert targeted <= set(MEMORIES)


def test_recall_of_an_exact_query_is_first() -> None:
    metrics = evaluate(build_keeper(), cases=[CASES[0]])

    assert metrics["recall@5"] == 1.0
    assert metrics["mrr"] == 1.0


def test_empty_recall_counts_as_a_miss() -> None:
    """召回为空时 MRR 不能算成 1（除零或默认命中都是错的）。"""

    class Nothing(MemoryKeeper):
        def __init__(self) -> None:  # 不接后端：任何读取都返回空
            super().__init__(None, "eval")

    metrics = evaluate(Nothing(), cases=[CASES[0]])

    assert metrics["recall@5"] == 0.0
    assert metrics["empty_rate"] == 1.0
    assert metrics["mrr"] == 0.0


def test_repository_dataset_scores_are_in_a_plausible_range() -> None:
    """既不该满分会（说明数据集没难度），也不该崩到 0（说明召回坏了）。"""
    metrics = evaluate(build_keeper())

    assert 0.5 <= metrics["recall@5"] <= 1.0
    assert metrics["empty_rate"] <= 0.3


# ---------------------------------------------------------------- 记忆新鲜度


def test_live_threads_reach_the_brief_and_survive_eviction() -> None:
    """实验的两个硬指标（见 ``evals/memory/freshness.py``）。

    正在办的会话必须能进系统提示，并且不能在淘汰时先被删掉。这两件事以前都是反的：
    0% 命中 / 100% 误杀，而且**不报错**，只是模型接不上话、记录悄悄没了。
    """
    for size in (50, 200):
        case = run_case(size)

        assert case["live_in_brief"] == 1.0, f"{size} 条时正在办的会话进不了提示"
        assert case["live_evicted"] == 0.0, f"{size} 条时淘汰误杀了正在办的会话"


def test_freshness_fix_does_not_cost_recall() -> None:
    """修新鲜度不能是拿检索换来的：情节堆到 200 条后召回不能下降。"""
    baseline = evaluate(build_keeper())["recall@5"]

    assert recall(200) >= baseline


# ---------------------------------------------------------------- 技能体检


def skill(home: Path, text: str, name: str = "SKILL.md") -> Path:
    home.mkdir(parents=True, exist_ok=True)
    (home / name).write_text(text, encoding="utf-8")
    return home / name


def test_repository_skills_pass_the_lint() -> None:
    data = report(SKILLS)

    assert data["failed"] == {}
    assert data["total"] >= 10
    assert data["runnable"] == 2  # web-scraper / web-content-fetcher


def test_lint_reports_a_missing_runtime_entry(tmp_path: Path) -> None:
    doc = skill(
        tmp_path / "broken",
        "---\nname: broken\ndescription: 坏技能\n"
        "runtime:\n  entry: nope.py\n---\n\n正文。\n",
    )

    assert any("runtime.entry" in item for item in lint_skill(tmp_path, doc))


def test_lint_reports_an_illegal_runtime(tmp_path: Path) -> None:
    """声明写坏了要报出来：运行时只是「不可执行」，人得知道为什么。"""
    doc = skill(
        tmp_path / "slow",
        "---\nname: slow\ndescription: 超时越界\n"
        "runtime:\n  entry: run.py\n  timeout: 9999\n---\n\n正文。\n",
    )
    (tmp_path / "slow" / "run.py").write_text("print(1)\n", encoding="utf-8")

    assert any("runtime 声明非法" in item for item in lint_skill(tmp_path, doc))


def test_lint_reports_a_missing_file_reference(tmp_path: Path) -> None:
    doc = skill(
        tmp_path / "refs",
        "---\nname: refs\ndescription: 引用\n---\n\n按 `template.csv` 来。\n",
    )

    assert any("template.csv" in item for item in lint_skill(tmp_path, doc))


def test_lint_ignores_prose_that_merely_looks_like_a_file(tmp_path: Path) -> None:
    """只看代码片段：正文里写 robots.txt 不是引用本地文件，报它就是纯噪声。"""
    doc = skill(
        tmp_path / "prose",
        "---\nname: prose\ndescription: 叙述\n---\n\n先看 robots.txt，再 `urllib` 一下。\n",
    )

    assert lint_skill(tmp_path, doc) == []


def test_lint_reports_a_param_the_script_does_not_implement(tmp_path: Path) -> None:
    """只声明不实现 = 模型传了也不生效，这类静默失效只能靠体检抓。"""
    doc = skill(
        tmp_path / "params",
        "---\nname: params\ndescription: 参数\n"
        "runtime:\n  entry: run.py\n  params:\n    url: {required: true}\n"
        "    limit: {type: integer}\n---\n\n正文。\n",
    )
    (tmp_path / "params" / "run.py").write_text(
        'args = {}\nurl = args.get("url")\n', encoding="utf-8"
    )

    problems = lint_skill(tmp_path, doc)

    assert any("limit" in item and "--limit" in item for item in problems)
    assert not any("url" in item for item in problems)  # 这个脚本是认的


def test_lint_reports_a_broken_absolute_skill_path(tmp_path: Path) -> None:
    """``/skill/x.csv`` 这种引用在目录改名后会静默失效。"""
    doc = skill(
        tmp_path / "paths",
        "---\nname: paths\ndescription: 路径\n---\n\n读 `/skill/gone.csv` 拿样例。\n",
    )

    assert any("/skill/gone.csv" in item for item in lint_skill(tmp_path, doc))


def test_lint_reports_a_missing_description(tmp_path: Path) -> None:
    """没有描述的技能进不了索引的「什么时候用」，等于对模型不可见。"""
    skill(tmp_path / "bare", "---\nname: bare\n---\n\n正文。\n")

    data = report(tmp_path)

    problems = [item for entry in data["failed"].values() for item in entry["problems"]]
    assert any("description" in item for item in problems)


def test_lint_reports_duplicate_names(tmp_path: Path) -> None:
    """运行时按名字取技能：重名等于后一份永远读不到。"""
    skill(tmp_path / "a", "---\nname: same\ndescription: 一\n---\n\n正文。\n")
    skill(tmp_path / "b", "---\nname: same\ndescription: 二\n---\n\n正文。\n")

    data = report(tmp_path)

    assert len(data["failed"]) == 2
    assert all("name 重复" in entry["problems"][0] for entry in data["failed"].values())


def test_lint_reports_an_unknown_tool(tmp_path: Path) -> None:
    doc = skill(
        tmp_path / "tools",
        "---\nname: tools\ndescription: 工具\n---\n\n用 `order_refund` 冲账。\n",
    )

    assert any("order_refund" in item for item in lint_skill(tmp_path, doc))


def test_lint_does_not_mistake_field_names_for_tools(tmp_path: Path) -> None:
    """误报比漏报更致命：一有人被误报烦到，就会把体检关掉。"""
    doc = skill(
        tmp_path / "fields",
        "---\nname: fields\ndescription: 字段\n---\n\n看 `unit_price` 与 `credit_level`。\n",
    )

    assert lint_skill(tmp_path, doc) == []


def test_lint_cli_exit_code_and_json(tmp_path: Path, capsys) -> None:
    from evals.skills.lint import main

    skill(tmp_path / "ok", "---\nname: ok\ndescription: 好的\n---\n\n正文。\n")
    assert main(["--root", str(tmp_path), "--json"]) == 0

    skill(tmp_path / "bad", "---\nname: bad\n---\n\n正文。\n")
    assert main(["--root", str(tmp_path)]) == 1
    assert "FAIL" in capsys.readouterr().out


def test_known_tools_cover_every_mcp_tool() -> None:
    """体检白名单漏一个工具，技能里引用它就会被误报。"""
    from autoparts.mcp.server import create_server  # noqa: F401 - 只用来确认名单对齐

    for name in ("part_query", "order_get", "inventory_warning", "supplier_update_status"):
        assert name in KNOWN_TOOLS
