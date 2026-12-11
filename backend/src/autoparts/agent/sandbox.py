"""代码沙箱：让模型算账，但别让它碰宿主。

什么时候需要它：模型偶尔要做一次真实计算（加权平均、汇率换算、按箱规取整）。
让它「心算」的结果没法验证，而跑一段代码是确定的。但「跑代码」也是把系统交给模型，
所以这里的默认设置很保守。

四道闸，缺一不可：
1. **默认关闭**（``SANDBOX_ENABLED``）。能力默认开着的系统，早晚会有人被它咬到。
2. **静态白名单**：禁 import 危险模块、禁文件读写、禁 exec/eval/dunder。挡不住特意构造的
   攻击，但它能挡住「顺手写了一段读文件的代码」——这才是实际发生率最高的那类。
3. **容器隔离**：``--network none --memory 256m --pids-limit 64 --read-only``、
   ``--cap-drop ALL``、``--security-opt no-new-privileges``，
   按能力裁剪，而不是按黑名单。
4. **超时 + 输出截断**：死循环要能被杀掉，输出不能把上下文塞满。

Docker 不存在时怎么办：**不降级到子进程**。宿主上直接 exec 模型给的代码是安全灾难，
宁可报「沙箱不可用」，让模型换个办法。
"""

from __future__ import annotations

import asyncio
import re
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from typing import Protocol

from langchain_core.tools import BaseTool, tool

from ..shared.errors import BusinessError, InfrastructureError, ParamError
from ..shared.log import get_logger

__all__ = [
    "FORBIDDEN_PATTERNS",
    "LOCKDOWN_ARGS",
    "CodeRunner",
    "DockerSandbox",
    "SandboxResult",
    "check_code",
    "sandbox_tool",
]

logger = get_logger(__name__)

#: 代码长度上限：沙箱里跑一段几百行的脚本不是「算账」，那是开发。
MAX_CODE = 4000

#: 输出上限：超出部分截断，并明确告诉模型「后面还有」。
MAX_OUTPUT = 2000

#: 静态检查。写成 (正则, 人话原因) —— 报错要能让模型知道怎么改。
FORBIDDEN_PATTERNS: tuple[tuple[str, str], ...] = (
    (r"\bimport\s+(os|sys|sysconfig|socket|subprocess|shutil|pathlib|ctypes|importlib)\b",
     "不能 import 系统/网络/文件相关的模块"),
    (r"\bfrom\s+(os|sys|socket|subprocess|shutil|pathlib|ctypes|importlib)\b",
     "不能 import 系统/网络/文件相关的模块"),
    (r"\b(open|exec|eval|compile|__import__)\s*\(", "不能读写文件或动态执行代码"),
    (r"__\w+__", "不能访问双下划线属性（Python 内部机制）"),
    (r"\b(urllib|requests|httpx|http\.client)\b", "不能发网络请求"),
)


@dataclass(frozen=True, slots=True)
class SandboxResult:
    exit_code: int
    stdout: str
    stderr: str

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
    for pattern, reason in FORBIDDEN_PATTERNS:
        if re.search(pattern, cleaned):
            raise ParamError(
                f"这段代码被拒绝：{reason}",
                hint="只用 math / statistics / json / decimal / datetime 这些纯计算模块，"
                "结果用 print 输出",
            )
    return cleaned


#: 容器的安全参数。预热池与一次性容器共用同一份——两处各写一份，早晚会漂移，
#: 而漂移的那一份就是洞。网络单独拿出来：它是唯一可能被放开的闸。
LOCKDOWN_ARGS: tuple[str, ...] = (
    "--memory", "256m",
    "--pids-limit", "64",  # 防 fork 炸弹
    "--read-only",  # 根文件系统只读，写不出文件
    "--tmpfs", "/tmp:size=16m",  # noqa: S108 - 容器内的 /tmp，且限了大小
    "--cpus", "0.5",
    "--cap-drop", "ALL",  # 一个 capability 都不给：算账用不到任何特权
    "--security-opt", "no-new-privileges",  # 不给 setuid 提权的机会
)


def lockdown_args(*, network: bool = False) -> list[str]:
    """容器的完整参数。``network`` 只给声明过要联网的技能用，模型跑代码永远是 False。"""
    return ["--network", "bridge" if network else "none", *LOCKDOWN_ARGS]


class CodeRunner(Protocol):
    """能跑代码的东西。一次性容器和预热池都满足它，工具层不必知道是哪一个。"""

    async def run(
        self, code: str, *, args: Sequence[str] = (), network: bool = False
    ) -> SandboxResult: ...


#: 执行器签名：(命令, 标准输入, 超时秒) → (退出码, stdout, stderr)。
#: 抽出来是为了能在没有 Docker 的机器上测编排逻辑（真的跑容器是 CI/演示的事）。
Runner = Callable[[Sequence[str], str, float], Awaitable[tuple[int, str, str]]]


async def _run_process(
    argv: Sequence[str], stdin: str, deadline: float
) -> tuple[int, str, str]:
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
    ) -> None:
        self._image = image
        self._timeout = timeout
        self._runner = runner
        self._slots = asyncio.Semaphore(max_concurrent)
        self._network = network

    def argv(self, *args: str) -> list[str]:
        return [
            "docker", "run", "--rm", "--interactive",
            *lockdown_args(network=self._network),
            self._image, "python", "-", *args,
        ]

    async def run(
        self, code: str, *, args: Sequence[str] = (), network: bool = False
    ) -> SandboxResult:
        if network and not self._network:
            # 网络是构造期决定的：想联网就得建一个带网络的执行器，不能在这里临时放开
            raise BusinessError(
                "这个执行器没有网络权限",
                hint="需要联网的技能由装配层单独建一个带网络的沙箱",
            )
        async with self._slots:
            return await self._run_one(code, args)

    async def _run_one(self, code: str, args: Sequence[str] = ()) -> SandboxResult:
        try:
            exit_code, out, err = await self._runner(self.argv(*args), code, self._timeout)
        except TimeoutError as exc:
            raise BusinessError(
                f"沙箱执行超时（{self._timeout} 秒）",
                hint="检查是否写了死循环；换个更小的计算范围再试",
            ) from exc
        except FileNotFoundError as exc:
            raise InfrastructureError(
                "沙箱不可用：本机没有 docker",
                hint="不降级到直接执行代码（那等于把宿主交出去）；改用工具数据或手工估算，并说明无法精确计算",
            ) from exc
        return SandboxResult(exit_code=exit_code, stdout=out, stderr=err)


def sandbox_tool(sandbox: CodeRunner) -> BaseTool:
    """造一个 run_python 工具。只在显式开启沙箱时注册。"""

    @tool("run_python")
    async def run_python(code: str) -> str:
        """在隔离沙箱里跑一段 Python 做精确计算（加权平均、取整、汇率换算等）。

        只有「心算不可靠」时才用：数据必须来自工具返回，代码里直接写成字面量。
        不能读写文件、不能联网、不能 import 系统模块；结果用 print 输出。
        """
        checked = check_code(code)
        result = await sandbox.run(checked)
        if not result.ok:
            raise BusinessError(
                f"代码执行失败（退出码 {result.exit_code}）",
                hint=f"看错误信息再改一次：{result.stderr.strip()[:300] or '（无输出）'}",
            )
        return result.summary()

    return run_python
