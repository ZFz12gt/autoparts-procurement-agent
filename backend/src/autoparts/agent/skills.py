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

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml
from langchain_core.tools import BaseTool, tool

from ..shared.errors import ParamError
from ..shared.log import get_logger

__all__ = [
    "SKILL_TOOL",
    "Skill",
    "build_skill_tool",
    "index_prompt",
    "load_skills",
]

logger = get_logger(__name__)

#: 模型看到的工具名。
SKILL_TOOL = "load_skill"

_NAME = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")

#: 正文长度上限：手册再长也不该一次吃掉半张上下文。
MAX_BODY = 4000


@dataclass(frozen=True, slots=True)
class Skill:
    name: str
    description: str
    body: str

    def index_line(self) -> str:
        return f"- {self.name}：{self.description}（需要时用 {SKILL_TOOL} 加载正文）"


def load_skills(directory: Path) -> tuple[Skill, ...]:
    """扫描目录里的 markdown。读不到目录返回空元组——技能是可选增强。"""
    if not directory.is_dir():
        logger.warning("skills 目录不存在，跳过：%s", directory)
        return ()

    skills: list[Skill] = []
    seen: set[str] = set()
    for path in sorted(directory.glob("*.md")):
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

    return Skill(name=name, description=description, body=body.strip()[:MAX_BODY])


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
        f"{SKILL_TOOL} 取正文——不要凭印象复述步骤。",
        *[skill.index_line() for skill in skills],
    ]
    return "\n".join(lines)


def build_skill_tool(skills: tuple[Skill, ...]) -> BaseTool:
    """造 load_skill 工具。技能表在装配时固定，运行期不再读盘。"""
    catalogue = {skill.name: skill for skill in skills}

    @tool(SKILL_TOOL)
    def load_skill(name: str) -> str:
        """加载一份操作手册的正文（例如采购分析的统计口径、供应商准入步骤）。

        只在需要按固定步骤做事时调用；普通问答不要加载。
        """
        skill = catalogue.get(name)
        if skill is None:
            available = "、".join(sorted(catalogue)) or "（当前没有可用技能）"
            raise ParamError(
                f"没有这个技能：{name}",
                hint=f"可用的技能有：{available}",
            )
        return skill.body

    return load_skill
