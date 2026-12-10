"""跨平台开发任务入口（Windows 上无需 make）。

用法（在 backend/ 目录下）：

    uv run python tasks.py check      # 提交前必跑：lint + type + import-lint + test
    uv run python tasks.py lint
    uv run python tasks.py format
    uv run python tasks.py type
    uv run python tasks.py import-lint
    uv run python tasks.py test
    uv run python tasks.py cov
    uv run python tasks.py clean

Makefile 只是对本脚本的薄封装，唯一事实来源在这里。
"""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

BACKEND = Path(__file__).resolve().parent
PROJECT_ROOT = BACKEND.parent
IMPORT_LINTER_CONFIG = PROJECT_ROOT / ".importlinter"

# Windows 中文控制台默认 GBK，输出中文/emoji 会抛 UnicodeEncodeError
for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, "reconfigure"):
        _stream.reconfigure(encoding="utf-8", errors="replace")


def tool(name: str) -> str:
    """定位当前虚拟环境里的可执行文件，避免依赖 PATH。"""
    suffix = ".exe" if os.name == "nt" else ""
    candidate = Path(sys.executable).parent / f"{name}{suffix}"
    if candidate.exists():
        return str(candidate)
    found = shutil.which(name)
    if found is None:
        raise SystemExit(f"找不到工具 {name}，请先执行 `uv sync --group dev`")
    return found


def run(*cmd: str) -> None:
    print(f"\n$ {' '.join(cmd)}", flush=True)
    subprocess.run(cmd, cwd=BACKEND, check=True)


def task_install() -> None:
    run("uv", "sync", "--group", "dev")


def task_lint() -> None:
    run(tool("ruff"), "check", ".")


def task_format() -> None:
    run(tool("ruff"), "format", ".")
    run(tool("ruff"), "check", "--fix", ".")


def task_type() -> None:
    run(tool("mypy"))


def task_import_lint() -> None:
    run(tool("lint-imports"), str(IMPORT_LINTER_CONFIG))


def task_test() -> None:
    run(tool("pytest"))


def task_cov() -> None:
    run(tool("pytest"), "--cov-report=html")
    print(f"\n覆盖率报告：{BACKEND / 'htmlcov' / 'index.html'}")


def task_build() -> None:
    """打包并校验 wheel 内容：只应包含 autoparts 包，不得混入 tests。"""
    run("uv", "build")
    wheels = sorted((BACKEND / "dist").glob("*.whl"))
    if len(wheels) != 1:
        raise SystemExit(f"预期 1 个 wheel，实际 {len(wheels)}")
    with zipfile.ZipFile(wheels[0]) as archive:
        tops = {name.split("/")[0] for name in archive.namelist()}
    if "autoparts" not in tops:
        raise SystemExit(f"wheel 缺少 autoparts 包：{sorted(tops)}")
    if "tests" in tops:
        raise SystemExit("wheel 不应打包 tests")
    print(f"wheel 校验通过：{wheels[0].name}，顶层目录 {sorted(tops)}")


def task_clean() -> None:
    for relative in (".pytest_cache", ".mypy_cache", ".ruff_cache", "htmlcov", ".coverage"):
        path = BACKEND / relative
        if path.is_dir():
            shutil.rmtree(path, ignore_errors=True)
        elif path.exists():
            path.unlink()
    for cache in BACKEND.rglob("__pycache__"):
        shutil.rmtree(cache, ignore_errors=True)
    print("已清理缓存")


TASKS = {
    "install": task_install,
    "lint": task_lint,
    "format": task_format,
    "type": task_type,
    "import-lint": task_import_lint,
    "test": task_test,
    "cov": task_cov,
    "build": task_build,
    "clean": task_clean,
}


def main() -> int:
    parser = argparse.ArgumentParser(description="开发任务入口")
    parser.add_argument("task", choices=[*TASKS, "check"], help="要执行的任务")
    args = parser.parse_args()

    if args.task == "check":
        for step in (task_lint, task_type, task_import_lint, task_test):
            step()
        print("\n全部检查通过")
        return 0

    TASKS[args.task]()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
