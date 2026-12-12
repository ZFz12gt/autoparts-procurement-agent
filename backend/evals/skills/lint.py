"""技能静态体检：``python -m evals.skills.lint [--json]``。

技能是**给模型看的文档**，坏了不会报错——只会让模型读到一半、或者照着一个不存在的
脚本名去调工具。检查项（与参考实现一致，另加一项工具名核对）：

1. front-matter 必填字段（name/description）齐全，name 不重复；
2. ``runtime`` 块可解析，声明的 entry 真实存在且位于技能目录内、不是符号链接；
3. 声明的参数脚本真的认识（只声明不实现 = 模型传了也不生效）；
4. 正文代码片段里引用的本地文件（``xxx.py``、``template.csv``）在该技能目录内存在；
5. 正文写的绝对路径 ``/skill/<...>`` 能落到真实文件（改目录时会静默失效的那类坏引用）；
6. 正文引用的工具名都是真的注册过的工具（本项参考实现没有，属于本项目的加码）。

用法::

    cd backend && uv run python -m evals.skills.lint          # 人读
    cd backend && uv run python -m evals.skills.lint --json   # 机器可读

退出码 1 表示有问题，可以直接接进 CI。
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path, PurePosixPath
from typing import Any

import yaml

from autoparts.agent.skills import runtime_spec

__all__ = [
    "KNOWN_TOOLS",
    "SKILLS_DIR",
    "code_only",
    "lint_skill",
    "main",
    "report",
    "skill_docs",
]

SKILLS_DIR = Path(__file__).resolve().parents[2] / "skills"

#: 正文里允许被引用的工具名。新增工具时这里要跟着加——漏加会被体检抓出来。
KNOWN_TOOLS: frozenset[str] = frozenset(
    {
        "part_query",
        "part_search",
        "part_page",
        "part_by_supplier",
        "part_create",
        "supplier_query",
        "supplier_get",
        "supplier_page",
        "supplier_create",
        "supplier_update_status",
        "inventory_get",
        "inventory_page",
        "inventory_check",
        "inventory_warning",
        "inventory_inbound",
        "inventory_outbound",
        "order_get",
        "order_page",
        "order_search_details",
        "order_statistics",
        "order_create",
        "order_update",
        "order_update_status",
        "render_chart",
        "generate_document",
        "generate_table_report",
        "write_todos",
        "ask_missing_fields",
        "remember",
        "read_memory",
        "web_search",
        "web_fetch",
        "list_skills",
        "read_skill",
        "read_skill_resource",
        "run_skill",
        "run_python",
        "analyze_with_subagent",
    }
)

#: 正文代码片段里像「文件名」的东西。叙述里出现的 robots.txt 之类不该被当引用。
FILE_REF = re.compile(r"[A-Za-z0-9_./-]+\.(?:py|md|txt|json|csv|ya?ml|sh)")
#: 沙箱里的技能路径（本项目把技能目录挂到 /skill）。
SKILL_PATH_REF = re.compile(r"/skill/([A-Za-z0-9_./-]+)")
FENCE = re.compile(r"```.*?```", re.S)
SPAN = re.compile(r"`[^`\n]+`")
#: 容器里这些前缀是别的目录（产物、工作区、临时目录），不是技能资源。
SYSTEM_PREFIXES = ("/output/", "/workspace/", "/tmp/", "/skills/", "/skill/")  # noqa: S108

#: 只有这些前缀的标识符才当「工具名」检查。否则 `unit_price`、`credit_level`
#: 这类字段名会被误判——体检的误报比漏报更致命，人会直接把它关掉。
_TOOL_PREFIXES = (
    "part_",
    "supplier_",
    "inventory_",
    "order_",
    "render_",
    "generate_",
    "write_",
    "ask_",
    "remember",
    "read_",
    "web_",
    "list_",
    "run_",
    "analyze_",
)


def code_only(body: str) -> str:
    """只看代码片段：正文叙述里的 robots.txt 之类不是文件引用。"""
    return "\n".join(FENCE.findall(body) + SPAN.findall(body))


def skill_docs(root: Path) -> list[Path]:
    """按与运行时**同一套规则**找技能文档。

    规则对不上，体检就会报一堆运行时根本不会加载的文件（或者反过来漏掉），
    那种报告没人会看：隐藏目录跳过，技能目录里的参考文档当资源不当技能。
    """
    docs: list[Path] = []
    for path in sorted(root.rglob("*.md")):
        relative = path.relative_to(root)
        if any(part.startswith(".") for part in relative.parts):
            continue
        if path.name != "SKILL.md" and (path.parent / "SKILL.md").exists():
            continue
        docs.append(path)
    return docs


def _split(doc: Path) -> tuple[dict[str, Any], str]:
    """拆成（front-matter, 正文）。解析坏了返回空元数据，由体检报「缺字段」。"""
    raw = doc.read_text(encoding="utf-8", errors="replace")
    header, sep, body = raw.partition("\n---\n")
    if not sep or not header.startswith("---"):
        return {}, raw
    try:
        meta = yaml.safe_load(header[3:])
    except yaml.YAMLError:
        return {}, body
    return (meta if isinstance(meta, dict) else {}), body


def _name(doc: Path, meta: dict[str, Any]) -> str:
    declared = str(meta.get("name") or "").strip()
    if declared:
        return declared
    return doc.parent.name if doc.name == "SKILL.md" else doc.stem


def lint_skill(root: Path, doc: Path) -> list[str]:
    """返回该 skill 的问题列表；空列表表示通过。"""
    meta, body = _split(doc)
    problems: list[str] = []

    if not str(meta.get("name") or "").strip():
        problems.append("frontmatter 缺少 name")
    if not str(meta.get("description") or "").strip():
        problems.append("frontmatter 缺少 description")

    spec = None
    try:
        spec = runtime_spec(meta.get("runtime"))
    except ValueError as exc:
        problems.append(f"runtime 声明非法: {exc}")
    if spec is not None:
        problems.extend(_check_entry(doc, spec))

    problems.extend(_check_file_refs(root, doc, body))
    problems.extend(_check_skill_paths(root, doc, body))
    problems.extend(_check_tools(body))
    return problems


def _check_entry(doc: Path, spec: dict[str, Any]) -> list[str]:
    """入口脚本必须存在、是普通文件，而且真的认那些参数。"""
    entry = str(spec["entry"])
    target = doc.parent / entry
    if not target.is_file() or target.is_symlink():
        return [f"runtime.entry 不存在或不是普通文件: {entry}"]
    source = target.read_text(encoding="utf-8", errors="replace")
    problems: list[str] = []
    for name in spec["params"]:
        flag = "--" + str(name).replace("_", "-")
        if flag in source:
            continue
        # 也认 args.get("param") 这类手写解析器的写法，否则会把好脚本报成错的
        if re.search(rf"[\"']{re.escape(str(name))}[\"']", source):
            continue
        problems.append(f"参数 {name} 声明了但脚本没有 {flag}")
    return problems


def _check_file_refs(root: Path, doc: Path, body: str) -> list[str]:
    """代码片段里写到的同目录文件名必须真的存在。"""
    problems: list[str] = []
    for ref in sorted(set(FILE_REF.findall(code_only(body)))):
        if ref.startswith(SYSTEM_PREFIXES):
            continue
        candidates = [doc.parent / ref, doc.parent / PurePosixPath(ref).name, root / ref]
        if not any(item.is_file() for item in candidates):
            problems.append(f"正文引用了不存在的文件: {ref}")
    return problems


def _check_skill_paths(root: Path, doc: Path, body: str) -> list[str]:
    """正文里的 ``/skill/<...>`` 要能落到真实文件。"""
    problems: list[str] = []
    for ref in sorted(set(SKILL_PATH_REF.findall(body))):
        if any(token in ref for token in ("<", "...", "*")):
            continue  # 占位写法不是真引用
        if (doc.parent / ref).exists() or (root / ref).exists():
            continue
        problems.append(f"正文引用了不存在的沙箱路径: /skill/{ref}")
    return problems


def _check_tools(body: str) -> list[str]:
    """正文引用的工具名必须是注册过的；否则模型会去调一个不存在的工具。"""
    problems: list[str] = []
    for token in sorted(set(re.findall(r"`([a-z][a-z0-9_]{3,40})`", body))):
        if token in KNOWN_TOOLS or not token.startswith(_TOOL_PREFIXES):
            continue
        problems.append(f"正文引用了未注册的工具：{token}")
    return problems


def report(root: Path = SKILLS_DIR) -> dict[str, Any]:
    """逐个技能体检，汇总成一份可打印/可序列化的报告。

    key 用相对路径（``builtin/<rel>``）：报告是给人照着修的，先说清是哪个文件。
    """
    entries: dict[str, Any] = {}
    for doc in skill_docs(root):
        key = "builtin/" + doc.relative_to(root).as_posix()
        meta, _ = _split(doc)
        problems = lint_skill(root, doc)
        runnable = False
        try:
            runnable = runtime_spec(meta.get("runtime")) is not None
        except ValueError:
            runnable = False  # 非法声明已经记进 problems，这里只影响标签
        entries[key] = {
            "name": _name(doc, meta),
            "runnable": runnable,
            "problems": problems,
        }

    # name 重复：运行时按名字取技能，重名等于后一份永远读不到
    by_name: dict[str, list[str]] = {}
    for key, item in entries.items():
        by_name.setdefault(item["name"], []).append(key)
    for name, keys in by_name.items():
        if len(keys) > 1:
            for key in keys:
                entries[key]["problems"].insert(0, f"name 重复: {name}")

    failed = {key: item for key, item in entries.items() if item["problems"]}
    return {
        "total": len(entries),
        "runnable": sum(1 for item in entries.values() if item["runnable"]),
        "failed": failed,
        "skills": entries,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="技能目录自检")
    parser.add_argument("--json", action="store_true", help="机器可读输出")
    parser.add_argument("--root", default=str(SKILLS_DIR), help="skills 根目录")
    args = parser.parse_args(argv)

    data = report(Path(args.root))
    if args.json:
        print(
            json.dumps(
                {
                    "total": data["total"],
                    "runnable": data["runnable"],
                    "failed": data["failed"],
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return 1 if data["failed"] else 0

    for key, item in data["skills"].items():
        flag = "OK  " if not item["problems"] else "FAIL"
        kind = "runtime" if item["runnable"] else "prose  "
        print(f"{flag} {kind} {key}")
        for problem in item["problems"]:
            print(f"       - {problem}")
    passed = data["total"] - len(data["failed"])
    print(f"\n{passed}/{data['total']} skills 通过，{data['runnable']} 个声明了可执行入口")
    return 1 if data["failed"] else 0


if __name__ == "__main__":
    sys.exit(main())
