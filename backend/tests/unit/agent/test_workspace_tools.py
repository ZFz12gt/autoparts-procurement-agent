"""工作区工具：模型看到的是「列 / 读 / 写」，背后是宿主上的一个目录。"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from autoparts.agent.request_scope import use_user
from autoparts.agent.workspace import Workspace
from autoparts.agent.workspace_tools import workspace_tools
from autoparts.shared.errors import ParamError


@pytest.fixture
def tools(tmp_path: Path) -> dict[str, object]:
    workspace = Workspace(tmp_path)
    return {tool.name: tool for tool in workspace_tools(workspace)}


def call(tool: object, args: dict[str, object]) -> dict[str, object]:
    return json.loads(asyncio.run(tool.ainvoke(args)))  # type: ignore[attr-defined]


def test_write_then_list_then_read(tools: dict[str, object]) -> None:
    written = call(tools["write_workspace_file"], {"name": "steps/step1.py", "content": "print(1)"})

    assert written["data"]["path"] == "steps/step1.py"
    listed = call(tools["list_workspace_files"], {})
    assert listed["data"]["total"] == 1
    read = call(tools["read_workspace_file"], {"name": "steps/step1.py"})
    assert read["data"]["content"] == "print(1)"
    assert read["data"]["truncated"] is False


def test_reading_a_long_file_is_truncated_and_says_so(tmp_path: Path) -> None:
    workspace = Workspace(tmp_path)
    workspace.write("", "long.txt", "x" * 5000)  # 空串就是匿名用户
    tools = {tool.name: tool for tool in workspace_tools(workspace)}

    payload = call(tools["read_workspace_file"], {"name": "long.txt"})

    assert payload["data"]["truncated"] is True
    assert len(payload["data"]["content"]) == 4000
    assert "5000" in payload["meta"]["hint"]


def test_users_are_isolated(tmp_path: Path) -> None:
    workspace = Workspace(tmp_path)
    tools = {tool.name: tool for tool in workspace_tools(workspace)}

    with use_user("alice"):
        call(tools["write_workspace_file"], {"name": "a.txt", "content": "alice"})
    with use_user("bob"):
        assert call(tools["list_workspace_files"], {})["data"]["total"] == 0
        with pytest.raises(ParamError):
            call(tools["read_workspace_file"], {"name": "a.txt"})


def test_traversal_is_refused_through_the_tool(tools: dict[str, object]) -> None:
    with pytest.raises(ParamError):
        call(tools["write_workspace_file"], {"name": "../../escape.txt", "content": "x"})
