"""Skills：解析、索引、按需加载。

重点在三个「不许」：名字不许乱（防目录穿越）、坏文件不许连累别的技能、
正文不许出现在索引里（否则渐进披露就白做了）。
"""

from __future__ import annotations

from pathlib import Path

import pytest

from autoparts.agent.skills import (
    MAX_BODY,
    SKILL_TOOL,
    build_skill_tool,
    index_prompt,
    load_skills,
)
from autoparts.shared.errors import ParamError


def write(directory: Path, name: str, text: str) -> Path:
    path = directory / name
    path.write_text(text, encoding="utf-8")
    return path


def skill_md(name: str = "demo", description: str = "演示用") -> str:
    return f"---\nname: {name}\ndescription: {description}\n---\n\n# 标题\n\n正文内容。\n"


# ---------------------------------------------------------------- 解析


def test_loads_a_valid_skill(tmp_path: Path) -> None:
    write(tmp_path, "demo.md", skill_md())

    (skill,) = load_skills(tmp_path)

    assert skill.name == "demo"
    assert skill.description == "演示用"
    assert "正文内容" in skill.body


def test_repository_skills_are_valid() -> None:
    """仓库自带的技能必须都能解析，否则部署后模型手里就是空索引。"""
    skills = load_skills(Path(__file__).resolve().parents[3] / "skills")

    assert {skill.name for skill in skills} >= {
        "procurement-analysis",
        "supplier-onboarding",
        "inventory-replenish",
    }
    assert all(skill.description for skill in skills)


def test_missing_directory_is_not_an_error(tmp_path: Path) -> None:
    """技能是增强不是依赖：没有目录也要能启动。"""
    assert load_skills(tmp_path / "nope") == ()


def test_missing_front_matter_is_skipped(tmp_path: Path) -> None:
    write(tmp_path, "plain.md", "# 只有正文\n")

    assert load_skills(tmp_path) == ()


def test_unreadable_file_is_skipped(tmp_path: Path) -> None:
    """读不了（这里用同名目录模拟）只跳过这一份，不连累其它。"""
    (tmp_path / "broken.md").mkdir()
    write(tmp_path, "good.md", skill_md(name="good"))

    assert [skill.name for skill in load_skills(tmp_path)] == ["good"]


def test_unclosed_front_matter_is_skipped(tmp_path: Path) -> None:
    write(tmp_path, "a.md", "---\nname: demo\ndescription: 演示\n")

    assert load_skills(tmp_path) == ()


def test_front_matter_must_be_a_mapping(tmp_path: Path) -> None:
    write(tmp_path, "a.md", "---\n- 不是 mapping\n---\n正文\n")

    assert load_skills(tmp_path) == ()


def test_broken_yaml_is_skipped(tmp_path: Path) -> None:
    write(tmp_path, "bad.md", "---\nname: [unclosed\n---\n正文\n")

    assert load_skills(tmp_path) == ()


def test_invalid_name_is_skipped(tmp_path: Path) -> None:
    """名字会被拼进文件路径：允许 `../` 就是目录穿越。"""
    write(tmp_path, "evil.md", skill_md(name="../../etc/passwd"))

    assert load_skills(tmp_path) == ()


def test_name_with_uppercase_or_space_is_skipped(tmp_path: Path) -> None:
    write(tmp_path, "a.md", skill_md(name="Demo Skill"))

    assert load_skills(tmp_path) == ()


def test_missing_description_is_skipped(tmp_path: Path) -> None:
    write(tmp_path, "a.md", "---\nname: demo\n---\n正文\n")

    assert load_skills(tmp_path) == ()


def test_empty_body_is_skipped(tmp_path: Path) -> None:
    write(tmp_path, "a.md", "---\nname: demo\ndescription: 演示\n---\n\n   \n")

    assert load_skills(tmp_path) == ()


def test_duplicate_names_keep_the_first(tmp_path: Path) -> None:
    write(tmp_path, "a.md", skill_md(name="demo", description="第一份"))
    write(tmp_path, "b.md", skill_md(name="demo", description="第二份"))

    (skill,) = load_skills(tmp_path)

    assert skill.description == "第一份"


def test_body_is_capped(tmp_path: Path) -> None:
    """手册再长也不该一次吃掉半张上下文。"""
    write(tmp_path, "long.md", "---\nname: long\ndescription: 长\n---\n" + "字" * (MAX_BODY + 500))

    (skill,) = load_skills(tmp_path)

    assert len(skill.body) == MAX_BODY


def test_one_broken_file_does_not_block_the_others(tmp_path: Path) -> None:
    write(tmp_path, "good.md", skill_md(name="good"))
    write(tmp_path, "bad.md", "没有 front-matter")

    assert [skill.name for skill in load_skills(tmp_path)] == ["good"]


# ---------------------------------------------------------------- 索引与工具


def test_index_lists_names_but_not_bodies(tmp_path: Path) -> None:
    write(tmp_path, "demo.md", skill_md(name="demo"))
    skills = load_skills(tmp_path)

    text = index_prompt(skills)

    assert "demo" in text
    assert SKILL_TOOL in text
    assert "正文内容" not in text  # 渐进披露的核心：索引里不放正文


def test_index_is_empty_without_skills() -> None:
    assert index_prompt(()) == ""


def test_index_tells_the_model_not_to_guess(tmp_path: Path) -> None:
    write(tmp_path, "demo.md", skill_md())

    assert "不要凭印象" in index_prompt(load_skills(tmp_path))


def test_tool_returns_the_body(tmp_path: Path) -> None:
    write(tmp_path, "demo.md", skill_md())
    skills = load_skills(tmp_path)

    tool = build_skill_tool(skills)

    assert "正文内容" in tool.invoke({"name": "demo"})


def test_unknown_skill_lists_the_available_ones(tmp_path: Path) -> None:
    """报错要能让模型改一次就过：把可用名字给它。"""
    write(tmp_path, "demo.md", skill_md())
    tool = build_skill_tool(load_skills(tmp_path))

    with pytest.raises(ParamError) as excinfo:
        tool.invoke({"name": "nope"})

    assert "demo" in str(excinfo.value.to_dict()["hint"])


def test_unknown_skill_with_no_skills_at_all(tmp_path: Path) -> None:
    tool = build_skill_tool(())

    with pytest.raises(ParamError) as excinfo:
        tool.invoke({"name": "anything"})

    assert "当前没有可用技能" in str(excinfo.value.to_dict()["hint"])


def test_tool_description_scopes_its_use(tmp_path: Path) -> None:
    tool = build_skill_tool(load_skills(tmp_path))

    assert "普通问答不要加载" in (tool.description or "")
