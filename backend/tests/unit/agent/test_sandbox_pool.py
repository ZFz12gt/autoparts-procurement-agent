"""预热池：复用容器、超时销毁、上限回收。

重点不是「跑得对不对」（那是 docker 的事），而是**什么时候死**：超时的容器必须销毁，
复用够了的必须换新的——「看起来还能用」的容器是最难查的那类问题。
"""

from __future__ import annotations

import asyncio
import os
from collections.abc import Sequence

import pytest

from autoparts.agent.sandbox import LOCKDOWN_ARGS
from autoparts.agent.sandbox_pool import SandboxPool
from autoparts.shared.errors import BusinessError, InfrastructureError, ParamError


class FakeDocker:
    """记录收到的命令；可配置第几次 exec 超时。"""

    def __init__(
        self, *, fail_at: int | None = None, missing: bool = False, delay: float = 0.0
    ) -> None:
        self.calls: list[list[str]] = []
        self.fail_at = fail_at
        self.missing = missing
        self.delay = delay
        self.started = 0
        self.execs = 0
        self.running = 0
        self.peak = 0

    async def __call__(
        self, argv: Sequence[str], stdin: str, _deadline: float
    ) -> tuple[int, str, str]:
        if self.missing:
            raise FileNotFoundError("docker")
        self.running += 1
        self.peak = max(self.peak, self.running)
        if self.delay:
            await asyncio.sleep(self.delay)
        self.running -= 1
        self.calls.append(list(argv))
        if argv[0] == "docker" and argv[1] == "run":
            self.started += 1
            return 0, f"container-{self.started}", ""
        if argv[1] == "exec":
            self.execs += 1
            if self.fail_at is not None and self.execs == self.fail_at:
                raise TimeoutError
            return 0, f"echo:{stdin}", ""
        return 0, "", ""

    def commands(self, verb: str) -> list[list[str]]:
        return [call for call in self.calls if len(call) > 1 and call[1] == verb]


def pool(docker: FakeDocker, **kwargs: object) -> SandboxPool:
    return SandboxPool(runner=docker, **kwargs)  # type: ignore[arg-type]


async def test_first_run_starts_a_container_and_the_second_reuses_it() -> None:
    docker = FakeDocker()
    subject = pool(docker)

    await subject.run("print(1)")
    await subject.run("print(2)")

    assert len(docker.commands("run")) == 1  # 只起了一次容器
    assert len(docker.commands("exec")) == 2  # 复用了它


async def test_warm_prepares_a_container_before_the_first_call() -> None:
    """预热的意义就是把容器创建挪出用户等待。

    断言 ``started`` 不变是关键：预热是在启动时做的，那时没有请求上下文，容器落在
    匿名桶里；如果接单时不去认领它们，真实用户仍然要等一次冷启动，而那些预热容器
    会空转一小时——“开了预热池反而更慢”。
    """
    docker = FakeDocker()
    subject = pool(docker, size=2)

    await subject.warm()

    assert docker.started == 2
    assert subject.idle() == 2

    await subject.run("print(1)")
    assert len(docker.commands("exec")) == 1
    assert docker.started == 2  # 用的是预热好的那个，没有新起容器


async def test_container_flags_are_the_same_lockdown() -> None:
    """两条执行路径共用一份参数：各写一份早晚会漂移，漂移的那份就是洞。"""
    docker = FakeDocker()
    await pool(docker).run("print(1)")

    started = docker.commands("run")[0]
    for flag in LOCKDOWN_ARGS:
        assert flag in started
    assert started[-2:] == ["sleep", "3600"]


async def test_timeout_destroys_the_container() -> None:
    """被杀掉的 exec 可能在容器里留半死进程；宁可重新起一个干净的。"""
    docker = FakeDocker(fail_at=1)
    subject = pool(docker)

    with pytest.raises(BusinessError):
        await subject.run("while True: pass")

    assert subject.snapshot() == []  # 坏掉的容器直接移出池子，不留在里面装样子
    assert docker.commands("rm")  # 销毁过

    await subject.run("print(1)")  # 下一次仍然能跑（会新起一个）
    assert len(docker.commands("run")) == 2


async def test_container_is_recycled_after_max_uses() -> None:
    docker = FakeDocker()
    subject = pool(docker, max_uses=2)

    await subject.run("print(1)")
    await subject.run("print(2)")

    assert docker.commands("rm")  # 到了复用上限就换新的
    assert subject.snapshot() == []


async def test_close_destroys_everything() -> None:
    docker = FakeDocker()
    subject = pool(docker, size=2)
    await subject.warm()

    await subject.close()

    assert len(docker.commands("rm")) == 2
    assert subject.snapshot() == []

    with pytest.raises(InfrastructureError):
        await subject.run("print(1)")


async def test_missing_docker_does_not_fall_back_to_the_host() -> None:
    with pytest.raises(InfrastructureError) as excinfo:
        await pool(FakeDocker(missing=True)).run("print(1)")

    assert "不降级" in str(excinfo.value.to_dict()["hint"])


def test_dangerous_code_is_rejected_before_docker_is_touched() -> None:
    """静态检查在池子前面，所以危险代码连容器都不会碰。"""
    docker = FakeDocker()

    with pytest.raises(ParamError):
        asyncio.run(pool(docker).run("import os"))

    assert docker.calls == []


async def test_concurrency_never_exceeds_the_pool_size() -> None:
    """六个请求同时进来，池子只允许两个同时跑——变慢，而不是把宿主拉起一堆容器。"""
    docker = FakeDocker(delay=0.01)
    subject = pool(docker, size=2)

    await asyncio.gather(*(subject.run("print(1)") for _ in range(6)))

    assert docker.peak == 2
    assert docker.started <= 2
    assert docker.execs == 6


async def test_ok_result_is_returned_as_is() -> None:
    result = await pool(FakeDocker()).run("print(1)")

    assert result.ok
    assert result.stdout == "echo:print(1)"


# ---------------------------------------------------------------- 按用户隔离


async def test_each_user_gets_its_own_container() -> None:
    """复用的容器 /tmp 里会留残留：技能脚本能读文件，所以不同用户不共用容器。"""
    docker = FakeDocker()
    subject = pool(docker)

    await subject.run("print(1)", user="alice")
    await subject.run("print(2)", user="bob")

    assert docker.started == 2
    alice = "autoparts-sandbox-u{}-".format(abs(hash("alice")) % 1000)
    bob = "autoparts-sandbox-u{}-".format(abs(hash("bob")) % 1000)
    names = [container.name for container in subject.snapshot()]
    # 名字里带 pid：上一轮进程留下的同名容器会让 docker run 报冲突
    assert names[0].startswith(alice) and names[1].startswith(bob)
    assert str(os.getpid()) in names[0]


async def test_the_same_user_reuses_its_container() -> None:
    docker = FakeDocker()
    subject = pool(docker)

    await subject.run("print(1)", user="alice")
    await subject.run("print(2)", user="alice")

    assert docker.started == 1
    assert docker.execs == 2


async def test_user_comes_from_the_request_scope_by_default() -> None:
    from autoparts.agent.request_scope import use_user

    docker = FakeDocker()
    subject = pool(docker)

    with use_user("alice"):
        await subject.run("print(1)")
    with use_user("alice"):
        await subject.run("print(2)")
    with use_user("bob"):
        await subject.run("print(3)")

    assert docker.started == 2  # alice 一个、bob 一个


async def test_anonymous_runs_share_one_bucket() -> None:
    docker = FakeDocker()
    subject = pool(docker)

    await subject.run("print(1)")
    await subject.run("print(2)")

    assert docker.started == 1


def test_scope_is_restored_after_the_request() -> None:
    """漏恢复会让下一个请求顶着别人的身份跑。"""
    from autoparts.agent.request_scope import current_user, use_user

    with use_user("alice"):
        assert current_user() == "alice"
    assert current_user() == ""


def test_health_check_can_target_one_user() -> None:
    import asyncio

    docker = FakeDocker()
    subject = pool(docker)
    asyncio.run(subject.run("print(1)", user="alice"))
    asyncio.run(subject.run("print(2)", user="bob"))

    assert asyncio.run(subject.health_check("alice")) == 0
    assert len(subject.snapshot()) == 2


async def test_timeout_is_counted_separately_from_failure() -> None:
    """超时和真错混在一个 failures 里，就没法回答「是不是容器太慢」。"""
    from autoparts.agent import sandbox_stats

    before = sandbox_stats.STATS.timeouts
    docker = FakeDocker(fail_at=1)

    with pytest.raises(BusinessError):
        await pool(docker).run("while True: pass")

    assert sandbox_stats.STATS.timeouts == before + 1


class GoneDocker(FakeDocker):
    """第一个容器在两次 exec 之间消失（sleep 到期 / 被外部 rm）。"""

    def __init__(self) -> None:
        super().__init__()
        self._gone = False

    async def __call__(
        self, argv: Sequence[str], stdin: str, _deadline: float
    ) -> tuple[int, str, str]:
        if list(argv)[1] == "exec" and not self._gone:
            self._gone = True
            self.execs += 1
            self.calls.append(list(argv))
            return 1, "", "Error response from daemon: No such container: gone"
        return await super().__call__(argv, stdin, _deadline)


async def test_missing_container_is_retried_transparently() -> None:
    """容器没了不是「用户代码失败」：换一个重跑，模型不该被引去改代码。"""
    docker = GoneDocker()
    subject = pool(docker)

    result = await subject.run("print(1)")

    assert result.ok is True
    assert "echo:" in result.stdout
    assert docker.started == 2  # 换了一个干净的容器
    assert any(call[1] == "rm" for call in docker.calls)
    assert all(container.usable for container in subject.snapshot())
