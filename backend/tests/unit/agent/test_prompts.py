"""提示词加载测试。

提示词的失败方式都很安静：读不到就用默认值、改完不生效、名字能穿越目录。所以每种
都单独钉一遍，尤其是「改了文件下一次调用就生效」——那是外置的全部意义。
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from autoparts.agent import prompts
from autoparts.settings import Settings
from autoparts.shared.errors import ConfigError


@pytest.fixture(autouse=True)
def _clear_cache() -> None:
    prompts._cache.clear()
    yield
    prompts._cache.clear()


def settings_for(directory: Path) -> Settings:
    return Settings(prompts_dir=directory)


def write(directory: Path, name: str, text: str, *, mtime: float | None = None) -> Path:
    path = directory / f"{name}.md"
    path.write_text(text, encoding="utf-8")
    if mtime is not None:
        os.utime(path, (mtime, mtime))
    return path


def test_repository_prompt_is_available() -> None:
    """仓库自带的 main.md 必须能被读到，否则部署即失败。"""
    text = prompts.load_prompt()

    assert "采购助手" in text
    assert prompts.available_prompts().count("main") == 1


def test_prompt_path_resolves_under_the_configured_directory(tmp_path: Path) -> None:
    path = prompts.prompt_path("main", settings_for(tmp_path))

    assert path == tmp_path / "main.md"


@pytest.mark.parametrize("name", ["../secrets", "Main", "a/b", "", "main.md"])
def test_illegal_names_are_rejected_before_touching_the_filesystem(
    name: str, tmp_path: Path
) -> None:
    """名字将来可能来自配置甚至请求：少一层检查就是一次读任意文件。"""
    with pytest.raises(ConfigError, match="提示词名非法"):
        prompts.prompt_path(name, settings_for(tmp_path))


def test_missing_file_fails_loudly(tmp_path: Path) -> None:
    with pytest.raises(ConfigError) as excinfo:
        prompts.load_prompt("main", settings_for(tmp_path))

    assert "不存在" in str(excinfo.value)
    assert excinfo.value.hint


def test_empty_file_fails_loudly(tmp_path: Path) -> None:
    """空提示词会让模型自由发挥：宁可启动失败，也不要静默降级。"""
    write(tmp_path, "main", "   \n\n")

    with pytest.raises(ConfigError, match="为空"):
        prompts.load_prompt("main", settings_for(tmp_path))


def test_content_is_trimmed(tmp_path: Path) -> None:
    write(tmp_path, "main", "\n\n  只有一句话  \n\n")

    assert prompts.load_prompt("main", settings_for(tmp_path)) == "只有一句话"


def test_editing_the_file_takes_effect_without_restart(tmp_path: Path) -> None:
    """这是外置提示词的全部意义：改 md 不用改代码、不用重启。"""
    settings = settings_for(tmp_path)
    write(tmp_path, "main", "第一版", mtime=1_000_000)
    assert prompts.load_prompt("main", settings) == "第一版"

    write(tmp_path, "main", "第二版", mtime=1_000_100)
    assert prompts.load_prompt("main", settings) == "第二版"


def test_unchanged_file_is_served_from_cache(tmp_path: Path) -> None:
    """没改过就不重复读盘：mtime 一样直接返回上次的内容。"""
    settings = settings_for(tmp_path)
    write(tmp_path, "main", "稳定内容", mtime=1_000_000)
    first = prompts.load_prompt("main", settings)

    # 绕过缓存直接读文件会拿到新内容，但 mtime 没变，所以仍返回缓存里的旧文本
    (tmp_path / "main.md").write_text("偷偷改内容但不动 mtime", encoding="utf-8")
    os.utime(tmp_path / "main.md", (1_000_000, 1_000_000))

    assert prompts.load_prompt("main", settings) == first


def test_available_prompts_lists_markdown_files(tmp_path: Path) -> None:
    write(tmp_path, "main", "a")
    write(tmp_path, "review", "b")
    (tmp_path / "notes.txt").write_text("x", encoding="utf-8")

    assert prompts.available_prompts(settings_for(tmp_path)) == ("main", "review")


def test_available_prompts_is_empty_when_directory_missing(tmp_path: Path) -> None:
    assert prompts.available_prompts(settings_for(tmp_path / "nope")) == ()
