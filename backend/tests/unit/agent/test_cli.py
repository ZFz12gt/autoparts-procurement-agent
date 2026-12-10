"""CLI 入口测试。

命令行是「不启前端也能验收 Agent」的通道，所以它自己的失败形态也得像样：
没带问题要告诉人怎么用，跑挂了要给一行原因而不是 traceback。
"""

from __future__ import annotations

from typing import Any

import pytest

from autoparts.agent import cli


@pytest.fixture(autouse=True)
def _quiet(monkeypatch: pytest.MonkeyPatch) -> None:
    # 真实 configure_logging 会重配全局日志，影响其他用例的 caplog
    monkeypatch.setattr(cli, "configure_logging", lambda **_: None)


def test_no_question_prints_usage(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main([]) == 2
    assert "用法" in capsys.readouterr().out


def test_answer_is_printed(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    async def _run(question: str) -> str:
        assert question == "查一下 低库存"
        return "共有 3 条低库存。"

    monkeypatch.setattr(cli, "_run", _run)

    assert cli.main(["查一下", "低库存"]) == 0
    assert "3 条低库存" in capsys.readouterr().out


def test_failure_reports_one_line(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """CLI 是边界：异常在这里被翻译成人话，而不是糊一屏 traceback。"""

    async def _run(question: str) -> str:
        raise RuntimeError("MCP Server 没起来")

    monkeypatch.setattr(cli, "_run", _run)

    assert cli.main(["在吗"]) == 1
    captured = capsys.readouterr()
    assert "MCP Server 没起来" in captured.err
    assert "Traceback" not in captured.err


def test_keyboard_interrupt_exits_130(monkeypatch: pytest.MonkeyPatch) -> None:
    async def _run(question: str) -> str:
        raise KeyboardInterrupt

    monkeypatch.setattr(cli, "_run", _run)

    assert cli.main(["在吗"]) == 130


def test_content_fallback_is_empty_string() -> None:
    """content 既不是字符串也不是块列表时不当成回答——交给上层报「空回复」。"""
    from autoparts.agent.runtime import _content_to_text

    assert _content_to_text(None) == ""
    assert _content_to_text(42) == ""
    assert _content_to_text([{"type": "text"}]) == ""
    assert _content_to_text("  你好  ") == "你好"


def test_run_reads_mcp_url_from_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    """CLI 必须按真实拓扑连 MCP（SSE），不能把服务器塞进进程里。"""
    seen: dict[str, Any] = {}

    class FakeSettings:
        mcp_sse_url = "http://mcp.test:9000/sse"

    class FakeOpenTools:
        async def __aenter__(self) -> list[Any]:
            return []

        async def __aexit__(self, *exc: Any) -> None:
            return None

    def fake_open_tools(url: str) -> FakeOpenTools:
        seen["url"] = url
        return FakeOpenTools()

    async def fake_ask(runtime: Any, question: str) -> str:
        seen["answer"] = runtime
        return f"回答：{question}"

    monkeypatch.setattr(cli, "get_settings", lambda: FakeSettings())
    monkeypatch.setattr(cli, "open_tools", fake_open_tools)
    monkeypatch.setattr(cli, "build_agent", lambda tools: "runtime")
    monkeypatch.setattr(cli, "ask", fake_ask)

    assert cli.main(["查低库存"]) == 0
    assert seen["url"] == "http://mcp.test:9000/sse"
    assert seen["answer"] == "runtime"


def test_module_entrypoint_is_importable() -> None:
    """`python -m autoparts.agent` 的入口模块必须可导入。"""
    import importlib

    module = importlib.import_module("autoparts.agent.__main__")
    assert module.main is cli.main
