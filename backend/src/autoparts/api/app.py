"""FastAPI 应用工厂。

工厂模式（``create_app()``）而不是模块级 ``app``：测试要能塞自己的依赖（进程内 MCP、
内存会话库、临时提示词目录），生产要能按配置装配。模块级单例做不到这件事，只能靠
monkeypatch 全局变量——那是测试污染的老来源。

启动顺序有讲究：
1. 配日志（后面所有步骤的失败都要能落日志）；
2. 读提示词——**失败即退出**。没有提示词的 Agent 会把 ok=false 的信封当空结果用；
3. 连 MCP——失败**不退出**，降级成无工具模式。ERP 挂了不该让整个服务起不来。
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager

from fastapi import FastAPI
from langchain_core.language_models import BaseChatModel

from .. import __version__
from ..agent.mcp_tools import MCPSource, open_tools_or_empty
from ..agent.prompts import available_prompts, load_prompt
from ..agent.runtime import build_agent
from ..settings import Settings, get_settings
from ..shared.log import configure_logging, get_logger
from .context import AppContext
from .errors import install_error_handlers
from .routers import chat, health, history
from .session import ConversationStore, InMemoryConversationStore

__all__ = ["create_app"]

logger = get_logger(__name__)


def create_app(
    *,
    tool_source: MCPSource | None = None,
    store: ConversationStore | None = None,
    settings: Settings | None = None,
    model: BaseChatModel | None = None,
) -> FastAPI:
    """装配应用。四个参数都可注入，默认按配置取（生产路径）。

    ``model`` 是给测试用的：真模型要联网要密钥，而这里要验的是「流怎么走」。
    """
    resolved = settings or get_settings()
    source: MCPSource = tool_source if tool_source is not None else resolved.mcp_sse_url

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        configure_logging(resolved.log_level)
        prompt = load_prompt(settings=resolved)
        logger.info(
            "starting: version=%s env=%s prompts=%s",
            __version__,
            resolved.app_env,
            ",".join(available_prompts(resolved)) or "none",
        )

        async with AsyncExitStack() as stack:
            tools = await open_tools_or_empty(stack, source)
            # Agent 只装配一次：图（graph）的编译不便宜，而且它本身是不可变的，
            # 按请求重画一张图纯属浪费。
            agent = build_agent(tools, model=model, prompt=prompt)
            app.state.context = AppContext(
                tools=tuple(tools),
                prompt=prompt,
                store=store or InMemoryConversationStore(),
                agent=agent,
            )
            logger.info("ready: tools=%s", len(tools))
            yield

        logger.info("stopped")

    app = FastAPI(
        title="汽车零部件智能采购助手",
        description="基于 MCP 工具与四阶段 Harness 的采购 Agent 后端",
        version=__version__,
        lifespan=lifespan,
    )
    install_error_handlers(app)
    app.include_router(health.router)
    app.include_router(chat.router)
    app.include_router(history.router)
    return app
