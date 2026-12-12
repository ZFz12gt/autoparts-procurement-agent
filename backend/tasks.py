"""跨平台开发任务入口（Windows 上无需 make）。

用法（在 backend/ 目录下）：

    uv run python tasks.py check      # 提交前必跑：lint + type + import-lint + test
    uv run python tasks.py lint
    uv run python tasks.py format
    uv run python tasks.py type
    uv run python tasks.py import-lint
    uv run python tasks.py test
    uv run python tasks.py cov
    uv run python tasks.py dev         # 假 ERP + MCP + API 一起起，Ctrl+C 一起停
    uv run python tasks.py clean

Makefile 只是对本脚本的薄封装，唯一事实来源在这里。
"""

from __future__ import annotations

import argparse
import os
import shutil
import socket
import subprocess
import sys
import time
import zipfile
from pathlib import Path
from urllib.parse import urlsplit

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


# ---------------------------------------------------------------- dev（一键起后端三个进程）


def _port_open(port: int) -> bool:
    """端口是否已可连。不用 bind：会跟正在监听的进程抢地址。"""
    with socket.socket() as sock:
        sock.settimeout(0.3)
        return sock.connect_ex(("127.0.0.1", port)) == 0


def _wait_port(
    name: str, port: int, process: subprocess.Popen[bytes], timeout: float = 120.0
) -> None:
    """等端口可连。进程先死要立刻报，否则会干等到超时还看不出原因。"""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise SystemExit(f"{name} 启动即退出（退出码 {process.returncode}），错误见上面的输出")
        if _port_open(port):
            print(f"  ✓ {name} 已监听 :{port}", flush=True)
            return
        time.sleep(0.3)
    raise SystemExit(f"{name} 在 {timeout:.0f}s 内没有监听 :{port}")


def _spawn(name: str, module: str, *extra: str) -> subprocess.Popen[bytes]:
    cmd = [sys.executable, "-m", module, *extra]
    print(f"\n$ {' '.join(cmd)}", flush=True)
    return subprocess.Popen(cmd, cwd=BACKEND)


def _stop_all(procs: list[tuple[str, subprocess.Popen[bytes]]]) -> None:
    """先礼后兵：terminate 给 uvicorn 收尾的机会，5 秒不退就 kill。"""
    for _, proc in reversed(procs):
        if proc.poll() is None:
            proc.terminate()
    for _, proc in reversed(procs):
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()


def task_dev() -> None:
    """按依赖顺序起假 ERP → MCP Server → API，Ctrl+C 一起停。

    顺序不能反：api 启动时就要连 mcp，连不上会静默降级成「无工具」；
    mcp 又要连假 ERP。所以每一步都等到端口真的可连才进下一步。
    """
    from autoparts.settings import get_settings  # 端口只有一处真相，不在本文件里硬编码

    settings = get_settings()
    erp = urlsplit(settings.erp_base_url)
    erp_port = erp.port or 8081

    stack: list[tuple[str, str, int, tuple[str, ...]]] = []
    if erp.hostname in (None, "127.0.0.1", "localhost"):
        stack.append(
            ("假 ERP", "autoparts.infrastructure.mock_erp", erp_port, ("--port", str(erp_port)))
        )
    else:
        print(f"ERP_BASE_URL 指向 {settings.erp_base_url}，不起本地假 ERP", flush=True)
    stack.append(("MCP Server", "autoparts.mcp", settings.mcp_port, ()))
    stack.append(("API", "autoparts.api", settings.api_port, ()))

    print("启动后端（Ctrl+C 全部退出）：", flush=True)
    procs: list[tuple[str, subprocess.Popen[bytes]]] = []
    try:
        for name, module, port, extra in stack:
            if _port_open(port):
                raise SystemExit(f"{name} 的端口 {port} 已被占用，先停掉旧进程或改 .env 里的端口")
            proc = _spawn(name, module, *extra)
            procs.append((name, proc))
            _wait_port(name, port, proc)
        print(
            f"\n就绪：API http://127.0.0.1:{settings.api_port} · "
            f"MCP {settings.mcp_sse_url} · 假 ERP :{erp_port}",
            flush=True,
        )
        print("前端另开一个终端：cd frontend && npm run dev → http://localhost:3000\n", flush=True)
        while True:
            for name, proc in procs:
                code = proc.poll()
                if code is not None:
                    raise SystemExit(f"{name} 退出了（退出码 {code}），整个栈一起停")
            time.sleep(0.5)
    except KeyboardInterrupt:
        print("\n收到 Ctrl+C，正在停止…", flush=True)
    finally:
        _stop_all(procs)
        print("已全部停止", flush=True)


TASKS = {
    "install": task_install,
    "lint": task_lint,
    "format": task_format,
    "type": task_type,
    "import-lint": task_import_lint,
    "test": task_test,
    "cov": task_cov,
    "dev": task_dev,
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
