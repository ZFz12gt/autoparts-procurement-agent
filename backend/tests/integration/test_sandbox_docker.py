"""真容器验收：没有 Docker 就跳过，有就把它当成事实来源。

为什么必须有这一层：沙箱的坑几乎全在「真跑起来才知道」的地方——容器 /tmp 是 tmpfs，
**退出就清空**，所以 `docker cp` 从退出的容器里什么都拷不出来。这个 bug 单测永远发现不了
（runner 是替身，想让它拷出什么就拷出什么）。

跑法：`uv run pytest tests/integration/test_sandbox_docker.py -q`
没有 docker 时整文件跳过——CI 里没有 daemon 不该变成红灯。
"""

from __future__ import annotations

import asyncio
import json
import shutil
import subprocess
from pathlib import Path

import pytest

from autoparts.agent.sandbox import DockerSandbox, _run_process
from autoparts.agent.sandbox_pool import ContainerState, SandboxPool

IMAGE = "python:3.13-slim"


def _daemon_alive() -> bool:
    try:
        out = subprocess.run(
            ["docker", "version", "--format", "{{.Server.Version}}"],
            capture_output=True,
            text=True,
            timeout=10,
        )
    except (OSError, subprocess.SubprocessError):  # pragma: no cover - 环境问题
        return False
    return out.returncode == 0


pytestmark = pytest.mark.skipif(
    shutil.which("docker") is None or not _daemon_alive(), reason="本机没有可用 docker"
)


def _sandbox(**kwargs: object) -> DockerSandbox:
    return DockerSandbox(image=IMAGE, timeout=60.0, **kwargs)  # type: ignore[arg-type]


def _pool(size: int = 1) -> SandboxPool:
    return SandboxPool(image=IMAGE, size=size, timeout=60.0, runner=_run_process)


def _containers(prefix: str) -> list[str]:
    out = subprocess.run(
        ["docker", "ps", "-a", "--filter", f"name={prefix}", "-q"],
        capture_output=True,
        text=True,
        timeout=20,
    )
    return [line for line in out.stdout.split("\n") if line.strip()]


async def test_a_plain_calculation_runs_in_a_container() -> None:
    result = await _sandbox().run("print(6 * 7)")

    assert result.exit_code == 0
    assert result.stdout.strip() == "42"


async def test_network_is_blocked_by_default() -> None:
    """默认 `--network none`：算账不需要联网，也不该有联网的能力。"""
    code = (
        "import socket\n"
        "try:\n"
        "    socket.create_connection(('1.1.1.1', 80), 3)\n"
        "    print('CONNECTED')\n"
        "except OSError:\n"
        "    print('BLOCKED')\n"
    )

    result = await _sandbox().run(code)

    assert "BLOCKED" in result.stdout


async def test_files_in_output_are_carried_back() -> None:
    """真机发现的坑：容器 /tmp 是 tmpfs，容器一退出内容就没了，docker cp 拷不出来。

    现在的通道是挂载 /output，所以这条用例就是在守这个设计决定。
    """
    code = (
        "import csv\n"
        "with open('/output/result.csv', 'w', newline='') as fh:\n"
        "    csv.writer(fh).writerows([['model', 'qty'], ['BP-01', 5]])\n"
        "print('written')\n"
    )

    result = await _sandbox(collect=True).run(code)

    assert result.exit_code == 0
    (file,) = result.files
    assert file.name == "result.csv"
    assert "BP-01,5" in file.content.decode().replace("\r\n", "\n")


async def test_tmp_is_still_disposable() -> None:
    """取回通道换成 /output 之后，/tmp 仍是一次性草稿：退出即丢。"""
    code = "open('/tmp/scratch.txt', 'w').write('x')\nprint('ok')\n"

    result = await _sandbox(collect=True).run(code)

    assert result.stdout.strip() == "ok"
    assert result.files == ()


async def test_no_container_is_left_behind() -> None:
    await _sandbox(collect=True).run("open('/output/a.txt', 'w').write('x')")

    assert _containers("autoparts-run-") == []


async def test_pool_reuses_one_container_and_cleans_up() -> None:
    pool = _pool(size=1)
    await pool.warm()

    first = await pool.run("print(1)")
    second = await pool.run("print(2)")

    assert first.stdout.strip() == "1"
    assert second.stdout.strip() == "2"
    assert len(pool.snapshot()) == 1  # 只起过一个容器

    await pool.close()
    assert _containers("autoparts-sandbox") == []


async def test_health_check_reaps_a_killed_container() -> None:
    """docker daemon「卡住」时容器看起来还在：探活必须发现并换掉它。"""
    pool = _pool(size=2)
    await pool.warm()
    victim = pool.snapshot()[0].name
    await asyncio.to_thread(
        subprocess.run, ["docker", "kill", victim], capture_output=True, timeout=20
    )
    await asyncio.sleep(1)

    broken = await pool.health_check()

    assert broken == 1
    assert [item.name for item in pool.snapshot()] == [
        item.name for item in pool.snapshot() if item.name != victim
    ]
    assert all(item.state is not ContainerState.BROKEN for item in pool.snapshot())
    await pool.close()


async def test_users_do_not_share_containers() -> None:
    pool = _pool(size=1)

    await pool.run("print(1)", user="alice")
    await pool.run("print(2)", user="bob")
    await pool.run("print(3)", user="alice")

    names = sorted(item.name for item in pool.snapshot())
    assert len(names) == 2  # alice 一个、bob 一个，且 alice 复用了自己的
    await pool.close()


# ---------------------------------------------------------------- seccomp


PTRACE_PROBE = """
import ctypes, os
libc = ctypes.CDLL("libc.so.6", use_errno=True)
libc.ptrace.restype = ctypes.c_long
r = libc.ptrace(ctypes.c_long(0), ctypes.c_long(0), None, None)
print("ALLOWED" if r == 0 else os.strerror(ctypes.get_errno()))
"""


async def test_seccomp_blocks_ptrace_but_not_arithmetic() -> None:
    """绑的档必须两件事同时成立：危险的被拒、正常算账照跑。

    只验「被拒」会漏掉「档写太严，python 根本起不来」——那种沙箱上线即全挂。
    """
    sandbox = _sandbox()

    code, out, err = await _run_process(sandbox.argv(), PTRACE_PROBE, 60)
    assert code == 0, err
    assert out.strip() == "Operation not permitted"

    result = await sandbox.run("import math\nprint(math.sqrt(49))")
    assert result.stdout.strip() == "7.0"


async def test_pool_containers_carry_the_seccomp_profile() -> None:
    """预热池是另一条启动路径，漏传就等于池子里的容器少一层限制。"""
    pool = _pool(size=1)
    await pool.warm()
    name = pool.snapshot()[0].name
    out = await asyncio.to_thread(
        subprocess.run,
        ["docker", "inspect", "--format", "{{json .HostConfig.SecurityOpt}}", name],
        capture_output=True,
        text=True,
        timeout=20,
    )
    await pool.close()

    # docker CLI 会把档案内容整个内联进 API 请求，所以 inspect 里看到的是 JSON 明文，
    # 不是路径——这反而更好：能直接确认「绑的是我们这份，不是 builtin」
    assert "seccomp=" in out.stdout
    assert "SCMP_ACT_ERRNO" in out.stdout


async def test_a_skill_can_read_its_own_data_files(tmp_path: Path) -> None:
    """技能资源文件的通道：目录只读挂到 /skill，脚本按绝对路径读。

    这正是「脚本走 stdin」留下的缺口：脚本能读到，但读不到同目录的数据。
    """
    (tmp_path / "template.csv").write_bytes("型号,数量\nBP-01,5\n".encode())
    code = (
        "with open('/skill/template.csv') as fh:\n"
        "    rows = fh.read().strip().split('\\n')\n"
        "print(len(rows), rows[1])\n"
    )

    result = await _sandbox().run(code, mount=(tmp_path, "/skill"))

    assert result.exit_code == 0, result.stderr
    assert result.stdout.strip() == "2 BP-01,5"


async def test_the_mounted_directory_is_read_only(tmp_path: Path) -> None:
    """挂载是 :ro，脚本写不回去——否则模型能改仓库里的技能。"""
    code = "open('/skill/hacked.txt', 'w').write('x')\nprint('WROTE')\n"

    result = await _sandbox().run(code, mount=(tmp_path, "/skill"))

    assert "WROTE" not in result.stdout
    assert not (tmp_path / "hacked.txt").exists()


async def test_a_skill_script_can_read_its_data_file(tmp_path: Path) -> None:
    """整条技能链路：run_skill → SkillRun.home → 只读挂到 /skill → 脚本读数据文件。"""
    from autoparts.agent.skills import load_skills, skill_tools

    skill = tmp_path / "csv-summary"
    skill.mkdir()
    (skill / "data.csv").write_bytes(b"model,qty\nBP-01,5\nAP-02,7\n")
    (skill / "SKILL.md").write_text(
        "---\nname: csv-summary\ndescription: 汇总自带数据的数量\n"
        "runtime:\n  entry: run.py\n---\n\n# 汇总\n",
        encoding="utf-8",
    )
    (skill / "run.py").write_text(
        "import csv\n"
        "with open('/skill/data.csv') as fh:\n"
        "    rows = list(csv.DictReader(fh))\n"
        "print(sum(int(row['qty']) for row in rows))\n",
        encoding="utf-8",
    )
    box = _sandbox()

    async def runner(run: object) -> tuple[int, str]:
        mount = (run.home, "/skill") if run.home else None  # type: ignore[attr-defined]
        result = await box.run(run.script, mount=mount)  # type: ignore[attr-defined]
        return result.exit_code, result.stdout

    tools = {item.name: item for item in skill_tools(load_skills(tmp_path), runner=runner)}

    output = await tools["run_skill"].ainvoke({"name": "csv-summary"})

    payload = json.loads(output)
    assert payload["data"]["output"].strip() == "12"


async def test_a_script_can_be_written_then_run_from_the_workspace(tmp_path: Path) -> None:
    """跨轮改脚本：写文件 → 跑 → 改一行 → 再跑。容器一次性，文件留在宿主工作区。"""
    from autoparts.agent.workspace import Workspace
    from autoparts.agent.workspace_tools import workspace_tools

    workspace = Workspace(tmp_path)
    box = _sandbox()
    tools = {
        item.name: item
        for item in workspace_tools(
            workspace, run=lambda code, where: box.run(code, workdir=where)
        )
    }

    await tools["write_workspace_file"].ainvoke(
        {"name": "steps/step1.py", "content": "print(6 * 7)"}
    )
    assert "42" in await tools["run_workspace_file"].ainvoke({"name": "steps/step1.py"})

    # 第二轮是新的容器，但工作区还在：改一行再跑，还是同一份文件
    await tools["write_workspace_file"].ainvoke(
        {"name": "steps/step1.py", "content": "print(7 * 7)"}
    )
    assert "49" in await tools["run_workspace_file"].ainvoke({"name": "steps/step1.py"})


async def test_code_in_the_workspace_can_write_back(tmp_path: Path) -> None:
    """容器里能往 /work 写：这块挂载可写，其余仍然是只读。"""
    from autoparts.agent.sandbox import sandbox_tool
    from autoparts.agent.workspace import Workspace
    from autoparts.agent.workspace_tools import workspace_tools

    workspace = Workspace(tmp_path)
    tools = {item.name: item for item in workspace_tools(workspace)}

    await sandbox_tool(_sandbox(), workspace_dir=lambda: workspace.of("")).ainvoke(
        {"code": "open('/work/out.txt','w').write('来自容器')"}
    )

    payload = json.loads(await tools["read_workspace_file"].ainvoke({"name": "out.txt"}))
    assert payload["data"]["content"] == "来自容器"
