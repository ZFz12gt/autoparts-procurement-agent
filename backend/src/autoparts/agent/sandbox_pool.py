"""预热池：把「起容器」的固定开销挪出用户等待。

一段 `print(2**10)` 在裸 `docker run` 上要 0.4–0.8 秒，其中绝大多数花在创建容器上，
真正算数只用几毫秒。用户盯着一个「正在计算」的卡片等半秒，产品上就是「这系统有点卡」。

做法：预先跑起 N 个**空转容器**（`sleep`），每次执行只 `docker exec -i python -`，
把代码从标准输入喂进去。同样是进程级隔离、同样一套 LOCKDOWN_ARGS——区别只在于
容器是复用的。这样省掉的只有容器创建，Python 解释器仍然是每次新起（必须如此：
复用解释器等于让上一次的变量、模块状态漏到下一次）。

五个状态，什么时候死写得明明白白：

```
created ──start──> ready ──acquire──> busy ──ok──────> ready（用完次数则销毁）
                     ^                  │
                     └──────────────────┴──timeout/error──> broken ──> 销毁并补一个新的
```

**超时就销毁**，不复用：被杀掉的 exec 可能在容器里留下半死进程或占着临时文件，
「看起来还能用」的容器是最难查的那类问题。宁可多花 0.5 秒重启一个干净的。
"""

from __future__ import annotations

import asyncio
import os
from collections.abc import Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path

from ..shared.errors import BusinessError, InfrastructureError
from ..shared.log import get_logger
from .request_scope import ANONYMOUS, current_user
from .sandbox import SECCOMP_PROFILE, SandboxResult, check_code, lockdown_args
from .sandbox import Runner as Runner
from .sandbox_stats import STATS, record

__all__ = ["ContainerState", "PooledContainer", "SandboxPool"]

logger = get_logger(__name__)

#: 池子默认多大。每个容器 0.5 核 256M，两个已经够覆盖「偶尔算一次」的用量。
DEFAULT_POOL_SIZE = 2

#: 一个容器最多接多少次活。复用太多次会攒下临时文件和僵尸子进程；
#: 换一个新的只要 0.5 秒，不值得为省这 0.5 秒去赌。
DEFAULT_MAX_USES = 20

#: 空转容器活多久（秒）。比一次会话长、比一天短：进程挂了也不会留一堆尸体。
IDLE_SECONDS = 3600


class ContainerState(StrEnum):
    CREATED = "created"
    READY = "ready"
    BUSY = "busy"
    BROKEN = "broken"
    CLOSED = "closed"


class _ContainerGoneError(Exception):
    """``docker exec`` 时容器已经不在了（sleep 到期、被外部 rm、docker 重启）。"""


#: docker 在容器不存在时的英文原话。用字串判断是因为 exec 只能从 stderr 读原因。
_GONE_MARKERS = ("No such container", "is not running", "cannot exec in a stopped")


def _container_gone(stderr: str) -> bool:
    return any(marker in stderr for marker in _GONE_MARKERS)


@dataclass
class PooledContainer:
    name: str
    state: ContainerState = ContainerState.CREATED
    uses: int = 0
    #: 仅供测试观测：最近一次失败原因
    last_error: str = field(default="")

    @property
    def usable(self) -> bool:
        return self.state is ContainerState.READY


class SandboxPool:
    """预热容器池。接口与 ``DockerSandbox`` 一致（``run(code)``），可以互换。"""

    def __init__(
        self,
        *,
        image: str = "python:3.13-slim",
        timeout: float = 5.0,
        runner: Runner,
        size: int = DEFAULT_POOL_SIZE,
        max_uses: int = DEFAULT_MAX_USES,
        name_prefix: str = "autoparts-sandbox",
        seccomp: Path | None = SECCOMP_PROFILE,
    ) -> None:
        self._image = image
        self._timeout = timeout
        self._runner = runner
        self._size = max(size, 1)
        self._max_uses = max(max_uses, 1)
        self._prefix = name_prefix
        self._seccomp = seccomp
        # 按用户分桶：复用的 /tmp 里的残留可能被技能脚本读到（模型代码被白名单挡了，
        # 技能脚本没有），所以不同用户不共用容器。
        self._by_user: dict[str, list[PooledContainer]] = {}
        self._slots = asyncio.Semaphore(self._size)
        self._counter = 0
        self._closed = False

    @property
    def supports_workdir(self) -> bool:
        """池子的容器起好了就不会再重启，/work 挂不进去。"""
        return False

    @property
    def supports_files(self) -> bool:
        """复用的容器不能取回产物：那会把它变成一次性容器，池子就没意义了。"""
        return False

    # ------------------------------------------------------------ 观测

    def snapshot(self) -> list[PooledContainer]:
        """当前池子的状态（所有用户）。给测试和排障用，不参与调度。"""
        return [item for bucket in self._by_user.values() for item in bucket]

    def idle(self) -> int:
        return sum(1 for container in self.snapshot() if container.usable)

    def _bucket(self, user: str) -> list[PooledContainer]:
        return self._by_user.setdefault(user, [])

    # ------------------------------------------------------------ 生命周期

    async def warm(self, user: str = ANONYMOUS) -> None:
        """预起容器。应用启动时调；起不来只记日志，不影响主流程。"""
        for _ in range(self._size):
            try:
                await self._start(user, claim=False)
            except (InfrastructureError, BusinessError) as exc:
                logger.warning("预热沙箱容器失败：%s", exc.message)
            except OSError as exc:
                logger.warning("预热沙箱容器失败：%s", exc)

    async def health_check(self, user: str | None = None) -> int:
        """探活每个容器，坏的销毁。返回销毁了几个。

        docker daemon 卡住时，容器看起来还在（`ps` 有它），但 `exec` 会一直超时。
        与其等用户撞上，不如每 30 秒自己探一次——探活成本是一次 `exec true`。
        """
        broken = 0
        targets = self._bucket(user) if user is not None else self.snapshot()
        for container in list(targets):
            try:
                code, _, _ = await self._runner(
                    ["docker", "exec", container.name, "true"], "", self._timeout
                )
            except (FileNotFoundError, TimeoutError, OSError) as exc:
                await self._reap(container, f"探活失败：{exc}")
                broken += 1
                continue
            if code != 0:
                await self._reap(container, f"探活退出码 {code}")
                broken += 1
        return broken

    async def close(self) -> None:
        """销毁全部容器。进程退出、容器重启前调用。"""
        self._closed = True
        for container in self.snapshot():
            await self._destroy(container)
        self._by_user.clear()

    # ------------------------------------------------------------ 执行

    async def run(
        self,
        code: str,
        *,
        args: Sequence[str] = (),
        network: bool = False,
        collect: bool | None = None,
        mount: tuple[Path, str] | None = None,
        workdir: Path | None = None,
        user: str | None = None,
    ) -> SandboxResult:
        if workdir is not None:
            # 池子的容器起好了就不再重启，/work 挂不进去
            raise InfrastructureError(
                "预热池不支持工作区",
                hint="需要跨轮改文件的场景用一次性容器（run_python 默认就是）",
            )
        if mount is not None:
            # 复用的容器不重新启动，挂载加不进去；技能脚本因此走独立容器
            raise InfrastructureError(
                "预热池不支持挂载目录",
                hint="需要读技能资源文件的场景用一次性容器",
            )
        if collect:
            # 池子里的容器是复用的：取文件会把它变成一次性容器，那就不是池子了
            raise InfrastructureError(
                "预热池不支持取回产物",
                hint="要产出文件的场景请用一次性容器（collect 由装配层决定）",
            )
        if network:
            raise InfrastructureError(
                "预热池的容器没有网络权限",
                hint="需要联网的技能用独立容器执行",
            )
        checked = check_code(code)
        owner = current_user() if user is None else user
        async with self._slots:
            container, reused = await self._take(owner)
            with record(reused=reused, collect=False) as stats:
                try:
                    result = await self._exec(container, checked, args)
                except _ContainerGoneError:
                    # 预热容器 sleep 到期或被外部清掉：换一个再跑一次。
                    # 不能把它当成「用户代码失败」——模型改代码也修不好一个不存在的容器。
                    logger.info("预热容器已消失，换一个重试")
                    container, _ = await self._take(owner)
                    result = await self._exec(container, checked, args)
                except Exception:
                    # 计数后就抛：这里不处理任何异常，只是不能让它漏出指标
                    stats.failures += 1
                    raise
                if not result.ok:
                    stats.failures += 1
                return result

    async def _take(self, user: str) -> tuple[PooledContainer, bool]:
        """取一个能用的容器，同时告诉调用方这是复用还是新建（指标要区分）。"""
        for container in self._bucket(user):
            if container.usable:
                container.state = ContainerState.BUSY
                return container, True
        if user:
            # 预热是在启动时做的，那时没有请求上下文，容器只能落进匿名桶。
            # 不在这里认领的话，每个真实用户仍然要付一次冷启动，而那批预热容器
            # 会空转到 IDLE_SECONDS 自行退出——「开了预热池反而更慢」。
            # 认领是安全的：匿名桶里的容器从没执行过任何代码。
            anonymous = self._bucket(ANONYMOUS)
            for container in anonymous:
                if container.usable:
                    container.state = ContainerState.BUSY
                    anonymous.remove(container)
                    self._bucket(user).append(container)
                    return container, True
        return await self._start(user, claim=True), False

    async def _start(self, user: str, *, claim: bool) -> PooledContainer:
        if self._closed:
            raise InfrastructureError("沙箱池已关闭", hint="这是服务停止中的状态；重启服务后再试")
        self._counter += 1
        suffix = f"-u{abs(hash(user)) % 1000}" if user else ""
        # 名字带 pid：上一轮进程留下的同名容器会让 docker run 直接报冲突，
        # 重启后整个沙箱都用不了
        container = PooledContainer(name=f"{self._prefix}{suffix}-{os.getpid()}-{self._counter}")
        # 先登记再启动：启动失败时它还在桶里，能被 _reap 清掉，不会漏一个容器
        self._bucket(user).append(container)
        argv = [
            "docker",
            "run",
            "--detach",
            "--rm",
            "--name",
            container.name,
            *lockdown_args(seccomp=self._seccomp),
            self._image,
            "sleep",
            str(IDLE_SECONDS),
        ]
        try:
            code_, out, err = await self._runner(argv, "", self._timeout * 2)
        except FileNotFoundError as exc:
            container.state = ContainerState.BROKEN
            self._discard(container)
            raise InfrastructureError(
                "沙箱不可用：本机没有 docker",
                hint="不降级到直接执行代码（那等于把宿主交出去）；改用工具数据或手工估算，"
                "并说明无法精确计算",
            ) from exc
        if code_ != 0:
            container.state = ContainerState.BROKEN
            container.last_error = (err or out).strip()[:300]
            self._discard(container)
            raise InfrastructureError(
                f"沙箱容器启动失败（退出码 {code_}）",
                hint=f"看 docker 输出：{container.last_error or '（无输出）'}",
            )
        # 预热出来的容器留在 READY 等下一个调用；临时起的那种由调用方直接拿去用
        container.state = ContainerState.BUSY if claim else ContainerState.READY
        return container

    async def _exec(
        self, container: PooledContainer, code: str, args: Sequence[str]
    ) -> SandboxResult:
        argv = ["docker", "exec", "--interactive", container.name, "python", "-", *args]
        try:
            exit_code, out, err = await self._runner(argv, code, self._timeout)
        except TimeoutError as exc:
            STATS.timeouts += 1
            await self._reap(container, "超时")
            raise BusinessError(
                f"沙箱执行超时（{self._timeout} 秒）",
                hint="检查是否写了死循环；换个更小的计算范围再试",
            ) from exc
        except FileNotFoundError as exc:
            await self._reap(container, "docker 消失")
            raise InfrastructureError(
                "沙箱不可用：本机没有 docker",
                hint="不降级到直接执行代码（那等于把宿主交出去）；改用工具数据或手工估算，"
                "并说明无法精确计算",
            ) from exc
        except OSError as exc:  # 容器在两次 exec 之间死掉
            await self._reap(container, str(exc))
            raise InfrastructureError(
                "沙箱容器已失效", hint="再调一次会重新起一个容器；连续失败就说明 docker 出了问题"
            ) from exc

        container.uses += 1
        if _container_gone(err):
            # 非零退出码不一定是用户代码的问题：容器已经不在了，重试也白搭
            await self._reap(container, "容器已消失")
            raise _ContainerGoneError()
        if container.uses >= self._max_uses:
            await self._reap(container, "达到复用上限")
        else:
            container.state = ContainerState.READY
        return SandboxResult(exit_code=exit_code, stdout=out, stderr=err)

    # ------------------------------------------------------------ 回收

    async def _reap(self, container: PooledContainer, reason: str) -> None:
        container.state = ContainerState.BROKEN
        container.last_error = reason
        logger.info("回收沙箱容器 %s：%s", container.name, reason)
        await self._destroy(container)
        self._discard(container)

    def _discard(self, container: PooledContainer) -> None:
        """从所有桶里摘掉它。用 remove 而非按用户索引：空桶要顺手清掉，免得越攒越多。"""
        for user, bucket in list(self._by_user.items()):
            if container in bucket:
                bucket.remove(container)
            if not bucket:
                self._by_user.pop(user, None)

    async def _destroy(self, container: PooledContainer) -> None:
        try:
            await self._runner(["docker", "rm", "--force", container.name], "", self._timeout)
        except (FileNotFoundError, TimeoutError, OSError) as exc:
            # 清不掉不该掩盖真正的错误：容器有 IDLE_SECONDS 上限，自己也会退出
            logger.warning("删除沙箱容器 %s 失败：%s", container.name, exc)
        finally:
            if container.state is not ContainerState.CLOSED:
                container.state = ContainerState.CLOSED
