"""Skills：解析、索引、按需加载。

重点在三个「不许」：名字不许乱（防目录穿越）、坏文件不许连累别的技能、
正文不许出现在索引里（否则渐进披露就白做了）。
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from autoparts.agent.artifacts import InMemoryArtifactStore
from autoparts.agent.sandbox import SandboxFile
from autoparts.agent.skills import (
    MAX_BODY,
    READ_TOOL,
    SkillResult,
    SkillRun,
    index_prompt,
    load_skills,
    skill_tools,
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
    assert READ_TOOL in text
    assert "正文内容" not in text  # 渐进披露的核心：索引里不放正文


def test_index_is_empty_without_skills() -> None:
    assert index_prompt(()) == ""


def test_index_tells_the_model_not_to_guess(tmp_path: Path) -> None:
    write(tmp_path, "demo.md", skill_md())

    assert "不要凭印象" in index_prompt(load_skills(tmp_path))


def tools_of(skills: object) -> dict[str, object]:
    return {tool.name: tool for tool in skill_tools(skills)}  # type: ignore[arg-type]


def test_read_returns_the_body(tmp_path: Path) -> None:
    write(tmp_path, "demo.md", skill_md())

    tools = tools_of(load_skills(tmp_path))

    assert "正文内容" in tools["read_skill"].invoke({"name": "demo"})


def test_unknown_skill_lists_the_available_ones(tmp_path: Path) -> None:
    """报错要能让模型改一次就过：把可用名字给它。"""
    write(tmp_path, "demo.md", skill_md())
    tool = tools_of(load_skills(tmp_path))["read_skill"]

    with pytest.raises(ParamError) as excinfo:
        tool.invoke({"name": "nope"})

    assert "demo" in str(excinfo.value.to_dict()["hint"])


def test_unknown_skill_with_no_skills_at_all(tmp_path: Path) -> None:
    tool = tools_of(())["read_skill"]

    with pytest.raises(ParamError) as excinfo:
        tool.invoke({"name": "anything"})

    assert "当前没有可用技能" in str(excinfo.value.to_dict()["hint"])


def test_tool_description_scopes_its_use(tmp_path: Path) -> None:
    tool = tools_of(load_skills(tmp_path))["read_skill"]

    assert "普通问答不要读" in (tool.description or "")


# ---------------------------------------------------------------- 目录布局与四个工具


def write_bundle(root: Path, *, runtime: str = "") -> Path:
    """造一个带资源的多文件技能（原项目的布局）。"""
    home = root / "bundle"
    home.mkdir()
    (home / "SKILL.md").write_text(
        "---\nname: bundle\ndescription: 带资源的技能\n"
        + runtime
        + "---\n\n# 正文\n\n按步骤做。\n",
        encoding="utf-8",
    )
    (home / "template.csv").write_text("型号,数量\n", encoding="utf-8")
    (home / "run.py").write_text("print('脚本跑起来了')\n", encoding="utf-8")
    return root


def test_directory_layout_is_loaded_with_resources(tmp_path: Path) -> None:
    write_bundle(tmp_path)

    (skill,) = load_skills(tmp_path)

    assert skill.name == "bundle"
    assert skill.resources == ("run.py", "template.csv")  # 脚本也算资源：模型能读源码
    assert skill.home is not None


def test_list_skills_summarises(tmp_path: Path) -> None:
    write_bundle(tmp_path)
    tools = tools_of(load_skills(tmp_path))

    payload = json.loads(tools["list_skills"].invoke({}))

    assert payload["data"]["skills"][0]["name"] == "bundle"
    assert payload["data"]["skills"][0]["resources"] == ["run.py", "template.csv"]
    assert payload["data"]["skills"][0]["runnable"] is False


def test_read_resource_returns_the_file(tmp_path: Path) -> None:
    write_bundle(tmp_path)
    tools = tools_of(load_skills(tmp_path))

    assert "型号,数量" in tools["read_skill_resource"].invoke(
        {"name": "bundle", "path": "template.csv"}
    )


def test_read_resource_rejects_paths_outside_the_skill(tmp_path: Path) -> None:
    """资源名必须是白名单里的一个：否则 ../ 又能读到任意文件。"""
    write_bundle(tmp_path)
    tools = tools_of(load_skills(tmp_path))

    with pytest.raises(ParamError) as excinfo:
        tools["read_skill_resource"].invoke({"name": "bundle", "path": "../../etc/passwd"})

    assert "template.csv" in str(excinfo.value.to_dict()["hint"])


def test_run_skill_is_not_registered_without_a_runner(tmp_path: Path) -> None:
    """没沙箱就不该有这个工具：在宿主上跑脚本等于把 shell 交给模型。"""
    write_bundle(tmp_path)

    assert "run_skill" not in tools_of(load_skills(tmp_path))


def test_run_skill_requires_a_runtime_declaration(tmp_path: Path) -> None:
    write_bundle(tmp_path)

    async def runner(_run: SkillRun) -> SkillResult:
        return SkillResult(0, "ok")

    tools = {tool.name: tool for tool in skill_tools(load_skills(tmp_path), runner=runner)}

    with pytest.raises(ParamError):
        asyncio.run(tools["run_skill"].ainvoke({"name": "bundle"}))


def test_run_skill_passes_the_script_and_args_to_the_runner(tmp_path: Path) -> None:
    write_bundle(
        tmp_path,
        runtime=(
            "runtime:\n  entry: run.py\n  interpreter: python\n  timeout: 30\n"
            "  params:\n    url: {required: true}\n"
        ),
    )
    seen: list[SkillRun] = []

    async def runner(run: SkillRun) -> SkillResult:
        seen.append(run)
        return SkillResult(0, "抓完了")

    tools = {tool.name: tool for tool in skill_tools(load_skills(tmp_path), runner=runner)}

    payload = json.loads(
        asyncio.run(tools["run_skill"].ainvoke({"name": "bundle", "params": {"url": "https://x"}}))
    )

    assert payload["data"]["output"] == "抓完了"
    # 脚本内容走 stdin（容器里没有那个文件），参数走 argv
    assert seen[0].script.startswith("print('脚本跑起来了')")
    assert seen[0].argv == ("--url", "https://x")
    assert seen[0].network is False  # 没声明就是不给网络
    # 技能目录要跟着走：执行器把它只读挂到 /skill，脚本才能读自己的数据文件
    assert seen[0].home == (tmp_path / "bundle").resolve()


def test_run_skill_network_is_only_what_the_skill_declares(tmp_path: Path) -> None:
    """联网是技能声明出来的能力，模型改不了。"""
    write_bundle(tmp_path, runtime="runtime:\n  entry: run.py\n  network: true\n")
    seen: list[SkillRun] = []

    async def runner(run: SkillRun) -> SkillResult:
        seen.append(run)
        return SkillResult(0, "ok")

    tools = {tool.name: tool for tool in skill_tools(load_skills(tmp_path), runner=runner)}
    asyncio.run(tools["run_skill"].ainvoke({"name": "bundle"}))

    assert seen[0].network is True


def test_run_skill_refuses_an_entry_outside_the_skill_directory(tmp_path: Path) -> None:
    """entry 也是路径：写 ../ 就能让容器跑别的脚本。"""
    write_bundle(tmp_path, runtime="runtime:\n  entry: ../run.py\n")

    async def runner(_run: SkillRun) -> SkillResult:
        return SkillResult(0, "不该跑到这里")

    tools = {tool.name: tool for tool in skill_tools(load_skills(tmp_path), runner=runner)}

    with pytest.raises(ParamError):
        asyncio.run(tools["run_skill"].ainvoke({"name": "bundle"}))


def test_run_skill_reports_a_missing_script(tmp_path: Path) -> None:
    write_bundle(tmp_path, runtime="runtime:\n  entry: nope.py\n")

    async def runner(_run: SkillRun) -> SkillResult:
        return SkillResult(0, "x")

    tools = {tool.name: tool for tool in skill_tools(load_skills(tmp_path), runner=runner)}

    with pytest.raises(ParamError):
        asyncio.run(tools["run_skill"].ainvoke({"name": "bundle"}))


def test_run_skill_validates_params(tmp_path: Path) -> None:
    write_bundle(
        tmp_path,
        runtime=(
            "runtime:\n  entry: run.py\n  params:\n    url: {required: true}\n"
        ),
    )

    async def runner(_run: SkillRun) -> SkillResult:
        return SkillResult(0, "ok")

    tools = {tool.name: tool for tool in skill_tools(load_skills(tmp_path), runner=runner)}

    with pytest.raises(ParamError):
        asyncio.run(tools["run_skill"].ainvoke({"name": "bundle", "params": {}}))
    with pytest.raises(ParamError):
        asyncio.run(
            tools["run_skill"].ainvoke({"name": "bundle", "params": {"url": "x", "evil": "y"}})
        )


def test_run_skill_stores_declared_artifacts(tmp_path: Path) -> None:
    """声明了产物的技能：文件要变成用户能下载的产物，而不是随容器退出丢掉。"""
    write_bundle(
        tmp_path,
        runtime="runtime:\n  entry: run.py\n  artifacts:\n    - '*.png'\n",
    )
    seen: list[SkillRun] = []
    store = InMemoryArtifactStore()

    async def runner(run: SkillRun) -> SkillResult:
        seen.append(run)
        return SkillResult(
            0,
            "画好了",
            (
                SandboxFile("chart.png", b"\x89PNG"),
                SandboxFile("debug.log", b"noise"),
            ),
        )

    tools = {
        tool.name: tool
        for tool in skill_tools(load_skills(tmp_path), runner=runner, store=store)
    }
    payload = json.loads(
        asyncio.run(tools["run_skill"].ainvoke({"name": "bundle"}))
    )

    # 执行器要知道该收集产物，否则 /output 根本不会挂上去
    assert seen[0].artifacts == ("*.png",)
    # 只收声明过的模式：脚本顺手写的中间文件不该出现在用户的下载列表里
    stored = payload["data"]["artifacts"]
    assert [item["filename"] for item in stored] == ["chart.png"]
    assert store.get(stored[0]["id"]).content == b"\x89PNG"


def test_run_skill_warns_when_declared_artifacts_are_missing(tmp_path: Path) -> None:
    """写了 artifacts 却什么都没产出：几乎总是脚本把文件写到了 /output 之外。"""
    write_bundle(
        tmp_path, runtime="runtime:\n  entry: run.py\n  artifacts:\n    - '*.png'\n"
    )

    async def runner(_run: SkillRun) -> SkillResult:
        return SkillResult(0, "ok")

    tools = {
        tool.name: tool
        for tool in skill_tools(
            load_skills(tmp_path), runner=runner, store=InMemoryArtifactStore()
        )
    }
    payload = json.loads(asyncio.run(tools["run_skill"].ainvoke({"name": "bundle"})))

    assert "artifacts" not in payload["data"]
    assert "/output" in payload["data"]["warning"]


def test_run_skill_refuses_to_drop_artifacts_silently(tmp_path: Path) -> None:
    """没配产物存储就报错：静默丢弃等于骗模型「文件已经给用户了」。"""
    write_bundle(
        tmp_path, runtime="runtime:\n  entry: run.py\n  artifacts:\n    - '*.png'\n"
    )

    async def runner(_run: SkillRun) -> SkillResult:
        return SkillResult(0, "ok", (SandboxFile("chart.png", b"x"),))

    tools = {
        tool.name: tool
        for tool in skill_tools(load_skills(tmp_path), runner=runner)  # 不给 store
    }

    with pytest.raises(ParamError):
        asyncio.run(tools["run_skill"].ainvoke({"name": "bundle"}))
