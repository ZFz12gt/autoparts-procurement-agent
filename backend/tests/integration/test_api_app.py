"""HTTP 层测试：应用工厂、健康检查、异常归一。

不起端口，用 httpx 的 ASGITransport 直连应用，但 lifespan 是真跑的——工具加载、
提示词读取、依赖装配都走一遍，这样「应用能起来」才算真的验过。
"""

from __future__ import annotations

import functools
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from fastmcp import FastMCP

from autoparts import __version__
from autoparts.api import app as app_module
from autoparts.api.app import create_app
from autoparts.api.errors import install_error_handlers
from autoparts.api.session import InMemoryConversationStore
from autoparts.settings import Settings
from autoparts.shared.errors import BusinessError, ConfigError, ParamError
from fakes import ScriptedChatModel


@asynccontextmanager
async def make_client(
    app: FastAPI, *, raise_app_exceptions: bool = True
) -> AsyncIterator[httpx.AsyncClient]:
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app, raise_app_exceptions=raise_app_exceptions)
        async with httpx.AsyncClient(transport=transport, base_url="http://api.test") as client:
            yield client


def quiet_model() -> ScriptedChatModel:
    """不联网的假模型：这些用例验的是应用装配与健康检查，不是模型能力。"""
    from langchain_core.messages import AIMessage

    return ScriptedChatModel(responses=[AIMessage(content="ok")])


@pytest.fixture
async def client(mcp_server: FastMCP) -> AsyncIterator[httpx.AsyncClient]:
    app = create_app(
        tool_source=mcp_server, store=InMemoryConversationStore(), model=quiet_model()
    )
    async with make_client(app) as ready:
        yield ready


async def test_health_is_always_ok(client: httpx.AsyncClient) -> None:
    """liveness 不看依赖：ERP 挂了不该导致编排反复重启一个健康的进程。"""
    response = await client.get("/health")

    assert response.status_code == 200
    assert response.json() == {"status": "ok", "version": __version__}


async def test_ready_reports_loaded_tools(client: httpx.AsyncClient) -> None:
    response = await client.get("/ready")

    assert response.status_code == 200
    assert response.json()["tools"] == 24


async def test_degraded_app_is_ready_false_but_alive(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """MCP 连不上：应用照常起来（对话可用），readiness 报 503 让流量先别打进来。"""
    monkeypatch.setattr(
        app_module,
        "open_tools_or_empty",
        functools.partial(app_module.open_tools_or_empty, retries=1, backoff=0),
    )
    app = create_app(tool_source="http://127.0.0.1:1/sse", model=quiet_model())

    async with make_client(app) as client:
        assert (await client.get("/health")).status_code == 200
        degraded = await client.get("/ready")
        failing = await client.get("/ready")

    assert degraded.status_code == 503
    assert degraded.json()["status"] == "degraded"
    assert failing.json()["detail"]


async def test_app_uses_injected_store(mcp_server: FastMCP) -> None:
    store = InMemoryConversationStore()
    app = create_app(tool_source=mcp_server, store=store, model=quiet_model())

    async with make_client(app):
        context = app.state.context

    assert context.store is store
    assert context.prompt  # 提示词在启动时就读进来了
    assert context.tools_ready is True


async def test_missing_prompt_aborts_startup(tmp_path: Any) -> None:
    """没有提示词的 Agent 会把 ok=false 当空结果用：宁可起不来。"""
    app = create_app(settings=Settings(prompts_dir=tmp_path / "missing"), model=quiet_model())

    with pytest.raises(Exception, match="提示词文件不存在"):
        async with make_client(app):
            pass


async def test_missing_llm_key_aborts_startup(mcp_server: FastMCP) -> None:
    """API 进程没有密钥就调不了模型：宁可起不来，也不要在第一条消息时 401。"""
    app = create_app(tool_source=mcp_server)

    with pytest.raises(ConfigError, match="DEEPSEEK_API_KEY"):
        async with make_client(app):
            pass


async def test_route_without_lifespan_reports_503() -> None:
    """lifespan 没跑完就有请求：算「依赖未就绪」，503 而不是 500。

    这与「代码有 bug」不同：编排看到 503 会重试，看到 500 会认为是我写错了。
    """
    app = create_app(model=quiet_model())
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://api.test") as raw:
        response = await raw.get("/ready")

    assert response.status_code == 503
    assert response.json()["error"]["error_type"] == "system"
    assert response.json()["error"]["hint"]


async def test_unknown_route_is_404(client: httpx.AsyncClient) -> None:
    assert (await client.get("/nope")).status_code == 404


# ---------------------------------------------------------------- 异常归一


def error_app() -> FastAPI:
    app = FastAPI()
    install_error_handlers(app)

    @app.get("/param")
    async def _param() -> None:
        raise ParamError("id 必须是正整数")

    @app.get("/business")
    async def _business() -> None:
        raise BusinessError("订单已审核，不能改明细", hint="先红冲再重建")

    @app.get("/boom")
    async def _boom() -> None:
        raise RuntimeError("数据库密码是 hunter2")

    return app


async def test_app_errors_map_to_their_status_codes() -> None:
    async with make_client(error_app()) as client:
        param = await client.get("/param")
        business = await client.get("/business")

    assert param.status_code == 400
    assert param.json()["error"]["error_type"] == "param"
    assert business.status_code == 409
    assert business.json()["error"]["hint"] == "先红冲再重建"


async def test_unexpected_error_does_not_leak_internals() -> None:
    async with make_client(error_app(), raise_app_exceptions=False) as client:
        response = await client.get("/boom")

    assert response.status_code == 500
    assert "hunter2" not in response.text
    assert response.json()["error"]["error_type"] == "system"


def test_module_entrypoint_is_importable() -> None:
    """`python -m autoparts.api` 的入口模块必须可导入（uvicorn 启动器本身不测）。"""
    import importlib

    module = importlib.import_module("autoparts.api.__main__")
    assert callable(module.main)


async def test_sandbox_tool_is_off_by_default(mcp_server: FastMCP) -> None:
    """能跑模型给的代码是高风险能力：默认不注册，必须显式开启。"""
    app = create_app(tool_source=mcp_server, model=ScriptedChatModel(responses=[]))
    async with app.router.lifespan_context(app):
        names = {tool.name for tool in app.state.context.agent.tools}

    assert "run_python" not in names
