"""产物浏览工具：列一下、取一个。

它们只读产物库，不碰容器——容器执行完就删了，事后 docker cp 是取不回来的。
"""

from __future__ import annotations

import json

import pytest

from autoparts.agent.artifacts import InMemoryArtifactStore
from autoparts.agent.sandbox_files import DOWNLOAD_FILE_TOOL, LIST_FILES_TOOL, sandbox_file_tools
from autoparts.shared.errors import ParamError


def tools_with(*files: tuple[str, str, bytes]):
    store = InMemoryArtifactStore()
    for name, media, content in files:
        store.put(name, media, content)
    return store, {tool.name: tool for tool in sandbox_file_tools(store)}


def test_list_shows_download_urls() -> None:
    store, tools = tools_with(("report.csv", "text/csv", b"a,b\n"))

    payload = json.loads(tools[LIST_FILES_TOOL].invoke({}))

    assert payload["data"]["total"] == 1
    item = payload["data"]["files"][0]
    assert item["filename"] == "report.csv"
    assert item["downloadUrl"] == f"/api/artifacts/{store.list()[0].id}"


def test_list_is_empty_before_anything_is_generated() -> None:
    _, tools = tools_with()

    payload = json.loads(tools[LIST_FILES_TOOL].invoke({}))

    assert payload["data"]["files"] == []


def test_download_by_filename() -> None:
    _, tools = tools_with(("chart.svg", "image/svg+xml", b"<svg/>"))

    payload = json.loads(tools[DOWNLOAD_FILE_TOOL].invoke({"name": "chart.svg"}))

    assert payload["data"]["filename"] == "chart.svg"


def test_download_by_id() -> None:
    store, tools = tools_with(("a.csv", "text/csv", b"1"))

    artifact_id = store.list()[0].id
    payload = json.loads(tools[DOWNLOAD_FILE_TOOL].invoke({"name": artifact_id}))

    assert payload["data"]["id"] == artifact_id


def test_unknown_file_lists_what_is_available() -> None:
    """报错要让模型能改一次就过。"""
    _, tools = tools_with(("a.csv", "text/csv", b"1"))

    with pytest.raises(ParamError) as excinfo:
        tools[DOWNLOAD_FILE_TOOL].invoke({"name": "nope.csv"})

    assert "a.csv" in str(excinfo.value.to_dict()["hint"])


def test_empty_name_is_rejected() -> None:
    _, tools = tools_with()

    with pytest.raises(ParamError):
        tools[DOWNLOAD_FILE_TOOL].invoke({"name": "   "})
