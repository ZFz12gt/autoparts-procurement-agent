"""子 Agent：YAML 声明、工具范围、委派行为。

两条底线不许破：**写工具永远不给子 Agent**（审批挂在主图上，子图没有），
以及子 Agent 声明的范围只能在这个上限里**收窄**，不能扩大。
"""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from langchain.agents import create_agent
from langchain_core.messages import AIMessage, HumanMessage
from langchain_core.tools import tool
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command
from tests.fakes import ScriptedChatModel

from autoparts.agent.harness.approval import APPROVAL_TOOLS
from autoparts.agent.harness.config import load_harness_config
from autoparts.agent.harness.middlewares import build_middlewares
from autoparts.agent.skills import SkillCatalogMiddleware, SkillLibrary, skill_tools
from autoparts.agent.subagents import (
    DELEGATE_TOOL,
    SubAgentSpec,
    approval_coverage_gaps,
    build_delegate_tool,
    default_subagents,
    load_subagents,
    read_only_subset,
    subagent_tools,
)
from autoparts.shared.errors import BusinessError


@tool("part_query")
def part_query(keyword: str) -> str:
    """查零件。"""
    return keyword


@tool("order_create")
def order_create() -> str:
    """下单（写操作）。"""
    return "created"


TOOLS = [part_query, order_create]


def write_yaml(directory: Path, name: str, text: str) -> None:
    directory.mkdir(exist_ok=True)
    (directory / f"{name}.yaml").write_text(text, encoding="utf-8")


def model() -> ScriptedChatModel:
    return ScriptedChatModel(responses=[AIMessage(content="结论：查询正常。")])


# ---------------------------------------------------------------- 声明


def test_missing_directory_falls_back_to_builtin(tmp_path: Path) -> None:
    """子 Agent 是增强不是依赖：目录没有也要能启动。"""
    specs = load_subagents(tmp_path / "nope")

    assert [spec.name for spec in specs] == ["procurement-analyst"]


def test_loads_yaml_declarations(tmp_path: Path) -> None:
    write_yaml(tmp_path, "a", "name: auditor\ndescription: 审查\nprompt: 你负责审查\n")

    specs = load_subagents(tmp_path)

    assert specs[0].name == "auditor"
    assert specs[0].prompt == "你负责审查"


def test_broken_yaml_is_skipped(tmp_path: Path) -> None:
    write_yaml(tmp_path, "ok", "name: good\nprompt: 正文\n")
    write_yaml(tmp_path, "bad", "name: [unclosed\nprompt: x\n")
    write_yaml(tmp_path, "empty", "description: 只有描述\n")

    assert [spec.name for spec in load_subagents(tmp_path)] == ["good"]


def test_all_declarations_broken_falls_back_to_builtin(tmp_path: Path) -> None:
    write_yaml(tmp_path, "bad", "没有 name 也没有 prompt\n")

    assert load_subagents(tmp_path) == default_subagents()


def test_repository_declarations_are_valid() -> None:
    """仓库里的声明必须都能解析，否则部署后委派工具就只剩一个内置的。"""
    specs = load_subagents(Path(__file__).resolve().parents[3] / "subagents")

    assert {spec.name for spec in specs} >= {"procurement-analyst", "supplier-auditor"}


# ---------------------------------------------------------------- 工具范围


def test_read_only_subset_drops_every_write_tool() -> None:
    names = {tool.name for tool in read_only_subset(TOOLS)}

    assert names == {"part_query"}
    assert not (names & APPROVAL_TOOLS)


def test_delegate_never_gets_write_tools() -> None:
    """就算 YAML 要求 order_ 前缀，写工具也不给。"""
    spec = SubAgentSpec(name="x", description="x", prompt="x", allow=("order_",))

    assert subagent_tools(TOOLS, spec) == []


def test_accepts_the_reference_yaml_keys(tmp_path: Path) -> None:
    """``system_prompt`` / ``tools`` / ``interrupt_on`` 是参考实现的写法，照收不误。"""
    write_yaml(
        tmp_path,
        "erp",
        "name: erp\ndescription: 下单\nsystem_prompt: 你负责下单\n"
        "tools: [order]\n"
        "interrupt_on:\n  order_create:\n    allowed_decisions: [approve, reject]\n",
    )

    spec = load_subagents(tmp_path)[0]

    assert spec.prompt == "你负责下单"
    assert spec.allow == ("order",)
    # 写了 interrupt_on 就等于声明可写；审批由子图里的中间件统一加
    assert spec.writable is True


def test_interrupt_on_keeps_the_allowed_decisions(tmp_path: Path) -> None:
    """YAML 里的 allowed_decisions 必须真的被带进规格，而不是只当「有写权限」的信号。"""
    write_yaml(
        tmp_path,
        "erp",
        "name: erp\nprompt: x\ntools: [order]\n"
        "interrupt_on:\n"
        "  order_create:\n    allowed_decisions: [approve, reject]\n"
        "  order_update: [approve]\n"
        "  part_create: true\n",
    )

    spec = load_subagents(tmp_path)[0]

    assert spec.interrupt_on["order_create"] == ("approve", "reject")
    assert spec.interrupt_on["order_update"] == ("approve",)
    # 只写 true / 只写工具名 = 参考实现的默认：approve + reject（不给 edit）
    assert spec.interrupt_on["part_create"] == ("approve", "reject")


def test_interrupt_on_with_a_bad_value_is_skipped(tmp_path: Path) -> None:
    """写错的值不能悄悄变成「默认全集」——那样等于没配，却看起来配了。"""
    write_yaml(
        tmp_path,
        "erp",
        "name: erp\nprompt: x\ntools: [order]\ninterrupt_on:\n  order_create: [ship_it]\n",
    )

    spec = load_subagents(tmp_path)[0]

    assert spec.interrupt_on == {}
    assert spec.writable is False


def test_tool_patterns_match_by_precedence(tmp_path: Path) -> None:
    """精确 → ``前缀_`` → 子串。纯子串会让 order 命中 reorder_item 这类意外工具。"""
    write_yaml(tmp_path, "a", "name: a\nprompt: x\ntools: [part_query, order]\n")

    spec = load_subagents(tmp_path)[0]

    assert [tool.name for tool in subagent_tools(TOOLS, spec)] == ["part_query"]


def test_allow_narrows_the_scope() -> None:
    spec = SubAgentSpec(name="a", description="a", prompt="a", allow=("part_",))

    assert [tool.name for tool in subagent_tools(TOOLS, spec)] == ["part_query"]


def test_empty_allow_means_all_read_only() -> None:
    spec = SubAgentSpec(name="a", description="a", prompt="a")

    assert [tool.name for tool in subagent_tools(TOOLS, spec)] == ["part_query"]


def test_approval_coverage_is_declared_for_every_subagent() -> None:
    """装配时的硬门禁：拿到写工具的子 Agent 必须声明 writable，且写工具要有范围。"""
    repo = Path(__file__).resolve().parents[3] / "subagents"
    for spec in default_subagents():
        assert approval_coverage_gaps(subagent_tools(TOOLS, spec)) == []

    for spec in load_subagents(repo):
        gaps = approval_coverage_gaps(subagent_tools(TOOLS, spec))
        if gaps:
            assert spec.writable, f"{spec.name} 拿到了写工具却没声明 writable"
        if spec.writable:
            assert spec.allow, f"{spec.name} 是 writable，必须显式列出 allow"


def test_writable_subagent_gets_the_write_tools_it_asks_for() -> None:
    spec = SubAgentSpec(
        name="order", description="下单", prompt="x", allow=("order_",), writable=True
    )

    assert [tool.name for tool in subagent_tools(TOOLS, spec)] == ["order_create"]


def test_writable_without_allow_falls_back_to_read_only() -> None:
    """writable 却不写 allow = 让模型自己决定能改什么，不可接受。"""
    spec = SubAgentSpec(name="order", description="下单", prompt="x", writable=True)

    assert [tool.name for tool in subagent_tools(TOOLS, spec)] == ["part_query"]


def test_writable_subagent_still_stops_for_approval() -> None:
    """写工具被放出来之后，必须真的被 ApprovalMiddleware 拦住（否则就是绕审）。

    这里走真实装配：主图带 checkpointer，子 Agent 声明 writable。
    预期是主图停在 ``order_create`` 的审批中断上，**且写操作一次都没执行**。
    """
    writes: list[str] = []

    @tool("order_create")
    def write_order() -> str:
        """下单。"""
        writes.append("write")
        return "created"

    spec = SubAgentSpec(
        name="order", description="下单", prompt="下单", allow=("order_",), writable=True
    )
    sub_model = ScriptedChatModel(
        responses=[
            AIMessage(
                content="",
                tool_calls=[{"name": "order_create", "args": {}, "id": "w1", "type": "tool_call"}],
            ),
            AIMessage(content="子Agent：已下单"),
        ]
    )
    delegate = build_delegate_tool([write_order], model=sub_model, specs=[spec])
    main_model = ScriptedChatModel(
        responses=[
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "name": DELEGATE_TOOL,
                        "args": {"task": "下单"},
                        "id": "c1",
                        "type": "tool_call",
                    }
                ],
            ),
            AIMessage(content="主：完成"),
        ]
    )
    graph = create_agent(
        main_model,
        [delegate],
        middleware=build_middlewares(load_harness_config(), breaker=False),
        checkpointer=InMemorySaver(),
    )
    config = {"configurable": {"thread_id": "writable-subagent"}}

    paused = asyncio.run(graph.ainvoke({"messages": [HumanMessage(content="下单")]}, config))
    pending = paused.get("__interrupt__") or []
    assert [item.value["tool"] for item in pending] == ["order_create"]
    assert writes == [], "审批之前写操作不能执行"

    finished = asyncio.run(graph.ainvoke(Command(resume={"decision": "approve"}), config))
    assert writes == ["write"], "批准后应该恰好执行一次"
    assert not finished.get("__interrupt__")


def test_coverage_gap_names_the_write_tool() -> None:
    """审计本身要能报出名字，否则告警只说「有风险」而说不清哪一条。"""
    assert approval_coverage_gaps(TOOLS) == ["order_create"]
    assert approval_coverage_gaps([part_query]) == []


# ---------------------------------------------------------------- 委派


def test_delegate_forwards_the_answer() -> None:
    delegate = build_delegate_tool(TOOLS, model=model())

    assert delegate.name == DELEGATE_TOOL
    assert asyncio.run(delegate.ainvoke({"task": "统计一下"})) == "结论：查询正常。"


def test_subagent_prompt_carries_the_skill_catalog(tmp_path: Path) -> None:
    """子 Agent 手里有 read_skill，看不到目录就只能是盲取。"""
    (tmp_path / "demo.md").write_text(
        "---\nname: demo\ndescription: 演示用\n---\n\n正文。\n", encoding="utf-8"
    )
    scripted = model()
    delegate = build_delegate_tool(TOOLS, model=scripted, skills=SkillLibrary(tmp_path))

    asyncio.run(delegate.ainvoke({"task": "统计一下"}))

    system = str(scripted.calls[0][0].content)
    assert "builtin/demo" in system        # 目录填进了槽位
    assert "SKILLS_CATALOG" not in system  # 槽位本身不该留在提示词里


def test_subagent_gets_the_skill_readers_with_the_catalog(tmp_path: Path) -> None:
    """目录给了却读不到 = 画了张走不了的地图。读取工具只读，补进来不放开任何权限。"""
    (tmp_path / "demo.md").write_text(
        "---\nname: demo\ndescription: 演示用\n---\n\n正文。\n", encoding="utf-8"
    )
    library = SkillLibrary(tmp_path)
    readers = skill_tools(library)
    scripted = model()

    delegate = build_delegate_tool([*TOOLS, *readers], model=scripted, skills=library)

    asyncio.run(delegate.ainvoke({"task": "统计一下"}))
    granted = {tool.name for tool in scripted.bound_tools}
    assert {"list_skills", "read_skill", "read_skill_resource"} <= granted
    assert "run_skill" not in granted  # 子图里跑脚本只会把失败变成一个空结论


def test_middleware_is_part_of_the_agent_stack(tmp_path: Path) -> None:
    """装配这一层最容易漏：中间件没挂上，槽位就永远是个注释。"""
    from autoparts.agent.harness.config import load_harness_config
    from autoparts.agent.harness.middlewares import build_middlewares

    stack = build_middlewares(load_harness_config(), skills=SkillLibrary(tmp_path))

    assert any(isinstance(item, SkillCatalogMiddleware) for item in stack)
    without = build_middlewares(load_harness_config())
    assert not any(isinstance(item, SkillCatalogMiddleware) for item in without)


def test_unknown_agent_lists_the_available_ones() -> None:
    delegate = build_delegate_tool(TOOLS, model=model())

    with pytest.raises(BusinessError) as excinfo:
        asyncio.run(delegate.ainvoke({"task": "统计", "agent": "nope"}))

    assert "procurement-analyst" in str(excinfo.value.to_dict()["hint"])
