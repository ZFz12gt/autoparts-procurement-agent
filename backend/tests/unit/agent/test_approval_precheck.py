"""审批之前的预检：该拒的别弹给人。

背景是一个真跑出来的坑：给不存在的零部件下单时，审批卡先弹出来，人按下「通过」
才被 ERP 拒——审批人白点一次，用户多等十几秒，还不知道自己错在哪。预检把
「件不存在 / 供应商停用」这两条判断提到 ``interrupt`` 之前。

这里的用例守的是**放行方向**：预检本身出问题（工具挂了、超时、返回了非信封），
必须放行到审批，而不是替审批做决定。预检是优化，安全边界仍然是白名单。
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from autoparts.agent.harness.approval import _precheck

BLOCKED = '{"ok": false, "error_type": "param", "message": "零部件 9999 不存在"}'


def _request(precheck: Any, args: dict[str, Any] | None = None) -> Any:
    tool = SimpleNamespace(name="order_create")
    if precheck is not None:
        object.__setattr__(tool, "precheck", precheck)
    return SimpleNamespace(
        tool=tool,
        tool_call={"id": "call-1", "name": "order_create", "args": args or {"lines": []}},
    )


async def test_no_hook_means_plain_approval() -> None:
    assert await _precheck(_request(None)) is None


async def test_blocking_result_comes_back_as_a_tool_message() -> None:
    async def hook(_args: dict[str, Any]) -> str:
        return BLOCKED

    message = await _precheck(_request(hook))

    assert message is not None
    # 必须是这条调用的回复，否则模型会把它当成另一次调用的结果
    assert message.tool_call_id == "call-1"
    assert message.status == "error"
    assert "9999" in str(message.content)


async def test_passing_hook_lets_the_approval_happen() -> None:
    async def hook(_args: dict[str, Any]) -> None:
        return None

    assert await _precheck(_request(hook)) is None


async def test_hook_crash_falls_through_to_approval() -> None:
    """预检挂了不等于操作可以执行：接着弹审批卡，让人来看。"""

    async def hook(_args: dict[str, Any]) -> str:
        raise RuntimeError("mcp connection reset")

    assert await _precheck(_request(hook)) is None


async def test_hook_receives_the_call_arguments() -> None:
    seen: dict[str, Any] = {}

    async def hook(args: dict[str, Any]) -> None:
        seen.update(args)
        return None

    await _precheck(_request(hook, {"lines": [{"part_id": 7, "quantity": 2}]}))

    assert seen == {"lines": [{"part_id": 7, "quantity": 2}]}


@pytest.mark.parametrize("args", [None, "not-a-mapping"])
async def test_broken_arguments_do_not_crash_the_round(args: Any) -> None:
    async def hook(payload: dict[str, Any]) -> None:
        assert payload == {}
        return None

    request = _request(hook)
    request.tool_call["args"] = args

    assert await _precheck(request) is None
