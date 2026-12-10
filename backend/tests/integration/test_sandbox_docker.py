"""真 Docker 沙箱的验收：容器参数到底有没有生效。

单测证明「命令里带了 --network none」，这里证明**它真的拦住了东西**。
两者缺一不可：参数写对了但运行时被覆盖（例如镜像里带了 network=host 的入口脚本），
只有真跑一次才知道。

没有 docker / 没有镜像的环境自动跳过——CI 上装了 docker 就会真跑。
"""

from __future__ import annotations

import shutil
import subprocess

import pytest

from autoparts.agent.sandbox import DockerSandbox
from autoparts.shared.errors import BusinessError

pytestmark = pytest.mark.integration

IMAGE = "python:3.13-slim"


def docker_ready() -> bool:
    docker = shutil.which("docker")
    if docker is None:
        return False
    try:
        subprocess.run(  # noqa: S603 - 用 which 解析出的绝对路径
            [docker, "image", "inspect", IMAGE],
            capture_output=True,
            timeout=20,
            check=True,
        )
    except (subprocess.SubprocessError, OSError):
        return False
    return True


requires_docker = pytest.mark.skipif(
    not docker_ready(),
    reason=f"需要本机 docker 且已拉取 {IMAGE}（docker pull {IMAGE}）",
)


@pytest.fixture
def sandbox() -> DockerSandbox:
    return DockerSandbox(image=IMAGE, timeout=60.0)


@requires_docker
async def test_computation_runs_in_the_container(sandbox: DockerSandbox) -> None:
    result = await sandbox.run("print(2 ** 10)")

    assert result.ok is True
    assert result.stdout.strip() == "1024"


@requires_docker
async def test_network_is_really_blocked(sandbox: DockerSandbox) -> None:
    """--network none 不是摆设：容器里连不出去。"""
    code = (
        "import socket\n"
        "try:\n"
        "    socket.create_connection(('1.1.1.1', 80), 2)\n"
        "    print('NETWORK_OPEN')\n"
        "except OSError:\n"
        "    print('BLOCKED')\n"
    )

    result = await sandbox.run(code)

    assert result.stdout.strip() == "BLOCKED"


@requires_docker
async def test_root_filesystem_is_read_only(sandbox: DockerSandbox) -> None:
    """--read-only：能读，但写不出文件——想留东西在容器里也不行。"""
    result = await sandbox.run("open('/app_escape.txt', 'w').write('x')")

    assert result.ok is False
    assert "Read-only file system" in result.stderr or "Read-only" in result.stderr


@requires_docker
async def test_tmp_is_writable_but_small(sandbox: DockerSandbox) -> None:
    """真需要临时文件时只开放 /tmp，而且限了大小。"""
    result = await sandbox.run("open('/tmp/ok.txt', 'w').write('ok'); print('WROTE')")

    assert result.stdout.strip() == "WROTE"


@requires_docker
async def test_timeout_kills_a_hung_container() -> None:
    """死循环必须先被沙箱杀掉，而不是把 worker 拖住。"""
    sandbox = DockerSandbox(image=IMAGE, timeout=3.0)

    with pytest.raises(BusinessError) as excinfo:
        await sandbox.run("while True: pass")

    assert "超时" in excinfo.value.message
