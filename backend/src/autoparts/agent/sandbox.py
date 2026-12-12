"""代码沙箱：让模型算账，但别让它碰宿主。

什么时候需要它：模型偶尔要做一次真实计算（加权平均、汇率换算、按箱规取整）。
让它「心算」的结果没法验证，而跑一段代码是确定的。但「跑代码」也是把系统交给模型，
所以这里的默认设置很保守。

四道闸，缺一不可：
1. **默认关闭**（``SANDBOX_ENABLED``）。能力默认开着的系统，早晚会有人被它咬到。
2. **静态白名单**：禁 import 危险模块、禁文件读写、禁 exec/eval/dunder。挡不住特意构造的
   攻击，但它能挡住「顺手写了一段读文件的代码」——这才是实际发生率最高的那类。
3. **容器隔离**：``--network none --memory 256m --pids-limit 64 --read-only``、
   ``--cap-drop ALL``、``--security-opt no-new-privileges``，外加一份 **seccomp 允许表**
   （``config/sandbox-seccomp.json``，在 Docker 默认档的基础上又摘掉 24 个系统调用），
   按能力裁剪，而不是按黑名单。
4. **超时 + 输出截断**：死循环要能被杀掉，输出不能把上下文塞满。

Docker 不存在时怎么办：**不降级到子进程**。宿主上直接 exec 模型给的代码是安全灾难，
宁可报「沙箱不可用」，让模型换个办法。
"""

from __future__ import annotations

import asyncio
import os
import re
import shutil
import tempfile
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from langchain_core.tools import BaseTool, tool

from ..shared.errors import BusinessError, InfrastructureError, ParamError
from ..shared.log import get_logger
from .artifacts import ArtifactStore
from .sandbox_stats import STATS, record
from .workspace import WORKSPACE_DIR

__all__ = [
    "FORBIDDEN_PATTERNS",
    "LOCKDOWN_ARGS",
    "MAX_FILES",
    "MAX_FILE_BYTES",
    "SECCOMP_PROFILE",
    "CodeRunner",
    "DockerSandbox",
    "SandboxFile",
    "SandboxResult",
    "check_code",
    "sandbox_tool",
]

logger = get_logger(__name__)

#: 代码长度上限：沙箱里跑一段几百行的脚本不是「算账」，那是开发。
MAX_CODE = 4000

#: 输出上限：超出部分截断，并明确告诉模型「后面还有」。
MAX_OUTPUT = 2000

#: 允许的文件操作：只认三个固定目录下的**字面量路径**。
#: - ``/work`` 跨轮工作区；- ``/output`` 交给用户的产物（挂载回宿主）；- ``/tmp`` 一次性草稿。
#: 写死字面量是为了让检查可以在**不看运行时**的情况下判断——变量拼出来的路径就拒。
_ALLOWED_OPEN = re.compile(r"""open\(\s*(['"])(/(?:work|output|tmp)/[^'"]*)\1""")

#: 允许的「跑工作区里的脚本」写法：文档和报错提示都教这一句，那就得真放行。
_ALLOWED_EXEC = re.compile(
    r"""exec\(\s*open\(\s*(['"])(/(?:work|output|tmp)/[^'"]*)\1\s*\)\s*\.read\(\s*\)\s*\)"""
)

#: 静态检查。写成 (正则, 人话原因) —— 报错要能让模型知道怎么改。
FORBIDDEN_PATTERNS: tuple[tuple[str, str], ...] = (
    (
        r"\bimport\s+(os|sys|sysconfig|socket|subprocess|shutil|pathlib|ctypes|importlib)\b",
        "不能 import 系统/网络/文件相关的模块",
    ),
    (
        r"\bfrom\s+(os|sys|socket|subprocess|shutil|pathlib|ctypes|importlib)\b",
        "不能 import 系统/网络/文件相关的模块",
    ),
    (r"\b(exec|eval|compile|__import__)\s*\(", "不能动态执行代码"),
    (r"__\w+__", "不能访问双下划线属性（Python 内部机制）"),
    (r"\b(urllib|requests|httpx|http\.client)\b", "不能发网络请求"),
)


#: 随仓库发布的 seccomp 允许表。放这儿而不是包内：它是部署配置，不是代码；
#: 找不到时（比如只装了 wheel）就不传这个参数，退回 Docker 自带的默认档。
SECCOMP_PROFILE = Path(__file__).resolve().parents[3] / "config" / "sandbox-seccomp.json"

#: 产物文件的限制。容器内的 /tmp 只有 16m，但真正的限制来自「上下文预算」：
#: 取回十个 1MB 的文件，用户拿到的是一堆他根本没要的东西。
MAX_FILES = 5
MAX_FILE_BYTES = 200_000


@dataclass(frozen=True, slots=True)
class SandboxFile:
    """从容器 /tmp 里取回的一个文件。"""

    name: str
    content: bytes

    @property
    def size(self) -> int:
        return len(self.content)


@dataclass(frozen=True, slots=True)
class SandboxResult:
    exit_code: int
    stdout: str
    stderr: str
    #: 产物文件。默认不收集（多一次 docker cp、多一个临时目录），需要时才开
    files: tuple[SandboxFile, ...] = ()

    @property
    def ok(self) -> bool:
        return self.exit_code == 0

    def summary(self) -> str:
        text = self.stdout.strip() or self.stderr.strip() or "（没有任何输出）"
        if len(text) <= MAX_OUTPUT:
            return text
        return f"{text[:MAX_OUTPUT]}\n…（输出被截断，共 {len(text)} 字符）"


def check_code(code: str) -> str:
    """静态检查。返回剥掉首尾空白的代码，不合法抛 ParamError（带可执行 hint）。"""
    cleaned = code.strip()
    if not cleaned:
        raise ParamError("代码为空", hint="给一段能直接跑的 Python，用 print 输出结果")
    if len(cleaned) > MAX_CODE:
        raise ParamError(
            f"代码太长（{len(cleaned)} 字符）",
            hint=f"压到 {MAX_CODE} 字符以内；只做这次计算需要的事",
        )
    # 先把合法的文件读写摘掉，再看剩下的有没有碰文件：不摘的话下面那条 open 规则
    # 会把「按提示写工作区/产物」也拦下来，模型会以为这些目录不可用。
    # 先摘 exec(open(...).read())（它含一个 open），再摘普通 open。
    # 占位符不能含 "open(" 也不能是 dunder（那两条规则会误伤它自己）
    rest = _ALLOWED_EXEC.sub("_run_file_()", cleaned)
    rest = _ALLOWED_OPEN.sub("_file_io_()", rest)
    if "open(" in rest:
        raise ParamError(
            "只能打开 /work、/output、/tmp 下的字面量路径",
            hint="需要跨轮保留的文件放 /work（如 open('/work/step.py')），"
            "一次性草稿放 /tmp，要交给用户的产物写 /output",
        )
    # 注意：只拿 rest 做检查，**执行用的仍然是原代码**——占位符是给正则看的。
    for pattern, reason in FORBIDDEN_PATTERNS:
        if re.search(pattern, rest):
            raise ParamError(
                f"这段代码被拒绝：{reason}",
                hint="只用 math / statistics / json / decimal / datetime 这些纯计算模块，"
                "结果用 print 输出",
            )
    return cleaned


#: 容器的安全参数。预热池与一次性容器共用同一份——两处各写一份，早晚会漂移，
#: 而漂移的那一份就是洞。网络单独拿出来：它是唯一可能被放开的闸。
LOCKDOWN_ARGS: tuple[str, ...] = (
    "--memory",
    "256m",
    "--pids-limit",
    "64",  # 防 fork 炸弹
    "--read-only",  # 根文件系统只读，写不出文件
    "--tmpfs",
    "/tmp:size=16m",  # noqa: S108 - 容器内的 /tmp，且限了大小
    "--cpus",
    "0.5",
    "--cap-drop",
    "ALL",  # 一个 capability 都不给：算账用不到任何特权
    "--security-opt",
    "no-new-privileges",  # 不给 setuid 提权的机会
)


def lockdown_args(*, network: bool = False, seccomp: Path | None = SECCOMP_PROFILE) -> list[str]:
    """容器的完整参数。``network`` 只给声明过要联网的技能用，模型跑代码永远是 False。

    ``seccomp`` 显式给路径时必须存在——配了却加载不了，docker 会直接拒绝启动容器，
    那还不如在这里报一句人话。默认档不存在（只装了 wheel）时静默跳过：
    退回 Docker 自带档，而不是让整个功能不可用。
    """
    args: list[str] = ["--network", "bridge" if network else "none", *LOCKDOWN_ARGS]
    if seccomp is not None and seccomp.exists():
        args.extend(["--security-opt", f"seccomp={seccomp}"])
    return args


class CodeRunner(Protocol):
    """能跑代码的东西。一次性容器和预热池都满足它，工具层不必知道是哪一个。"""

    #: 这个执行器能不能把容器里的文件带回来。池子的容器复用，带不回来。
    @property
    def supports_files(self) -> bool: ...

    #: 能不能挂跨轮工作区（/work）。挂载只能发生在容器启动时，池子做不到。
    @property
    def supports_workdir(self) -> bool: ...

    async def run(
        self,
        code: str,
        *,
        args: Sequence[str] = (),
        network: bool = False,
        collect: bool | None = None,
        mount: tuple[Path, str] | None = None,
        workdir: Path | None = None,
    ) -> SandboxResult: ...


#: 执行器签名：(命令, 标准输入, 超时秒) → (退出码, stdout, stderr)。
#: 抽出来是为了能在没有 Docker 的机器上测编排逻辑（真的跑容器是 CI/演示的事）。
Runner = Callable[[Sequence[str], str, float], Awaitable[tuple[int, str, str]]]


async def _run_process(argv: Sequence[str], stdin: str, deadline: float) -> tuple[int, str, str]:
    """deadline 是「最多跑几秒」。这个名字提醒调用方：它是兜底杀进程的硬限，不是建议值。"""
    process = await asyncio.create_subprocess_exec(
        *argv,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        out, err = await asyncio.wait_for(process.communicate(stdin.encode("utf-8")), deadline)
    except TimeoutError:
        process.kill()
        await process.wait()
        raise
    return (
        process.returncode or 0,
        out.decode("utf-8", "replace"),
        err.decode("utf-8", "replace"),
    )


#: 同时最多几个容器。每个容器 0.5 核、256M，四个并发就已经吃掉 2 核 1G；
#: 而这条工具的调用频率本该很低（只有「心算不可靠」时才用）。
MAX_CONCURRENT = 2


def _stdin_command(interpreter: str) -> list[str]:
    """把解释器启动命令拼成「从 stdin 读脚本」的形式。

    python 是 ``python -``；shell 要想让参数落进 ``$1``，必须带 ``-s --``
    （``bash -s`` 后面的第一个参数会被当成 ``$0``，那是很难发现的一类错位）。
    """
    if interpreter in ("bash", "sh"):
        return [interpreter, "-s", "--"]
    return [interpreter, "-"]


class DockerSandbox:
    """一次一个容器的执行器。容器参数就是安全边界，改之前先想清楚。

    并发用信号量卡住，而不是排队攒到内存里：模型连续调十次 run_python 时，
    我们希望它**变慢**，而不是把宿主机同时拉起十个容器。
    """

    def __init__(
        self,
        *,
        image: str = "python:3.13-slim",
        timeout: float = 5.0,
        runner: Runner = _run_process,
        max_concurrent: int = MAX_CONCURRENT,
        network: bool = False,
        collect: bool = False,
        seccomp: Path | None = SECCOMP_PROFILE,
        name_prefix: str = "autoparts-sandbox",
    ) -> None:
        self._image = image
        self._timeout = timeout
        self._runner = runner
        self._slots = asyncio.Semaphore(max_concurrent)
        self._network = network
        self._collect = collect
        self._seccomp = seccomp
        self._prefix = name_prefix
        self._counter = 0

    @property
    def supports_files(self) -> bool:
        return self._collect

    @property
    def supports_workdir(self) -> bool:
        return True

    def _next_name(self) -> str:
        """容器名带 pid：进程重启后同一个名字会撞车，容器就永远起不来。"""
        self._counter += 1
        return f"{self._prefix}-{os.getpid()}-{self._counter}"

    def argv(
        self,
        *args: str,
        name: str | None = None,
        output_dir: str | None = None,
        mount: tuple[Path, str] | None = None,
        workdir: Path | None = None,
        interpreter: str = "python",
    ) -> list[str]:
        """容器启动命令。``output_dir`` 给定时把宿主目录挂到 /output——产物通道。

        为什么用挂载而不是 `docker cp`：容器里的 /tmp 是 tmpfs，**容器一退出内容就没了**，
        拷都来不及（这条是被真机打脸发现的）。挂载的目录在容器退出后还在，直接读宿主即可，
        顺带省掉「拷完必须删容器」那套清理逻辑。
        """
        volumes: list[str] = []
        if output_dir:
            volumes.extend(["-v", f"{output_dir}:/output"])
        if mount is not None:
            # 只读挂载：技能脚本要读自己目录里的数据文件，但绝不能写回去
            host, target = mount
            volumes.extend(["-v", f"{host}:{target}:ro"])
        if workdir is not None:
            # 可写工作区：整块挂 /work 并把它设为工作目录。根文件系统仍然只读，
            # 可写的只有这一块——隔离强度不变，持久化的范围也说得很清楚。
            volumes.extend(["-v", f"{workdir}:{WORKSPACE_DIR}"])
        return [
            # 带 --name 才能超时后按名字把容器删掉：kill 掉的只是 docker 客户端,
            # 容器本身还在跑（死循环会一直跑下去）
            "docker",
            "run",
            "--rm",
            "--interactive",
            "--name",
            name or self._next_name(),
            *volumes,
            *(["-w", WORKSPACE_DIR] if workdir is not None else []),
            *lockdown_args(network=self._network, seccomp=self._seccomp),
            self._image,
            *_stdin_command(interpreter),
            *args,
        ]

    async def run(
        self,
        code: str,
        *,
        args: Sequence[str] = (),
        network: bool = False,
        collect: bool | None = None,
        mount: tuple[Path, str] | None = None,
        workdir: Path | None = None,
        interpreter: str = "python",
        deadline: float | None = None,
    ) -> SandboxResult:
        if network and not self._network:
            # 网络是构造期决定的：想联网就得建一个带网络的执行器，不能在这里临时放开
            raise BusinessError(
                "这个执行器没有网络权限",
                hint="需要联网的技能由装配层单独建一个带网络的沙箱",
            )
        wants_files = self._collect if collect is None else collect
        async with self._slots:
            # 一次性容器没有「复用」这回事：每次都冷启动，而这正是它的主要成本
            with record(reused=False, collect=wants_files) as stats:
                try:
                    result = await self._run_one(
                        code, args, wants_files, mount, workdir, interpreter, deadline
                    )
                except Exception:
                    # 计数后就抛：这里不处理任何异常，只是不能让它漏出指标
                    stats.failures += 1
                    raise
                if not result.ok:
                    stats.failures += 1
                return result

    async def _run_one(
        self,
        code: str,
        args: Sequence[str],
        collect: bool,
        mount: tuple[Path, str] | None = None,
        workdir: Path | None = None,
        interpreter: str = "python",
        deadline: float | None = None,
    ) -> SandboxResult:
        """执行一次。``collect`` 时多挂一个宿主目录并读回里面的文件。"""
        output_dir = tempfile.mkdtemp(prefix="autoparts-out-") if collect else None
        name = self._next_name()
        # 技能可以在 front-matter 里声明自己的超时：一次抓网页和一次算账不是同一个量级
        budget = self._timeout if deadline is None else deadline
        try:
            exit_code, out, err = await self._runner(
                self.argv(
                    *args,
                    name=name,
                    output_dir=output_dir,
                    mount=mount,
                    workdir=workdir,
                    interpreter=interpreter,
                ),
                code,
                budget,
            )
            files = _read_files(Path(output_dir), exit_code) if output_dir else ()
        except TimeoutError as exc:
            # 单独计入 timeouts：失败里混着超时和真错，而这两种的处置完全不同
            STATS.timeouts += 1
            await self._force_remove(name)
            raise BusinessError(
                f"沙箱执行超时（{budget:g} 秒）",
                hint="检查是否写了死循环；换个更小的计算范围再试",
            ) from exc
        except asyncio.CancelledError:
            # 用户断开/请求取消：同样要收尾，否则死循环容器留在宿主上继续跑
            await self._force_remove(name)
            raise
        except FileNotFoundError as exc:
            raise InfrastructureError(
                "沙箱不可用：本机没有 docker",
                hint="不降级到直接执行代码（那等于把宿主交出去）；改用工具数据或手工估算，"
                "并说明无法精确计算",
            ) from exc
        finally:
            if output_dir:
                shutil.rmtree(output_dir, ignore_errors=True)
        return SandboxResult(exit_code=exit_code, stdout=out, stderr=err, files=files)

    async def _force_remove(self, name: str) -> None:
        """按名字删容器。``_run_process`` 超时只杀了 docker 客户端，容器还在跑。"""
        try:
            await self._runner(["docker", "rm", "--force", name], "", self._timeout)
        except (FileNotFoundError, TimeoutError, OSError) as exc:
            # 删不掉不该掩盖真正的错误（超时/取消）
            logger.warning("删除沙箱容器 %s 失败：%s", name, exc)

    async def health_check(self) -> bool:
        """一次性容器没有「常驻」的东西可探，能探的只有 daemon 还活着。"""
        try:
            code, _, _ = await self._runner(
                ["docker", "version", "--format", "{{.Server.Version}}"], "", self._timeout
            )
        except (FileNotFoundError, TimeoutError, OSError):
            return False
        return code == 0


def _read_files(directory: Path, exit_code: int) -> tuple[SandboxFile, ...]:
    """把拷回来的文件读进内存。只收普通文件，按名字排序保证结果稳定。

    代码失败（``exit_code != 0``）时仍然返回文件：脚本可能写了半份报告就挂了，
    半份报告对排查比「什么都没有」有用得多。
    """
    found: list[SandboxFile] = []
    for path in sorted(directory.rglob("*")):
        if not path.is_file() or path.is_symlink():
            continue
        if len(found) >= MAX_FILES:
            break
        try:
            content = path.read_bytes()[:MAX_FILE_BYTES]
        except OSError as exc:
            logger.warning("读不出产物 %s：%s", path.name, exc)
            continue
        found.append(SandboxFile(name=path.name, content=content))
    return tuple(found)


def sandbox_tool(
    sandbox: CodeRunner,
    *,
    artifacts: ArtifactStore | None = None,
    workspace_dir: Callable[[], Path] | None = None,
) -> BaseTool:
    """造一个 run_python 工具。只在显式开启沙箱时注册。

    给了 ``artifacts`` 就把容器 /tmp 里的产物收进产物库：模型在沙箱里写出的 CSV/图，
    用户得能下载，否则「我生成了一个文件」只是一句话。
    """

    @tool("run_python")
    async def run_python(code: str) -> str:
        """在隔离沙箱里跑一段 Python 做精确计算（加权平均、取整、汇率换算等）。

        只有「心算不可靠」时才用：数据必须来自工具返回，代码里直接写成字面量。
        不能联网、不能 import 系统模块；结果用 print 输出。
        需要给用户一个文件时写到 /output 下（如 /output/result.csv），它会被自动收进产物库；
        /tmp 是一次性草稿，容器退出即丢。
        /work 是跨轮保留的工作区：用 write_workspace_file 写进去的脚本，
        下次 run_python 还在，可以 exec(open('/work/steps/step1.py').read())。
        """
        checked = check_code(code)
        # 池子的容器是复用的，取不了文件：那种情况下 run_python 就只回文本
        wants_files = artifacts is not None and sandbox.supports_files
        result = await sandbox.run(
            checked,
            collect=wants_files,
            workdir=(
                workspace_dir() if workspace_dir is not None and sandbox.supports_workdir else None
            ),
        )
        if not result.ok:
            raise BusinessError(
                f"代码执行失败（退出码 {result.exit_code}）",
                hint=f"看错误信息再改一次：{result.stderr.strip()[:300] or '（无输出）'}",
            )
        summary = result.summary()
        if artifacts is None or not result.files:
            return summary
        saved = [
            artifacts.put(item.name, media_type_of(item.name), item.content)
            for item in result.files
        ]
        lines = "、".join(f"{item.filename}（{_kb(item.size)}）" for item in saved)
        return f"{summary}\n\n产物已保存：{lines}。用户可以在产物卡片里下载。"

    return run_python


def media_type_of(filename: str) -> str:
    """按扩展名猜媒体类型。猜不到就给 octet-stream——宁可让浏览器下载，也别假装能显示。"""
    suffix = Path(filename).suffix.lower()
    return {
        ".csv": "text/csv; charset=utf-8",
        ".md": "text/markdown; charset=utf-8",
        ".txt": "text/plain; charset=utf-8",
        ".json": "application/json; charset=utf-8",
        ".html": "text/html; charset=utf-8",
        ".png": "image/png",
        ".svg": "image/svg+xml",
        ".pdf": "application/pdf",
    }.get(suffix, "application/octet-stream")


def _kb(size: int) -> str:
    return f"{size / 1024:.1f} KB" if size >= 1024 else f"{size} B"
