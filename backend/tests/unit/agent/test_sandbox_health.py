"""沙箱探活：坏了要自己发现，但别每次提问都探一遍。"""

from __future__ import annotations

import pytest

from autoparts.agent.harness.sandbox_health import SandboxHealthMiddleware


class Probe:
    def __init__(self, result: object = 0) -> None:
        self.result = result
        self.calls = 0

    async def health_check(self) -> object:
        self.calls += 1
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


def clock() -> dict[str, float]:
    return {"now": 100.0}


async def run_turn(middleware: SandboxHealthMiddleware) -> None:
    await middleware.abefore_agent({}, None)


async def test_probes_once_per_interval() -> None:
    probe = Probe()
    tick = clock()
    middleware = SandboxHealthMiddleware(probe, interval=30.0, clock=lambda: tick["now"])

    await run_turn(middleware)
    await run_turn(middleware)
    tick["now"] += 31
    await run_turn(middleware)

    assert probe.calls == 2  # 每个回合都探一次等于给每次提问加一次 docker 往返


async def test_broken_containers_mark_unhealthy() -> None:
    middleware = SandboxHealthMiddleware(Probe(result=2), interval=0)

    await run_turn(middleware)

    assert middleware.healthy is False


async def test_probe_exception_does_not_break_the_turn() -> None:
    """沙箱是增强能力：探活挂了要降级，不能让整轮对话中断。"""
    middleware = SandboxHealthMiddleware(Probe(result=RuntimeError("daemon 挂了")), interval=0)

    await run_turn(middleware)

    assert middleware.healthy is False


async def test_sync_hook_only_updates_the_throttle() -> None:
    probe = Probe()
    tick = clock()
    middleware = SandboxHealthMiddleware(probe, interval=30.0, clock=lambda: tick["now"])

    middleware.before_agent({}, None)

    assert probe.calls == 0  # 同步钩子里不跑异步探活
    assert middleware.healthy is True


def test_pool_health_check_reaps_dead_containers() -> None:
    import asyncio

    from autoparts.agent.sandbox_pool import SandboxPool

    calls: list[list[str]] = []
    started: list[str] = []

    async def runner(argv: object, _stdin: str, _deadline: float) -> tuple[int, str, str]:
        call = list(argv)  # type: ignore[arg-type]
        calls.append(call)
        if call[1] == "run":
            started.append(call[call.index("--name") + 1])
        if call[1] == "exec" and len(started) == 2 and call[2] == started[1]:
            raise TimeoutError
        return 0, "", ""

    subject = SandboxPool(runner=runner, size=2, timeout=0.1)  # type: ignore[arg-type]
    asyncio.run(subject.warm())

    broken = asyncio.run(subject.health_check())

    assert broken == 1
    assert [container.name for container in subject.snapshot()] == [started[0]]
    assert any(call[1] == "rm" for call in calls)


def test_docker_sandbox_health_check_reports_the_daemon_state() -> None:
    import asyncio

    from autoparts.agent.sandbox import DockerSandbox

    async def alive(_argv: object, _stdin: str, _deadline: float) -> tuple[int, str, str]:
        return 0, "27.0", ""

    async def dead(_argv: object, _stdin: str, _deadline: float) -> tuple[int, str, str]:
        raise FileNotFoundError("docker")

    assert asyncio.run(DockerSandbox(runner=alive).health_check()) is True
    assert asyncio.run(DockerSandbox(runner=dead).health_check()) is False


@pytest.mark.parametrize("result,expected", [(0, True), (1, False)])
def test_nonzero_reap_count_means_unhealthy(result: int, expected: bool) -> None:
    import asyncio

    middleware = SandboxHealthMiddleware(Probe(result=result), interval=0)

    asyncio.run(run_turn(middleware))

    assert middleware.healthy is expected
