"""沙箱：静态检查、容器参数、失败降级。

没有 Docker 的机器也要能测——所以执行器是注入的（``runner``）。这样断言的重点就不是
「容器跑没跑起来」，而是更重要的东西：命令里带没带 ``--network none``、超时会不会杀进程、
Docker 缺失时会不会偷偷降级成直接执行。
"""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from autoparts.agent.sandbox import (
    MAX_CODE,
    MAX_OUTPUT,
    DockerSandbox,
    SandboxResult,
    check_code,
    sandbox_tool,
)
from autoparts.shared.errors import BusinessError, InfrastructureError, ParamError


class FakeRunner:
    """记录被调用的参数，按剧本返回。"""

    def __init__(
        self,
        *,
        exit_code: int = 0,
        stdout: str = "",
        stderr: str = "",
        raise_: BaseException | None = None,
    ) -> None:
        self.argv: list[str] = []
        self.stdin = ""
        self.deadline = 0.0
        self._result = (exit_code, stdout, stderr)
        self._raise = raise_

    async def __call__(self, argv: object, stdin: str, deadline: float) -> tuple[int, str, str]:
        self.argv = list(argv)  # type: ignore[arg-type]
        self.stdin = stdin
        self.deadline = deadline
        if self._raise is not None:
            raise self._raise
        return self._result


# ---------------------------------------------------------------- 静态检查


@pytest.mark.parametrize(
    "code",
    [
        "import os\nprint(os.listdir('/'))",
        "from subprocess import run\nrun(['ls'])",
        "open('/etc/passwd').read()",
        "exec('print(1)')",
        "eval('1+1')",
        "print(__import__('os').getcwd())",
        "print(object.__class__)",
        "import urllib.request",
    ],
)
def test_dangerous_code_is_rejected(code: str) -> None:
    with pytest.raises(ParamError) as excinfo:
        check_code(code)

    assert excinfo.value.to_dict()["hint"]  # 告诉模型该用什么


def test_pure_calculation_is_allowed() -> None:
    code = "import math\nprint(round(math.sqrt(2119), 2))"

    assert check_code(code) == code


def test_whitespace_is_trimmed() -> None:
    assert check_code("  print(1)  ") == "print(1)"


def test_empty_code_is_rejected() -> None:
    with pytest.raises(ParamError):
        check_code("   \n  ")


def test_too_long_code_is_rejected() -> None:
    with pytest.raises(ParamError) as excinfo:
        check_code("x = 1\n" * (MAX_CODE // 3))

    assert str(MAX_CODE) in str(excinfo.value.to_dict()["hint"])


# ---------------------------------------------------------------- 容器参数


def test_container_is_locked_down() -> None:
    """这些参数就是安全边界：删掉任何一个都等于放宽模型的能力。"""
    argv = DockerSandbox().argv()
    joined = " ".join(argv)

    assert argv[0] == "docker"
    assert "--network none" in joined
    assert "--memory 256m" in joined
    assert "--pids-limit 64" in joined
    assert "--read-only" in joined
    assert "--cpus 0.5" in joined
    assert argv[-2:] == ["python", "-"]  # 代码从 stdin 读，不进命令行（不进 ps）


def test_custom_image_and_timeout_are_used() -> None:
    sandbox = DockerSandbox(image="custom:1", timeout=3.0)

    assert "custom:1" in sandbox.argv()


async def test_code_goes_through_stdin() -> None:
    runner = FakeRunner(stdout="2119.0\n")
    sandbox = DockerSandbox(runner=runner)

    result = await sandbox.run("print(2119.0)")

    assert runner.stdin == "print(2119.0)"
    assert result.ok is True
    assert result.summary() == "2119.0"


# ---------------------------------------------------------------- 失败路径


async def test_timeout_becomes_a_business_error() -> None:
    sandbox = DockerSandbox(runner=FakeRunner(raise_=TimeoutError()))

    with pytest.raises(BusinessError) as excinfo:
        await sandbox.run("while True: pass")

    assert "超时" in excinfo.value.message
    assert excinfo.value.to_dict()["hint"]


async def test_missing_docker_does_not_fall_back_to_the_host() -> None:
    """最关键的一条：没有 docker 就报错，绝不降级成直接执行。"""
    sandbox = DockerSandbox(runner=FakeRunner(raise_=FileNotFoundError()))

    with pytest.raises(InfrastructureError) as excinfo:
        await sandbox.run("print(1)")

    assert "docker" in excinfo.value.message
    assert "不降级" in str(excinfo.value.to_dict()["hint"])


async def test_failed_code_keeps_stdout_and_stderr() -> None:
    result = SandboxResult(exit_code=1, stdout="", stderr="ZeroDivisionError")

    assert result.ok is False
    assert "ZeroDivisionError" in result.summary()


def test_empty_output_has_a_placeholder() -> None:
    """"没有输出" 也要说出来，否则模型会以为工具坏了。"""
    assert SandboxResult(exit_code=0, stdout="", stderr="").summary() == "（没有任何输出）"


def test_long_output_is_truncated_with_a_marker() -> None:
    result = SandboxResult(exit_code=0, stdout="x" * (MAX_OUTPUT + 500), stderr="")

    summary = result.summary()

    assert len(summary) < MAX_OUTPUT + 100
    assert "输出被截断" in summary


# ---------------------------------------------------------------- 工具


async def test_tool_returns_the_printed_output() -> None:
    tool = sandbox_tool(DockerSandbox(runner=FakeRunner(stdout="12.5\n")))

    assert await tool.ainvoke({"code": "print(12.5)"}) == "12.5"


async def test_tool_rejects_unsafe_code_before_running_it() -> None:
    runner = FakeRunner()
    tool = sandbox_tool(DockerSandbox(runner=runner))

    with pytest.raises(ParamError):
        await tool.ainvoke({"code": "import os"})

    assert runner.argv == []  # 连容器都没起


async def test_tool_reports_failure_with_the_error_message() -> None:
    tool = sandbox_tool(
        DockerSandbox(runner=FakeRunner(exit_code=1, stderr="NameError: x is not defined"))
    )

    with pytest.raises(BusinessError) as excinfo:
        await tool.ainvoke({"code": "print(x)"})

    assert "NameError" in str(excinfo.value.to_dict()["hint"])


def test_tool_description_states_the_limits() -> None:
    description = sandbox_tool(DockerSandbox()).description or ""

    assert "不能联网" in description
    assert "tmp" in description  # 产物写到这里才会被收进产物库


def test_default_runner_is_the_real_process_runner() -> None:
    """默认接真进程执行器；测试里注入替身，是为了不依赖本机装没装 docker。"""
    from autoparts.agent import sandbox as sandbox_module

    sandbox = DockerSandbox()

    assert sandbox._runner is sandbox_module._run_process


async def test_process_runner_pipes_stdin_and_returns_output() -> None:
    """真执行器：用当前解释器跑一小段，验证 stdin/stdout 的接线（与 docker 无关）。"""
    import sys

    from autoparts.agent.sandbox import _run_process

    code = "import sys; print(sys.stdin.read().upper())"
    exit_code, out, err = await _run_process([sys.executable, "-c", code], "abc", 10.0)

    assert exit_code == 0
    assert out.strip() == "ABC"
    assert err == ""


async def test_process_runner_kills_on_deadline() -> None:
    """超时必须杀进程，否则一个死循环会把 worker 拖死。"""
    import sys
    import time

    from autoparts.agent.sandbox import _run_process

    started = time.monotonic()
    with pytest.raises(TimeoutError):
        await _run_process([sys.executable, "-c", "import time; time.sleep(30)"], "", 0.3)

    assert time.monotonic() - started < 10  # 确实被打断了，没有等满 30 秒


# ---------------------------------------------------------------- 并发与权限


def test_container_drops_all_capabilities() -> None:
    """默认镜像自带一堆 capability；算账一个都用不到，那就一个都不给。"""
    argv = DockerSandbox().argv()

    assert argv[argv.index("--cap-drop") + 1] == "ALL"
    assert argv[argv.index("--security-opt") + 1] == "no-new-privileges"


async def test_concurrency_is_capped() -> None:
    """模型连调十次时希望它变慢，而不是同时拉起十个容器。"""
    running = 0
    peak = 0

    async def runner(_argv: object, _stdin: str, _deadline: float) -> tuple[int, str, str]:
        nonlocal running, peak
        running += 1
        peak = max(peak, running)
        await asyncio.sleep(0.02)
        running -= 1
        return 0, "ok", ""

    sandbox = DockerSandbox(runner=runner, max_concurrent=2)

    await asyncio.gather(*(sandbox.run("print(1)") for _ in range(6)))

    assert peak == 2


# ---------------------------------------------------------------- 产物取回


def test_collect_mounts_a_host_directory(tmp_path: Path) -> None:
    """容器 /tmp 是 tmpfs：容器一退出内容就没了，拷都来不及（真机打脸发现的）。

    所以产物通道是**挂载**：宿主目录挂到 /output，容器退出后直接读宿主。
    """
    argv = DockerSandbox(collect=True).argv(output_dir=str(tmp_path))

    assert "-v" in argv
    assert f"{tmp_path}:/output" in argv
    assert "--rm" in argv  # 不再需要保活容器，清理逻辑整块消失


def test_without_collect_nothing_is_mounted() -> None:
    assert "-v" not in DockerSandbox().argv()


async def test_files_written_to_output_are_read_back(tmp_path: Path) -> None:
    calls: list[list[str]] = []

    async def runner(argv: object, _stdin: str, _deadline: float) -> tuple[int, str, str]:
        calls.append(list(argv))  # type: ignore[arg-type]
        args = list(argv)  # type: ignore[arg-type]
        host = Path(_host_side(args))
        (host / "result.csv").write_bytes("型号,数量\nBP-01,5\n".encode())
        (host / "chart.png").write_bytes(b"\x89PNG")
        return 0, "ok", ""

    result = await DockerSandbox(collect=True, runner=runner).run("print(1)")

    assert [item.name for item in result.files] == ["chart.png", "result.csv"]
    assert result.files[1].content.decode() == "型号,数量\nBP-01,5\n"
    # 临时目录用完必须删掉：不删就是每次执行留一个空目录
    assert not Path(_host_side(calls[0])).exists()


async def test_a_run_without_output_files_is_fine() -> None:
    async def runner(_argv: object, _stdin: str, _deadline: float) -> tuple[int, str, str]:
        return 0, "1024", ""

    result = await DockerSandbox(collect=True, runner=runner).run("print(1024)")

    assert result.stdout == "1024"
    assert result.files == ()


def test_reading_a_missing_directory_yields_nothing(tmp_path: Path) -> None:
    from autoparts.agent.sandbox import _read_files

    assert _read_files(tmp_path / "gone", exit_code=0) == ()


def test_file_reading_respects_the_caps(tmp_path: Path) -> None:
    from autoparts.agent.sandbox import MAX_FILE_BYTES, MAX_FILES, _read_files

    for index in range(MAX_FILES + 3):
        (tmp_path / f"f{index}.csv").write_bytes(b"x" * 10)
    (tmp_path / "big.csv").write_bytes(b"y" * (MAX_FILE_BYTES + 100))

    files = _read_files(tmp_path, exit_code=0)

    assert len(files) == MAX_FILES
    assert all(len(item.content) <= MAX_FILE_BYTES for item in files)


def _host_side(argv: list[str]) -> str:
    """从 ``-v <宿主目录>:/output`` 里取出宿主那一侧。

    不能简单 split(":")：Windows 的 ``C:\\path`` 自己就带冒号。
    """
    mount = argv[argv.index("-v") + 1]
    return mount.removesuffix(":/output")


async def test_tool_saves_files_into_the_artifact_store() -> None:
    from autoparts.agent.artifacts import InMemoryArtifactStore

    async def runner(argv: object, _stdin: str, _deadline: float) -> tuple[int, str, str]:
        host = Path(_host_side(list(argv)))  # type: ignore[arg-type]
        (host / "result.csv").write_bytes(b"a,b\n")
        return 0, "done", ""

    store = InMemoryArtifactStore()
    sandbox = DockerSandbox(collect=True, runner=runner)

    output = await sandbox_tool(sandbox, artifacts=store).ainvoke({"code": "print(1)"})

    assert "产物已保存" in output
    assert [item.filename for item in store.list()] == ["result.csv"]


# ---------------------------------------------------------------- seccomp


def test_seccomp_profile_is_bound_by_default() -> None:
    """默认就该带上：Docker 自带档允许 ptrace 这类沙箱根本用不到的系统调用。"""
    argv = DockerSandbox().argv()

    assert "--security-opt" in argv
    bound = [item for item in argv if item.startswith("seccomp=")]
    assert bound and bound[0].endswith("sandbox-seccomp.json")


def test_seccomp_can_be_turned_off(tmp_path: Path) -> None:
    assert not [item for item in DockerSandbox(seccomp=None).argv() if "seccomp=" in item]


def test_a_missing_profile_is_skipped_not_fatal(tmp_path: Path) -> None:
    """只装了 wheel 的环境没有这份配置：退回 Docker 默认档，而不是让沙箱起不来。"""
    argv = DockerSandbox(seccomp=tmp_path / "gone.json").argv()

    assert not [item for item in argv if "seccomp=" in item]


def test_an_explicit_profile_is_used_as_given(tmp_path: Path) -> None:
    profile = tmp_path / "custom.json"
    profile.write_text("{}", encoding="utf-8")

    argv = DockerSandbox(seccomp=profile).argv()

    assert f"seccomp={profile}" in argv


# ---------------------------------------------------------------- 只读挂载


def test_mount_is_read_only(tmp_path: Path) -> None:
    """技能脚本要读自己的数据文件，但绝不能写回仓库。"""
    argv = DockerSandbox().argv(mount=(tmp_path, "/skill"))

    assert f"{tmp_path}:/skill:ro" in argv


def test_output_and_mount_can_coexist(tmp_path: Path) -> None:
    argv = DockerSandbox().argv(output_dir=str(tmp_path / "out"), mount=(tmp_path, "/skill"))

    assert f"{tmp_path / 'out'}:/output" in argv
    assert f"{tmp_path}:/skill:ro" in argv


def test_shell_interpreter_gets_positional_args(tmp_path: Path) -> None:
    """``bash -s`` 后面的第一个参数会变成 $0，必须带 ``--`` 参数才落到 $1。"""
    argv = DockerSandbox().argv("--url", "https://x", interpreter="bash")

    assert argv[-5:] == ["bash", "-s", "--", "--url", "https://x"]


async def test_declared_deadline_overrides_the_default() -> None:
    """技能自己声明的超时优先：抓网页 30 秒和算账 5 秒不是同一个量级。"""
    runner = FakeRunner(stdout="ok")
    sandbox = DockerSandbox(timeout=5.0, runner=runner)

    await sandbox.run("print(1)")
    assert runner.deadline == 5.0

    await sandbox.run("print(1)", deadline=30.0)
    assert runner.deadline == 30.0


async def test_pool_refuses_to_mount(tmp_path: Path) -> None:
    """复用的容器不重启，挂载加不进去：要明确报错，而不是悄悄忽略。"""
    from autoparts.agent.sandbox_pool import SandboxPool

    async def runner(_argv: object, _stdin: str, _deadline: float) -> tuple[int, str, str]:
        return 0, "", ""

    pool = SandboxPool(runner=runner, size=1)

    with pytest.raises(Exception, match="预热池不支持挂载"):
        await pool.run("print(1)", mount=(tmp_path, "/skill"))


# ---------------------------------------------------------------- 工作区与白名单


def test_workdir_is_mounted_and_set_as_cwd(tmp_path: Path) -> None:
    argv = DockerSandbox().argv(workdir=tmp_path)

    assert f"{tmp_path}:/work" in argv
    assert argv[argv.index("-w") + 1] == "/work"


def test_check_code_allows_reading_and_writing_work() -> None:
    code = "open('/work/notes.md','w').write('x')\nprint(open('/work/notes.md').read())"

    assert check_code(code) == code  # 执行的是原代码，不是检查用的占位符


def test_check_code_allows_the_outputs_and_scratch_directories() -> None:
    """工具说明就教模型写 /output、把草稿放 /tmp：检查器只能放行，不能自相矛盾。"""
    code = (
        "open('/output/result.csv','w').write('a,b')\n"
        "open('/tmp/scratch.txt','w').write('x')\n"
        "print(open('/tmp/scratch.txt').read())"
    )

    assert check_code(code) == code


def test_check_code_allows_running_a_workspace_script() -> None:
    """「写脚本 → 跑 → 改」这个循环全靠这一句，禁掉等于告诉模型换个办法。"""
    code = "exec(open('/work/steps/step1.py').read())"

    assert check_code(code) == code


def test_check_code_still_refuses_dynamic_exec() -> None:
    with pytest.raises(ParamError, match=r"不能动态执行代码"):
        check_code("exec('print(1)')")


def test_check_code_still_refuses_other_files() -> None:
    with pytest.raises(ParamError, match=r"只能打开 /work、/output、/tmp"):
        check_code("open('/etc/passwd').read()")


def test_check_code_refuses_a_computed_path() -> None:
    """路径是变量拼的就拒：静态检查看不见运行时，宁可让模型写死字面量。"""
    with pytest.raises(ParamError, match=r"只能打开 /work、/output、/tmp"):
        check_code("p = '/work/a.txt'\nopen(p).read()")


def test_check_code_refuses_a_lookalike_directory() -> None:
    with pytest.raises(ParamError, match=r"只能打开 /work、/output、/tmp"):
        check_code("open('/workspace/a.txt').read()")


# ---------------------------------------------------------------- 超时收尾


class RecordingRunner:
    """记录每条命令：超时之后必须能看到 docker rm --force <name>。"""

    def __init__(self, raise_on_verb: str = "run") -> None:
        self.calls: list[list[str]] = []
        self._raise_on = raise_on_verb

    async def __call__(self, argv: object, _stdin: str, _deadline: float) -> tuple[int, str, str]:
        call = list(argv)  # type: ignore[arg-type]
        self.calls.append(call)
        if len(call) > 1 and call[1] == self._raise_on:
            raise TimeoutError
        return 0, "", ""


async def test_timeout_removes_the_container_by_name() -> None:
    """`process.kill()` 杀的是 docker 客户端，容器还在跑；死循环会一直跑到宿主重启。"""
    runner = RecordingRunner()
    sandbox = DockerSandbox(runner=runner)

    with pytest.raises(BusinessError):
        await sandbox.run("while True: pass")

    run_call = next(call for call in runner.calls if call[1] == "run")
    name = run_call[run_call.index("--name") + 1]
    assert ["docker", "rm", "--force", name] in runner.calls


def test_container_names_carry_the_pid_and_never_repeat() -> None:
    """进程重启后同名容器还在时，`docker run --name` 会直接冲突，沙箱整个不可用。"""
    import os

    sandbox = DockerSandbox()
    first, second = sandbox.argv(), sandbox.argv()

    first_name = first[first.index("--name") + 1]
    second_name = second[second.index("--name") + 1]
    assert first_name != second_name
    assert str(os.getpid()) in first_name
