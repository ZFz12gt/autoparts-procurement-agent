"""子 Agent：YAML 声明、工具范围、委派行为。

两条底线不许破：**写工具永远不给子 Agent**（审批挂在主图上，子图没有），
以及子 Agent 声明的范围只能在这个上限里**收窄**，不能扩大。
"""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from langchain_core.messages import AIMessage
from langchain_core.tools import tool
from tests.fakes import ScriptedChatModel

from autoparts.agent.harness.approval import APPROVAL_TOOLS
from autoparts.agent.subagents import (
    DELEGATE_TOOL,
    SubAgentSpec,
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


def test_allow_narrows_the_scope() -> None:
    spec = SubAgentSpec(name="a", description="a", prompt="a", allow=("part_",))

    assert [tool.name for tool in subagent_tools(TOOLS, spec)] == ["part_query"]


def test_empty_allow_means_all_read_only() -> None:
    spec = SubAgentSpec(name="a", description="a", prompt="a")

    assert [tool.name for tool in subagent_tools(TOOLS, spec)] == ["part_query"]


# ---------------------------------------------------------------- 委派


def test_delegate_forwards_the_answer() -> None:
    delegate = build_delegate_tool(TOOLS, model=model())

    assert delegate.name == DELEGATE_TOOL
    assert asyncio.run(delegate.ainvoke({"task": "统计一下"})) == "结论：查询正常。"


def test_unknown_agent_lists_the_available_ones() -> None:
    delegate = build_delegate_tool(TOOLS, model=model())

    with pytest.raises(BusinessError) as excinfo:
        asyncio.run(delegate.ainvoke({"task": "统计", "agent": "nope"}))

    assert "procurement-analyst" in str(excinfo.value.to_dict()["hint"])
