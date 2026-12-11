"""工作区：路径安全和配额是它存在的理由，其余都是顺手的便利。"""

from __future__ import annotations

from pathlib import Path

import pytest

from autoparts.agent.workspace import (
    MAX_FILE_BYTES,
    MAX_FILES,
    Workspace,
    create_workspace,
)
from autoparts.shared.errors import ParamError


@pytest.fixture
def workspace(tmp_path: Path) -> Workspace:
    return Workspace(tmp_path)


def test_write_then_read_roundtrip(workspace: Workspace) -> None:
    saved = workspace.write("alice", "notes.md", "第一版\n")

    assert saved.path == "notes.md"
    assert workspace.read("alice", "notes.md") == "第一版\n".encode()


def test_a_second_turn_sees_what_the_first_wrote(workspace: Workspace) -> None:
    """跨轮保留是这个功能存在的唯一理由。"""
    workspace.write("alice", "steps/step1.py", "print(1)")

    assert [item.path for item in workspace.list("alice")] == ["steps/step1.py"]


def test_users_do_not_see_each_other(workspace: Workspace) -> None:
    workspace.write("alice", "secret.txt", "alice 的草稿")

    assert workspace.list("bob") == ()
    with pytest.raises(ParamError):
        workspace.read("bob", "secret.txt")


def test_parent_traversal_is_refused(workspace: Workspace) -> None:
    with pytest.raises(ParamError, match="不合法"):
        workspace.write("alice", "../escape.txt", "x")


def test_absolute_paths_are_stripped_not_trusted(workspace: Workspace) -> None:
    saved = workspace.write("alice", "/work/notes.md", "x")

    assert saved.path == "work/notes.md"  # 仍然落在自己的工作区里


def test_empty_and_control_characters_are_refused(workspace: Workspace) -> None:
    with pytest.raises(ParamError):
        workspace.write("alice", "   ", "x")
    with pytest.raises(ParamError):
        workspace.write("alice", "a\x01.txt", "x")


def test_the_single_file_cap(workspace: Workspace) -> None:
    with pytest.raises(ParamError, match="单文件上限"):
        workspace.write("alice", "big.txt", "x" * (MAX_FILE_BYTES + 1))


def test_the_file_count_cap(workspace: Workspace) -> None:
    for index in range(MAX_FILES):
        workspace.write("alice", f"f{index}.txt", "x")

    with pytest.raises(ParamError, match="最多"):
        workspace.write("alice", "one-more.txt", "x")


def test_overwriting_an_existing_file_does_not_hit_the_count_cap(
    workspace: Workspace,
) -> None:
    for index in range(MAX_FILES):
        workspace.write("alice", f"f{index}.txt", "x")

    assert workspace.write("alice", "f0.txt", "y").size == 1


def test_reading_a_missing_file_says_what_is_there(workspace: Workspace) -> None:
    workspace.write("alice", "a.txt", "x")

    with pytest.raises(ParamError, match=r"b\.txt") as error:
        workspace.read("alice", "b.txt")
    assert "a.txt" in error.value.hint  # 报错要告诉模型现在有什么


def test_clear_only_touches_one_user(workspace: Workspace) -> None:
    workspace.write("alice", "a.txt", "x")
    workspace.write("bob", "b.txt", "x")

    workspace.clear("alice")

    assert workspace.list("alice") == ()
    assert len(workspace.list("bob")) == 1


def test_close_removes_the_whole_root() -> None:
    workspace = create_workspace()
    root = workspace.root
    workspace.write("alice", "a.txt", "x")

    workspace.close()

    assert not root.exists()


def test_awkward_user_names_get_a_safe_directory(tmp_path: Path) -> None:
    workspace = Workspace(tmp_path)
    workspace.write("../../etc", "a.txt", "x")

    (directory,) = [item for item in tmp_path.iterdir() if item.is_dir()]
    assert ".." not in directory.name
    assert "/" not in directory.name
