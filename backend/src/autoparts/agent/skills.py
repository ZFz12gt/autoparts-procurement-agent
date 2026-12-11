"""Skills：按需加载的操作手册（渐进披露）。

问题：把「采购分析口径」「供应商准入步骤」这些长手册全塞进系统提示，每一轮都要为它们
付 token，而 90% 的提问用不到。

做法（渐进披露）：
- 系统提示里只放**索引**：技能名 + 一句话（什么时候该用）；
- 模型判断用得上，再调 ``load_skill`` 取正文——正文只在这一轮出现。

三条实现约束：
- 名字必须匹配 ``^[a-z0-9][a-z0-9_-]*$``：它会被拼进文件路径，宽松的写法等于目录穿越；
- 一份技能写坏了只跳过它并记日志，不能让整个进程起不来（技能是增强，不是依赖）；
- 未知名报错时**把可用名字列出来**：模型照着改一次就能过，不用猜。
"""

from __future__ import annotations

import fnmatch
import mimetypes
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml
from langchain_core.tools import BaseTool, tool

from ..shared.envelope import ToolResult, serialize
from ..shared.errors import BusinessError, ParamError
from ..shared.log import get_logger
from .artifacts import ArtifactStore
from .sandbox import SandboxFile

__all__ = [
    "FETCH_TOOL",
    "LIST_TOOL",
    "MAX_RESOURCE",
    "READ_TOOL",
    "RUN_TOOL",
    "Skill",
    "SkillResult",
    "SkillRun",
    "index_prompt",
    "load_skills",
    "skill_tools",
]

logger = get_logger(__name__)

#: 模型看到的工具名。四个工具对应「渐进披露」的四步：
#: 看目录 → 读正文 → 取资源 → （沙箱内）跑脚本。
LIST_TOOL = "list_skills"
READ_TOOL = "read_skill"
FETCH_TOOL = "read_skill_resource"
RUN_TOOL = "run_skill"

#: 资源文件上限：技能自带的样例数据不该把上下文吃光。
MAX_RESOURCE = 8000


@dataclass(frozen=True, slots=True)
class SkillRun:
    """一次技能执行。脚本**内容**而不是路径：执行器把它从 stdin 喂给容器里的 python。

    为什么脚本走 stdin：沙箱根文件系统只读，容器里没有那个 .py 文件，把源码灌进 stdin
    就不用为了「跑一个脚本」把代码写进容器——少一条路，就少一个「同步没做对」的故障模式。

    但**数据文件**没法走 stdin（脚本要按相对路径打开它），所以技能目录单独以只读方式
    挂到容器 ``/skill``：脚本用 ``open('/skill/template.csv')`` 读自己的资源，
    写不回去（根文件系统仍然只读，挂载也是 ``:ro``）。
    """

    script: str
    argv: tuple[str, ...] = ()
    #: 只有 front-matter 声明 ``runtime.network: true`` 的技能才会拿到 True
    network: bool = False
    #: 技能目录。给了就以**只读**方式挂到容器 ``/skill``，脚本能读自己的数据文件
    #: （``open('/skill/template.csv')``），但写不回去——根文件系统仍然只读。
    home: Path | None = None
    #: 产物文件名模式（如 ``*.png``）。非空时容器会多挂一个可写的 ``/output``，
    #: 执行完把匹配的文件收回来——不写进这里的话，产物随容器退出一起没了。
    artifacts: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class SkillResult:
    """一次技能执行的结果。

    为什么不是一个 ``(退出码, 输出)`` 二元组：产物是第三个东西，而它和输出的区别不是
    长度而是**去向**——输出给模型看，产物给用户下载。折成一个字符串就等于丢掉了
    「这是文件」这个事实，之后任何环节都再也拼不回来。
    """

    exit_code: int
    output: str
    #: 从 ``/output`` 收回来、且匹配 ``SkillRun.artifacts`` 的文件
    files: tuple[SandboxFile, ...] = ()

_NAME = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")

#: 正文长度上限：手册再长也不该一次吃掉半张上下文。
MAX_BODY = 4000


@dataclass(frozen=True, slots=True)
class Skill:
    name: str
    description: str
    body: str
    #: 技能目录（用来读资源文件）；单文件技能为空
    home: Path | None = None
    #: 目录下可读的资源（相对路径）
    resources: tuple[str, ...] = ()
    #: front-matter 里的 runtime 声明（run_skill 用）；没声明就不能跑
    runtime: dict[str, Any] | None = None

    def index_line(self) -> str:
        return f"- {self.name}：{self.description}（需要时用 {READ_TOOL} 取正文）"

    def summary(self) -> dict[str, Any]:
        declared = (self.runtime or {}).get("artifacts") or ()
        entry: dict[str, Any] = {
            "name": self.name,
            "description": self.description,
            "resources": list(self.resources),
            "runnable": self.runtime is not None,
        }
        if declared:
            # 让模型提前知道「跑这个能拿到文件」，否则它会只把输出转述给用户
            entry["artifacts"] = [str(item) for item in declared]
        return entry


def load_skills(directory: Path) -> tuple[Skill, ...]:
    """扫描目录里的 markdown。读不到目录返回空元组——技能是可选增强。"""
    if not directory.is_dir():
        logger.warning("skills 目录不存在，跳过：%s", directory)
        return ()

    skills: list[Skill] = []
    seen: set[str] = set()
    # 两种布局都支持：`<name>.md`（单文件）与 `<name>/SKILL.md`（带资源与脚本的目录）
    candidates = sorted(directory.glob("*.md")) + sorted(directory.glob("*/SKILL.md"))
    for path in candidates:
        skill = _parse(path)
        if skill is None:
            continue
        if skill.name in seen:
            logger.warning("技能名重复，忽略后出现的那个：%s", skill.name)
            continue
        seen.add(skill.name)
        skills.append(skill)
    return tuple(skills)


def _parse(path: Path) -> Skill | None:
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:  # 编码错、权限问题：跳过这一份，不要连累其它
        logger.error("技能读取失败：%s（%s）", path.name, exc)
        return None

    meta, body = _split_front_matter(text)
    if meta is None:
        logger.error("技能缺少 front-matter，跳过：%s", path.name)
        return None

    name = str(meta.get("name") or path.stem).strip()
    description = str(meta.get("description") or "").strip()
    if not _NAME.match(name):
        logger.error("技能名不合法，跳过：%s（name=%r）", path.name, name)
        return None
    if not description:
        logger.error("技能缺少 description，跳过：%s", path.name)
        return None
    if not body.strip():
        logger.error("技能正文为空，跳过：%s", path.name)
        return None

    home = path.parent if path.name == "SKILL.md" else None
    runtime = meta.get("runtime") if isinstance(meta.get("runtime"), dict) else None
    return Skill(
        name=name,
        description=description,
        body=body.strip()[:MAX_BODY],
        home=home,
        resources=_resources(home),
        runtime=runtime,
    )


def _resources(home: Path | None) -> tuple[str, ...]:
    """技能目录下的资源（排除 SKILL.md 自己）。只收一层，递归没必要也不安全。"""
    if home is None:
        return ()
    return tuple(
        sorted(
            item.name
            for item in home.iterdir()
            if item.is_file() and item.name != "SKILL.md" and not item.name.startswith(".")
        )
    )


def _split_front_matter(text: str) -> tuple[dict[str, Any] | None, str]:
    if not text.startswith("---"):
        return None, text
    parts = text.split("---", 2)
    if len(parts) < 3:
        return None, text
    try:
        meta = yaml.safe_load(parts[1])
    except yaml.YAMLError:
        return None, text
    if not isinstance(meta, dict):
        return None, text
    return meta, parts[2]


def index_prompt(skills: tuple[Skill, ...]) -> str:
    """系统提示里追加的那一段。只放名字和一句话，绝不放正文。"""
    if not skills:
        return ""
    lines = [
        "## 可用技能",
        "下面是需要时才加载的操作手册。先判断是否适用，用到再用 "
        f"{READ_TOOL} 取正文——不要凭印象复述步骤。",
        *[skill.index_line() for skill in skills],
    ]
    return "\n".join(lines)


def skill_tools(
    skills: tuple[Skill, ...],
    *,
    runner: Callable[[SkillRun], Awaitable[SkillResult]] | None = None,
    store: ArtifactStore | None = None,
) -> list[BaseTool]:
    """造技能工具。技能表在装配时固定，运行期不再读盘。

    ``runner`` 是沙箱执行入口（SkillRun → SkillResult）。没给就不注册 ``run_skill``：
    在宿主上直接跑技能脚本等于把 shell 交给模型，宁可少一个工具。
    ``store`` 给了才收技能产物；没给时产物直接丢弃，而不是假装成功。
    """
    catalogue = {skill.name: skill for skill in skills}

    @tool(LIST_TOOL)
    def list_skills() -> str:
        """列出可用的操作手册（名称、一句话说明、是否有资源/可运行脚本）。

        系统提示里已经有索引；只有在不确定有哪些技能、或要看某个技能有什么资源时才调用。
        """
        return serialize(
            ToolResult.success({"skills": [skill.summary() for skill in skills]})
        )

    @tool(READ_TOOL)
    def read_skill(name: str) -> str:
        """读一份操作手册的正文（例如采购统计口径、供应商准入步骤）。

        只在需要按固定步骤做事时调用；普通问答不要读。
        """
        skill = _need(catalogue, name)
        payload: dict[str, object] = {
            "name": skill.name,
            "description": skill.description,
            "body": skill.body,
        }
        if skill.resources:
            payload["resources"] = list(skill.resources)
        return serialize(ToolResult.success(payload))

    @tool(FETCH_TOOL)
    def read_skill_resource(name: str, path: str) -> str:
        """读技能目录下的一个资源文件（模板、样例数据、脚本源码）。

        先 read_skill 看有哪些资源，再读需要的那一个。
        """
        skill = _need(catalogue, name)
        if not skill.resources:
            raise ParamError(
                f"技能 {name} 没有资源文件",
                hint="直接读正文即可；资源只在多文件技能里才有",
            )
        cleaned = path.strip()
        if cleaned not in skill.resources:
            raise ParamError(
                f"技能 {name} 里没有 {cleaned}",
                hint=f"可读的资源：{'、'.join(skill.resources)}",
            )
        if skill.home is None:  # resources 非空时一定来自目录布局，这里只是兜底
            raise ParamError(f"技能 {name} 没有目录", hint="单文件技能没有资源可读")
        text = (skill.home / cleaned).read_text(encoding="utf-8")
        return serialize(
            ToolResult.success(
                {"name": name, "path": cleaned, "text": text[:MAX_RESOURCE]}
            )
        )

    tools: list[BaseTool] = [list_skills, read_skill, read_skill_resource]
    if runner is not None:
        tools.append(_run_tool(catalogue, runner, store))
    return tools


def _need(catalogue: dict[str, Skill], name: str) -> Skill:
    skill = catalogue.get(name.strip())
    if skill is None:
        available = "、".join(sorted(catalogue)) or "（当前没有可用技能）"
        raise ParamError(f"没有这个技能：{name}", hint=f"可用的技能有：{available}")
    return skill


def _run_tool(
    catalogue: dict[str, Skill],
    runner: Callable[[SkillRun], Awaitable[SkillResult]],
    store: ArtifactStore | None,
) -> BaseTool:
    """run_skill：只跑技能自己声明的入口，参数只能填值不能改命令。

    这条边界是刻意的：``run_skill(name, {"url": ...})`` 里模型能控制的只有值，
    解释器、入口文件、超时全部来自技能文件——否则它就退化成「任意命令执行」。
    """

    @tool(RUN_TOOL)
    async def run_skill(name: str, params: dict[str, str] | None = None) -> str:
        """在沙箱里运行技能声明的脚本（例如抓取网页、生成文件）。

        只有声明了 runtime 的技能能跑；参数名必须是技能里声明过的。
        输出会被截断，不要指望它返回大文件。
        """
        skill = _need(catalogue, name)
        runtime = skill.runtime
        if runtime is None:
            raise ParamError(
                f"技能 {name} 不可执行",
                hint="它没有声明 runtime；直接按正文步骤操作即可",
            )
        entry = str(runtime.get("entry") or "")
        if not entry:
            raise ParamError(f"技能 {name} 的 runtime 缺少 entry")

        declared = runtime.get("params") or {}
        provided = params or {}
        unknown = sorted(set(provided) - set(declared))
        if unknown:
            raise ParamError(
                f"技能 {name} 不接受参数：{'、'.join(unknown)}",
                hint=f"可用参数：{'、'.join(sorted(declared)) or '（无）'}",
            )
        missing = [
            key
            for key, spec in declared.items()
            if isinstance(spec, dict) and spec.get("required") and key not in provided
        ]
        if missing:
            raise ParamError(
                f"技能 {name} 缺少参数：{'、'.join(missing)}",
                hint="这些参数是技能声明的必填项",
            )

        home = skill.home
        if home is None:
            raise ParamError(f"技能 {name} 没有目录", hint="单文件技能不能执行")
        script_path = (home / entry).resolve()
        if home.resolve() not in script_path.parents:
            # runtime.entry 也是文件路径：写 ../ 就能读任意脚本，必须卡住
            raise ParamError(
                f"技能 {name} 的 entry 不在技能目录内",
                hint="entry 只能写技能目录里的相对路径",
            )
        if not script_path.is_file():
            raise ParamError(f"技能 {name} 缺少脚本 {entry}", hint="检查 runtime.entry")

        argv: list[str] = []
        for key in sorted(provided):
            argv.extend([f"--{key}", str(provided[key])])
        artifacts = tuple(str(item) for item in (runtime.get("artifacts") or ()))
        result = await runner(
            SkillRun(
                script=script_path.read_text(encoding="utf-8"),
                argv=tuple(argv),
                network=bool(runtime.get("network")),
                home=home,
                artifacts=artifacts,
            )
        )
        payload: dict[str, Any] = {
            "name": name,
            "ok": result.exit_code == 0,
            "exitCode": result.exit_code,
            "output": result.output[:MAX_RESOURCE],
        }
        kept = [item for item in result.files if _wanted(item.name, artifacts)]
        if kept:
            payload["artifacts"] = _store_all(store, name, kept)
        elif artifacts and result.exit_code == 0:
            # 声明了产物却什么都没收到：几乎总是脚本写错了路径（容器里唯一可写的是
            # /output）。不提醒的话，模型会以为文件已经给用户了。
            payload["warning"] = (
                f"声明了产物 {'、'.join(artifacts)}，但没收到任何文件；"
                "脚本要把产物写到 /output 目录"
            )
        outcome = ToolResult.success(payload) if result.exit_code == 0 else ToolResult.failure(
            BusinessError(
                f"技能 {name} 执行失败（退出码 {result.exit_code}）",
                hint="看 output 里的报错；参数格式不对是最常见原因",
            )
        )
        return serialize(outcome)

    return run_skill


def _wanted(filename: str, patterns: tuple[str, ...]) -> bool:
    """按声明的模式挑产物。全收会把脚本顺手写的中间文件也塞进用户下载列表。"""
    return any(fnmatch.fnmatch(filename, pattern) for pattern in patterns)


def _store_all(
    store: ArtifactStore | None, skill: str, files: list[SandboxFile]
) -> list[dict[str, object]]:
    """存进产物库。没配 store 时抛错——静默丢弃等于骗模型「文件给你了」。"""
    if store is None:
        raise ParamError(
            f"技能 {skill} 有产物，但服务端没有配置产物存储",
            hint="告诉用户产物不可用；不要声称文件已经提供",
        )
    items: list[dict[str, object]] = []
    for item in files:
        media_type = mimetypes.guess_type(item.name)[0] or "application/octet-stream"
        items.append(store.put(item.name, media_type, item.content).to_payload())
    return items
