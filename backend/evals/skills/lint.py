"""技能静态体检：``python -m evals.skills.lint``。

技能是**给模型看的文档**，坏了不会报错——只会让模型读到一半、或者照着一个不存在的
脚本名去调工具。所以这四项必须在 CI 里查：

1. front-matter 能解析、name 唯一且合法（名字会进路径，非法名等于目录穿越）；
2. 声明了 runtime 的，入口脚本存在且在技能目录内；
3. 正文里提到的本地文件（`xxx.py`、`template.csv`）确实存在；
4. 正文里引用的工具名，都是真的注册过的工具。

退出码非 0 表示体检失败，可以直接接进 CI。
"""

from __future__ import annotations

import sys
from dataclasses import dataclass
from pathlib import Path

from autoparts.agent.skills import load_skills

__all__ = ["KNOWN_TOOLS", "Problem", "lint"]

SKILLS_DIR = Path(__file__).resolve().parents[2] / "skills"

#: 技能正文里允许被引用的工具名。新增工具时这里要跟着加——漏加会被体检抓出来。
KNOWN_TOOLS: frozenset[str] = frozenset(
    {
        "part_query", "part_search", "part_page", "part_by_supplier", "part_create",
        "supplier_query", "supplier_get", "supplier_page", "supplier_create",
        "supplier_update_status",
        "inventory_get", "inventory_page", "inventory_check", "inventory_warning",
        "inventory_inbound", "inventory_outbound",
        "order_get", "order_page", "order_search_details", "order_statistics",
        "order_create", "order_update", "order_update_status",
        "render_chart", "generate_document", "generate_table_report", "write_todos",
        "ask_missing_fields", "remember", "read_memory", "web_search", "web_fetch",
        "list_skills", "read_skill", "read_skill_resource", "run_skill",
        "run_python", "analyze_with_subagent",
    }
)


@dataclass(frozen=True, slots=True)
class Problem:
    skill: str
    detail: str


def lint(directory: Path = SKILLS_DIR) -> list[Problem]:
    problems: list[Problem] = []
    skills = load_skills(directory)

    # 目录里有 SKILL.md 却没被加载出来 = 解析失败，这是最容易漏的一类
    for path in sorted(directory.glob("*/SKILL.md")):
        if not any(skill.home and skill.home == path.parent for skill in skills):
            problems.append(Problem(path.parent.name, "SKILL.md 解析失败，技能未加载"))

    for skill in skills:
        home = skill.home or directory
        if skill.home is not None:
            entry = (skill.runtime or {}).get("entry")
            if entry and not (home / str(entry)).is_file():
                problems.append(Problem(skill.name, f"runtime.entry 不存在：{entry}"))
            problems.extend(_check_references(skill.name, home, skill.body))
        problems.extend(_check_tools(skill.name, skill.body))
    return problems


def _check_references(name: str, home: Path, body: str) -> list[Problem]:
    """正文里写到的同目录文件名必须真的存在。"""
    problems: list[Problem] = []
    for token in _file_tokens(body):
        if not (home / token).exists():
            problems.append(Problem(name, f"正文引用的文件不存在：{token}"))
    return problems


def _file_tokens(body: str) -> list[str]:
    """从正文里抠出形如 `xxx.py` / `xxx.csv` 的反引号片段。"""
    import re

    tokens: list[str] = []
    for raw in re.findall(r"`([A-Za-z0-9_./-]+\.(?:py|csv|json|md|html|yaml))`", body):
        if "/" not in raw:  # 只查同目录引用，跨目录由绝对路径体检覆盖
            tokens.append(raw)
    return tokens


#: 只有这些前缀的标识符才当「工具名」检查。否则 `unit_price`、`credit_level`
#: 这类字段名会被误判——体检的误报比漏报更致命，人会直接把它关掉。
_TOOL_PREFIXES = (
    "part_", "supplier_", "inventory_", "order_", "render_", "generate_", "write_",
    "ask_", "remember", "read_", "web_", "list_", "run_", "analyze_",
)


def _check_tools(name: str, body: str) -> list[Problem]:
    import re

    problems: list[Problem] = []
    for token in re.findall(r"`([a-z][a-z0-9_]{3,40})`", body):
        if token in KNOWN_TOOLS:
            continue
        if not token.startswith(_TOOL_PREFIXES):
            continue
        problems.append(Problem(name, f"正文引用了未注册的工具：{token}"))
    return problems


def main() -> None:
    problems = lint()
    if not problems:
        print("技能体检通过")
        return
    for problem in problems:
        print(f"[{problem.skill}] {problem.detail}")
    sys.exit(1)


if __name__ == "__main__":
    main()
