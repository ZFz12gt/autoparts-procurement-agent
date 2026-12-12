"""Skills：解析、索引、按需加载。

重点在三个「不许」：名字不许乱（防目录穿越）、坏文件不许连累别的技能、
正文不许出现在索引里（否则渐进披露就白做了）。
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest
from langchain_core.messages import SystemMessage

from autoparts.agent.artifacts import InMemoryArtifactStore
from autoparts.agent.sandbox import SandboxFile
from autoparts.agent.skills import (
    CATALOG_LIMIT,
    DOCUMENT_LIMIT,
    READ_TOOL,
    SKILLS_SLOT,
    SkillCatalogMiddleware,
    SkillLibrary,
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


def test_oversized_body_is_skipped_not_truncated(tmp_path: Path) -> None:
    """超限要报不要截：按半份手册办事比没有手册更危险。"""
    write(
        tmp_path,
        "long.md",
        "---\nname: long\ndescription: 长\n---\n" + "字" * (DOCUMENT_LIMIT + 500),
    )

    assert load_skills(tmp_path) == ()


def test_one_broken_file_does_not_block_the_others(tmp_path: Path) -> None:
    write(tmp_path, "good.md", skill_md(name="good"))
    write(tmp_path, "bad.md", "没有 front-matter")

    assert [skill.name for skill in load_skills(tmp_path)] == ["good"]


def test_nested_layout_is_loaded(tmp_path: Path) -> None:
    """按品类分子目录是常见的组织方式：只认一层等于把一个目录结构问题变成代码问题。"""
    home = tmp_path / "procurement" / "price-check"
    home.mkdir(parents=True)
    (home / "SKILL.md").write_text(skill_md(name="price-check"), encoding="utf-8")
    (home / "template.csv").write_text("型号,数量\n", encoding="utf-8")

    (skill,) = load_skills(tmp_path)

    assert skill.name == "price-check"
    assert skill.resources == ("template.csv",)


def test_markdown_beside_skill_md_is_a_resource(tmp_path: Path) -> None:
    """技能目录里的参考文档不是技能，否则一个目录会变成两个条目。"""
    home = tmp_path / "bundle"
    home.mkdir()
    (home / "SKILL.md").write_text(skill_md(name="bundle"), encoding="utf-8")
    (home / "notes.md").write_text("参考：型号清单", encoding="utf-8")

    (skill,) = load_skills(tmp_path)

    assert skill.resources == ("notes.md",)


def test_hidden_directories_are_skipped(tmp_path: Path) -> None:
    hidden = tmp_path / ".cache"
    hidden.mkdir()
    (hidden / "stray.md").write_text(skill_md(name="stray"), encoding="utf-8")

    assert load_skills(tmp_path) == ()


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

    assert "正文内容" in tools["read_skill"].invoke({"skill_id": "demo"})


def test_read_skill_accepts_the_prefixed_id(tmp_path: Path) -> None:
    """``list_skills`` 返回 ``builtin/demo``，模型原样传回来也必须能用。"""
    write(tmp_path, "demo.md", skill_md())
    tools = tools_of(load_skills(tmp_path))

    payload = json.loads(tools["read_skill"].invoke({"skill_id": "builtin/demo"}))["data"]

    assert payload["skill_id"] == "builtin/demo"
    assert "正文内容" in payload["content"]


def test_read_skill_returns_content_hash_and_execution_path(tmp_path: Path) -> None:
    """与参考实现同字段：sha256 给前端做缓存，execution_path 告诉模型脚本挂在哪。"""
    write(tmp_path, "demo.md", skill_md())
    tools = tools_of(load_skills(tmp_path))

    payload = json.loads(tools["read_skill"].invoke({"skill_id": "demo"}))["data"]

    assert payload["complete"] is True
    assert len(payload["sha256"]) == 64
    assert payload["execution_path"] == "/skill"


def test_unknown_skill_lists_the_available_ones(tmp_path: Path) -> None:
    """报错要能让模型改一次就过：把可用名字给它。"""
    write(tmp_path, "demo.md", skill_md())
    tool = tools_of(load_skills(tmp_path))["read_skill"]

    with pytest.raises(ParamError) as excinfo:
        tool.invoke({"skill_id": "nope"})

    assert "demo" in str(excinfo.value.to_dict()["hint"])


def test_unknown_skill_with_no_skills_at_all(tmp_path: Path) -> None:
    tool = tools_of(())["read_skill"]

    with pytest.raises(ParamError) as excinfo:
        tool.invoke({"skill_id": "anything"})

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
        {"skill_id": "bundle", "path": "template.csv"}
    )


def test_read_resource_rejects_paths_outside_the_skill(tmp_path: Path) -> None:
    """资源名必须是白名单里的一个：否则 ../ 又能读到任意文件。"""
    write_bundle(tmp_path)
    tools = tools_of(load_skills(tmp_path))

    with pytest.raises(ParamError) as excinfo:
        tools["read_skill_resource"].invoke({"skill_id": "bundle", "path": "../../etc/passwd"})

    assert "template.csv" in str(excinfo.value.to_dict()["hint"])


# ---------------------------------------------------------------- 渐进披露分页


def write_many(root: Path, count: int) -> None:
    for index in range(count):
        write(root, f"skill-{index:02d}.md", skill_md(f"skill-{index:02d}", f"第 {index} 份"))


def test_list_skills_pages_with_next_offset(tmp_path: Path) -> None:
    write_many(tmp_path, 5)
    tools = tools_of(load_skills(tmp_path))

    first = json.loads(tools["list_skills"].invoke({"limit": 2}))
    page = first["data"]
    assert [item["name"] for item in page["skills"]] == ["skill-00", "skill-01"]
    assert page["total"] == 5
    assert page["next_offset"] == 2

    last = json.loads(tools["list_skills"].invoke({"offset": 4, "limit": 2}))
    assert [item["name"] for item in last["data"]["skills"]] == ["skill-04"]
    assert last["data"]["next_offset"] is None


def test_list_skills_filters_by_query(tmp_path: Path) -> None:
    write_many(tmp_path, 3)
    write(tmp_path, "special.md", skill_md("special", "供应商准入手册"))
    tools = tools_of(load_skills(tmp_path))

    page = json.loads(tools["list_skills"].invoke({"query": "准入"}))["data"]

    assert [item["name"] for item in page["skills"]] == ["special"]
    assert page["total"] == 1


def test_list_skills_rejects_bad_pagination(tmp_path: Path) -> None:
    write_many(tmp_path, 2)
    tools = tools_of(load_skills(tmp_path))

    with pytest.raises(ParamError):
        tools["list_skills"].invoke({"offset": -1})
    with pytest.raises(ParamError):
        tools["list_skills"].invoke({"limit": 0})
    with pytest.raises(ParamError):
        tools["list_skills"].invoke({"query": "字" * 201})


def test_read_resource_pages_large_files(tmp_path: Path) -> None:
    write_bundle(tmp_path)
    (tmp_path / "bundle" / "long.txt").write_text("甲乙丙丁戊己庚辛" * 4, encoding="utf-8")
    tools = tools_of(load_skills(tmp_path))

    first = json.loads(
        tools["read_skill_resource"].invoke(
            {"skill_id": "bundle", "path": "long.txt", "max_chars": 10}
        )
    )["data"]
    assert first["content"] == "甲乙丙丁戊己庚辛甲乙"
    assert first["total_chars"] == 32
    assert first["complete"] is False
    assert first["next_offset"] == 10

    rest = json.loads(
        tools["read_skill_resource"].invoke(
            {
                "skill_id": "bundle",
                "path": "long.txt",
                "offset": first["next_offset"],
                "max_chars": 100,
            }
        )
    )["data"]
    assert rest["complete"] is True
    assert rest["next_offset"] is None


def test_read_resource_rejects_offset_beyond_the_file(tmp_path: Path) -> None:
    write_bundle(tmp_path)
    tools = tools_of(load_skills(tmp_path))

    with pytest.raises(ParamError) as excinfo:
        tools["read_skill_resource"].invoke(
            {"skill_id": "bundle", "path": "template.csv", "offset": 99}
        )

    assert "next_offset" in str(excinfo.value.to_dict()["hint"])


def test_read_resource_rejects_bad_range(tmp_path: Path) -> None:
    write_bundle(tmp_path)
    tools = tools_of(load_skills(tmp_path))

    with pytest.raises(ParamError):
        tools["read_skill_resource"].invoke(
            {"skill_id": "bundle", "path": "template.csv", "max_chars": 0}
        )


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
        asyncio.run(tools["run_skill"].ainvoke({"skill_id": "bundle"}))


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
        asyncio.run(
            tools["run_skill"].ainvoke({"skill_id": "bundle", "params": {"url": "https://x"}})
        )
    )

    assert payload["data"]["output"] == "抓完了"
    assert payload["data"]["truncated"] is False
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
    asyncio.run(tools["run_skill"].ainvoke({"skill_id": "bundle"}))

    assert seen[0].network is True


def test_run_skill_refuses_an_entry_outside_the_skill_directory(tmp_path: Path) -> None:
    """entry 也是路径：写 ../ 就能让容器跑别的脚本。"""
    write_bundle(tmp_path, runtime="runtime:\n  entry: ../run.py\n")

    async def runner(_run: SkillRun) -> SkillResult:
        return SkillResult(0, "不该跑到这里")

    tools = {tool.name: tool for tool in skill_tools(load_skills(tmp_path), runner=runner)}

    with pytest.raises(ParamError):
        asyncio.run(tools["run_skill"].ainvoke({"skill_id": "bundle"}))


def test_run_skill_reports_a_missing_script(tmp_path: Path) -> None:
    write_bundle(tmp_path, runtime="runtime:\n  entry: nope.py\n")

    async def runner(_run: SkillRun) -> SkillResult:
        return SkillResult(0, "x")

    tools = {tool.name: tool for tool in skill_tools(load_skills(tmp_path), runner=runner)}

    with pytest.raises(ParamError):
        asyncio.run(tools["run_skill"].ainvoke({"skill_id": "bundle"}))


def test_run_skill_validates_params(tmp_path: Path) -> None:
    write_bundle(
        tmp_path,
        runtime=("runtime:\n  entry: run.py\n  params:\n    url: {required: true}\n"),
    )

    async def runner(_run: SkillRun) -> SkillResult:
        return SkillResult(0, "ok")

    tools = {tool.name: tool for tool in skill_tools(load_skills(tmp_path), runner=runner)}

    with pytest.raises(ParamError):
        asyncio.run(tools["run_skill"].ainvoke({"skill_id": "bundle", "params": {}}))
    with pytest.raises(ParamError):
        asyncio.run(
            tools["run_skill"].ainvoke({"skill_id": "bundle", "params": {"url": "x", "evil": "y"}})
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
        tool.name: tool for tool in skill_tools(load_skills(tmp_path), runner=runner, store=store)
    }
    payload = json.loads(asyncio.run(tools["run_skill"].ainvoke({"skill_id": "bundle"})))

    # 执行器要知道该收集产物，否则 /output 根本不会挂上去
    assert seen[0].artifacts == ("*.png",)
    # 只收声明过的模式：脚本顺手写的中间文件不该出现在用户的下载列表里
    stored = payload["data"]["artifacts"]
    assert [item["filename"] for item in stored] == ["chart.png"]
    assert store.get(stored[0]["id"]).content == b"\x89PNG"


def test_run_skill_warns_when_declared_artifacts_are_missing(tmp_path: Path) -> None:
    """写了 artifacts 却什么都没产出：几乎总是脚本把文件写到了 /output 之外。"""
    write_bundle(tmp_path, runtime="runtime:\n  entry: run.py\n  artifacts:\n    - '*.png'\n")

    async def runner(_run: SkillRun) -> SkillResult:
        return SkillResult(0, "ok")

    tools = {
        tool.name: tool
        for tool in skill_tools(load_skills(tmp_path), runner=runner, store=InMemoryArtifactStore())
    }
    payload = json.loads(asyncio.run(tools["run_skill"].ainvoke({"skill_id": "bundle"})))

    assert "artifacts" not in payload["data"]
    assert "/output" in payload["data"]["warning"]


def test_run_skill_refuses_to_drop_artifacts_silently(tmp_path: Path) -> None:
    """没配产物存储就报错：静默丢弃等于骗模型「文件已经给用户了」。"""
    write_bundle(tmp_path, runtime="runtime:\n  entry: run.py\n  artifacts:\n    - '*.png'\n")

    async def runner(_run: SkillRun) -> SkillResult:
        return SkillResult(0, "ok", (SandboxFile("chart.png", b"x"),))

    tools = {
        tool.name: tool
        for tool in skill_tools(load_skills(tmp_path), runner=runner)  # 不给 store
    }

    with pytest.raises(ParamError):
        asyncio.run(tools["run_skill"].ainvoke({"skill_id": "bundle"}))


# ---------------------------------------------------------------- 资源与索引边界


def test_resources_skip_binaries_and_secrets(tmp_path: Path) -> None:
    """资源列表会直接展给模型：二进制读完是「系统错误」，凭证读完是泄漏。"""
    write_bundle(tmp_path)
    home = tmp_path / "bundle"
    (home / "chart.png").write_bytes(b"\x89PNG\r\n\x1a\n")
    (home / "credentials.json").write_text('{"token": "x"}', encoding="utf-8")
    (home / "secrets.json").write_text('{"token": "x"}', encoding="utf-8")
    (home / ".env").write_text("KEY=x", encoding="utf-8")

    (skill,) = load_skills(tmp_path)

    assert skill.resources == ("run.py", "template.csv")


def test_index_caps_its_size_and_points_at_list_skills(tmp_path: Path) -> None:
    """技能多了以后索引本身也会变成预算黑洞：超了要提示去搜索，而不是硬塞。"""
    for index in range(80):
        write(
            tmp_path,
            f"skill-{index:02d}.md",
            f"---\nname: skill-{index:02d}\ndescription: {'长描述' * 20}\n---\n\n正文\n",
        )

    prompt = index_prompt(load_skills(tmp_path))

    assert len(prompt) <= CATALOG_LIMIT + 200
    assert "list_skills" in prompt
    assert "/80 项" in prompt


def test_index_is_complete_when_it_fits(tmp_path: Path) -> None:
    """没超限时不该出现「显示 x/y 项」的尾巴，否则模型以为还得去翻页。"""
    write_bundle(tmp_path)

    prompt = index_prompt(load_skills(tmp_path))

    assert "builtin/bundle" in prompt
    assert "目录显示" not in prompt


# ---------------------------------------------------------------- runtime 契约


def test_declared_interpreter_and_timeout_reach_the_runner(tmp_path: Path) -> None:
    """解释器与超时都来自技能文件：抓网页和算账不是同一个量级，模型改不了。"""
    write_bundle(
        tmp_path,
        runtime="runtime:\n  entry: run.py\n  interpreter: python3\n  timeout: 45\n",
    )
    seen: list[SkillRun] = []

    async def runner(run: SkillRun) -> SkillResult:
        seen.append(run)
        return SkillResult(0, "ok")

    tools = {tool.name: tool for tool in skill_tools(load_skills(tmp_path), runner=runner)}
    asyncio.run(tools["run_skill"].ainvoke({"skill_id": "bundle"}))

    assert seen[0].interpreter == "python3"
    assert seen[0].timeout == 45.0


def test_invalid_runtime_only_disables_execution(tmp_path: Path) -> None:
    """写坏了只让这份技能不可执行：正文仍然可读，不连累进程（但要记 ERROR）。"""
    write_bundle(tmp_path, runtime="runtime:\n  entry: run.py\n  timeout: 99999\n")

    (skill,) = load_skills(tmp_path)

    assert skill.runtime is None
    assert "按步骤做" in skill.body


def test_params_are_typed_and_defaulted(tmp_path: Path) -> None:
    """参数类型与默认值来自技能声明：模型只给值，不给形状。"""
    write_bundle(
        tmp_path,
        runtime=(
            "runtime:\n  entry: run.py\n  params:\n"
            "    url: {type: string, required: true}\n"
            "    limit: {type: integer, default: 10}\n"
            "    verbose: {type: boolean, default: false}\n"
        ),
    )
    seen: list[SkillRun] = []

    async def runner(run: SkillRun) -> SkillResult:
        seen.append(run)
        return SkillResult(0, "ok")

    tools = {tool.name: tool for tool in skill_tools(load_skills(tmp_path), runner=runner)}
    asyncio.run(tools["run_skill"].ainvoke({"skill_id": "bundle", "params": {"url": "https://x"}}))
    assert seen[0].argv == ("--url", "https://x", "--limit", "10")

    asyncio.run(
        tools["run_skill"].ainvoke(
            {"skill_id": "bundle", "params": {"url": "https://x", "verbose": True}}
        )
    )
    assert seen[1].argv[-1] == "--verbose"  # 布尔为真才是开关，为假干脆不出现


def test_wrong_param_type_is_rejected(tmp_path: Path) -> None:
    write_bundle(
        tmp_path,
        runtime=("runtime:\n  entry: run.py\n  params:\n    limit: {type: integer}\n"),
    )

    async def runner(_run: SkillRun) -> SkillResult:
        return SkillResult(0, "ok")

    tools = {tool.name: tool for tool in skill_tools(load_skills(tmp_path), runner=runner)}

    with pytest.raises(ParamError):
        asyncio.run(
            tools["run_skill"].ainvoke({"skill_id": "bundle", "params": {"limit": "10 条"}})
        )


def test_string_param_must_be_a_string(tmp_path: Path) -> None:
    write_bundle(
        tmp_path, runtime="runtime:\n  entry: run.py\n  params:\n    url: {required: true}\n"
    )

    async def runner(_run: SkillRun) -> SkillResult:
        return SkillResult(0, "ok")

    tools = {tool.name: tool for tool in skill_tools(load_skills(tmp_path), runner=runner)}

    # 值类型不对就报错，而不是 str() 一下塞进命令行
    with pytest.raises(ParamError):
        asyncio.run(
            tools["run_skill"].ainvoke({"skill_id": "bundle", "params": {"url": ["https://x"]}})
        )


# ---------------------------------------------------------------- 资源边界


def test_resource_in_a_subdirectory_is_readable(tmp_path: Path) -> None:
    """资源可以放在子目录里：一层 iterdir 会把「模板/样例分目录」逼成「平铺在一起」。"""
    write_bundle(tmp_path)
    templates = tmp_path / "bundle" / "templates"
    templates.mkdir()
    (templates / "quote.csv").write_text("型号,单价\n", encoding="utf-8")

    (skill,) = load_skills(tmp_path)
    tools = tools_of(load_skills(tmp_path))

    assert "templates/quote.csv" in skill.resources
    payload = json.loads(
        tools["read_skill_resource"].invoke(
            {"skill_id": "bundle", "path": "templates/quote.csv"}
        )
    )
    assert "单价" in payload["data"]["content"]


def test_resource_over_the_size_limit_is_rejected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """资源是给模型看的样例，不是数据仓库：超限报错，不要闷头读进来。"""
    import autoparts.agent.skills as module

    write_bundle(tmp_path)
    monkeypatch.setattr(module, "RESOURCE_LIMIT", 4)
    tools = tools_of(load_skills(tmp_path))

    with pytest.raises(ParamError):
        tools["read_skill_resource"].invoke({"skill_id": "bundle", "path": "template.csv"})


def test_symlinked_resource_is_not_listed(tmp_path: Path) -> None:
    """符号链接指到技能目录外就等于绕过了整份资源白名单。"""
    write_bundle(tmp_path)
    outside = tmp_path / "outside.csv"
    outside.write_text("不该被读到\n", encoding="utf-8")
    try:
        (tmp_path / "bundle" / "link.csv").symlink_to(outside)
    except (OSError, NotImplementedError):  # Windows 上需要额外权限
        pytest.skip("这个环境建不了符号链接")

    (skill,) = load_skills(tmp_path)

    assert "link.csv" not in skill.resources


# ---------------------------------------------------------------- 热更新与注入


class FakeRequest:
    """够用的 ModelRequest 替身：只需要 system_message 和 override。"""

    def __init__(self, system_message: SystemMessage | None = None) -> None:
        self.system_message = system_message

    def override(self, *, system_message: SystemMessage | None = None) -> FakeRequest:
        return FakeRequest(system_message)


def render(middleware: SkillCatalogMiddleware, system: str) -> str:
    """跑一次 wrap_model_call，返回模型实际看到的系统提示。"""
    seen: dict[str, FakeRequest] = {}

    def handler(request: FakeRequest) -> str:
        seen["request"] = request
        return "answer"

    middleware.wrap_model_call(FakeRequest(SystemMessage(content=system)), handler)
    message = seen["request"].system_message
    assert message is not None
    assert isinstance(message.content, str)
    return message.content


def test_middleware_fills_the_skills_slot(tmp_path: Path) -> None:
    write(tmp_path, "demo.md", skill_md(name="demo"))

    text = render(SkillCatalogMiddleware(SkillLibrary(tmp_path)), f"你是助手\n{SKILLS_SLOT}\n")

    assert "builtin/demo" in text
    assert SKILLS_SLOT not in text
    assert "正文内容" not in text  # 塞进提示词的仍然只有索引


def test_middleware_leaves_prompts_without_the_slot_alone(tmp_path: Path) -> None:
    write(tmp_path, "demo.md", skill_md())

    assert render(SkillCatalogMiddleware(SkillLibrary(tmp_path)), "你是助手") == "你是助手"


def test_library_sees_a_skill_added_later(tmp_path: Path) -> None:
    """技能是运行期资产：加一份手册不该需要重启进程。"""
    library = SkillLibrary(tmp_path)
    assert "builtin/late" not in index_prompt(library())

    write(tmp_path, "late.md", skill_md(name="late"))

    assert "builtin/late" in index_prompt(library())


def test_tools_share_the_library_so_new_skills_are_reachable(tmp_path: Path) -> None:
    """索引与工具目录必须共用一份 provider：否则新技能只出现在索引里，读不到。"""
    library = SkillLibrary(tmp_path)
    tools = {tool.name: tool for tool in skill_tools(library)}

    write(tmp_path, "late.md", skill_md(name="late"))

    payload = json.loads(tools["read_skill"].invoke({"skill_id": "builtin/late"}))
    assert "正文内容" in payload["data"]["content"]
