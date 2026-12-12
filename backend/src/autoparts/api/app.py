"""FastAPI 应用工厂。

工厂模式（``create_app()``）而不是模块级 ``app``：测试要能塞自己的依赖（进程内 MCP、
内存会话库、临时提示词目录），生产要能按配置装配。模块级单例做不到这件事，只能靠
monkeypatch 全局变量——那是测试污染的老来源。

启动顺序有讲究：
1. 配日志（后面所有步骤的失败都要能落日志）；
2. 读提示词——**失败即退出**。没有提示词的 Agent 会把 ok=false 的信封当空结果用；
3. 读 harness.yaml——失败**不退出**，降级用内置默认值（并在日志里说清哪里错了）；
4. 连 MCP——失败**不退出**，降级成无工具模式。ERP 挂了不该让整个服务起不来。
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from contextlib import AsyncExitStack, asynccontextmanager
from pathlib import Path
from typing import cast

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from langchain_core.language_models import BaseChatModel
from langchain_core.tools import BaseTool
from langgraph.checkpoint.memory import InMemorySaver

from .. import __version__
from ..agent.artifacts import ArtifactStore, InMemoryArtifactStore, MongoArtifactStore
from ..agent.charts import ChartRunner
from ..agent.documents import document_tool, table_tool
from ..agent.harness.config import HarnessConfig, load_harness_config
from ..agent.harness.forms import interaction_tools
from ..agent.harness.limits import CallLimits
from ..agent.harness.middlewares import build_middlewares, warm_memory_from_tool
from ..agent.harness.review_gate import ReviewGate
from ..agent.harness.router import Classifier
from ..agent.harness.todos import todo_tool
from ..agent.llm import get_thinking_model, get_tool_model
from ..agent.mcp_tools import MCPSource, open_tools_or_empty
from ..agent.memory import (
    MEMORY_USAGE_PROMPT,
    InMemoryBackend,
    MemoryConfig,
    MongoBackend,
    memory_tools,
    migrate_legacy_memories,
)
from ..agent.observability import langfuse_callbacks
from ..agent.prompts import available_prompts, load_prompt
from ..agent.runtime import build_agent
from ..agent.sandbox import (
    SECCOMP_PROFILE,
    DockerSandbox,
    Runner,
    SandboxResult,
    _run_process,
    sandbox_tool,
)
from ..agent.sandbox_files import sandbox_file_tools
from ..agent.sandbox_pool import SandboxPool
from ..agent.skills import (
    SKILLS_SLOT,
    SkillLibrary,
    SkillResult,
    SkillRun,
    skill_tools,
)
from ..agent.subagents import build_delegate_tool, load_subagents
from ..agent.tracing import InMemoryTraceStore, MongoTraceStore
from ..agent.web import web_tools
from ..agent.workspace import Workspace, create_workspace
from ..agent.workspace_tools import workspace_dir_for, workspace_tools
from ..infrastructure.mongo import (
    ARTIFACTS,
    MEMORIES,
    MongoStores,
    ensure_indexes,
    open_mongo,
)
from ..settings import Settings, get_settings
from ..shared.envelope import configure_budget, configure_dump_dir
from ..shared.errors import ConfigError, InfrastructureError
from ..shared.log import configure_logging, get_logger
from .context import AppContext
from .errors import install_error_handlers
from .routers import artifacts as artifacts_router
from .routers import chat, health, history
from .routers import traces as traces_router
from .session import AsyncConversationStore, ConversationStore, InMemoryConversationStore

__all__ = ["create_app"]


def _find(tools: Sequence[BaseTool], name: str) -> BaseTool | None:
    """按名字取工具（预热只关心低库存这一个）。"""
    return next((tool for tool in tools if tool.name == name), None)


logger = get_logger(__name__)


def _seccomp(settings: Settings) -> Path | None:
    """给沙箱绑哪份 seccomp 允许表。``sandbox_seccomp=False`` 时返回 None（用 Docker 默认档）。"""
    if not settings.sandbox_seccomp:
        return None
    return settings.sandbox_seccomp_profile


def _sandbox_executor(
    settings: Settings, *, runner: Runner = _run_process
) -> DockerSandbox | SandboxPool | None:
    """沙箱执行器。没开启就返回 None——不开启时连对象都不该存在。"""
    if not settings.sandbox_enabled:
        return None
    if settings.sandbox_pool_size > 0:
        return SandboxPool(
            image=settings.sandbox_image,
            timeout=settings.sandbox_timeout_seconds,
            runner=runner,
            size=settings.sandbox_pool_size,
            seccomp=_seccomp(settings) or SECCOMP_PROFILE,
        )
    return DockerSandbox(
        image=settings.sandbox_image,
        timeout=settings.sandbox_timeout_seconds,
        runner=runner,
        seccomp=_seccomp(settings) or SECCOMP_PROFILE,
    )


def _skill_runner(
    settings: Settings, executor: DockerSandbox | SandboxPool | None
) -> Callable[[SkillRun], Awaitable[SkillResult]] | None:
    """技能脚本的执行入口。没开沙箱就返回 None（于是不注册 run_skill）。

    技能脚本走**独立的一次性容器**，不共用 run_python 的预热池：脚本可能要联网、
    参数和超时也不同，混用会让「哪个容器带着网络」变得说不清。
    """
    if not settings.sandbox_enabled or executor is None:
        return None

    plain = DockerSandbox(
        image=settings.sandbox_image,
        timeout=settings.sandbox_timeout_seconds,
        seccomp=_seccomp(settings) or SECCOMP_PROFILE,
    )
    online = DockerSandbox(
        image=settings.sandbox_image,
        timeout=settings.sandbox_timeout_seconds,
        network=True,
        seccomp=_seccomp(settings) or SECCOMP_PROFILE,
    )

    async def _run(run: SkillRun) -> SkillResult:
        # 技能脚本是仓库里经过评审的代码，不受 run_python 那份「模型代码白名单」约束；
        # 容器限制照旧（只读、无 root、cap-drop、超时）。
        sandbox = online if run.network else plain
        # 技能目录只读挂到 /skill：脚本能读同目录的数据文件，但写不回去
        mount = (run.home, "/skill") if run.home is not None else None
        result = await sandbox.run(
            run.script,
            args=run.argv,
            network=run.network,
            mount=mount,
            # 只有声明的技能才多挂一个可写的 /output：不声明就不该有写出通道
            collect=bool(run.artifacts),
            # 解释器与超时也来自技能文件：抓网页和算账不是同一个量级
            interpreter=run.interpreter,
            deadline=run.timeout,
        )
        return SkillResult(
            exit_code=result.exit_code,
            output=f"{result.stdout}{result.stderr}".strip(),
            files=result.files,
        )

    return _run


def _chart_runner(settings: Settings) -> ChartRunner | None:
    """出图执行器。没开沙箱就返回 None（render_chart 仍然可用，只是只能出 json）。

    单独一套超时：matplotlib 首次启动要扫字体表，用算账那套 5 秒去卡它，
    结果就是「图表偶尔失败」——最难查的那类故障。
    """
    if not settings.sandbox_enabled:
        return None

    executor = DockerSandbox(
        image=settings.sandbox_image,
        timeout=settings.sandbox_chart_timeout_seconds,
        seccomp=_seccomp(settings) or SECCOMP_PROFILE,
    )

    async def _render(script: str, data: str) -> SandboxResult:
        return await executor.run(script, args=(data,), collect=True)

    return _render


def _open_storage(settings: Settings) -> MongoStores | None:
    """连库（如果配了）。连不上时：允许降级就退回内存并打 ERROR，否则让启动失败。"""
    if not settings.mongo_uri:
        logger.info("未配置 MONGO_URI，会话与 checkpoint 只存内存")
        return None
    try:
        return open_mongo(settings.mongo_uri, settings.mongo_db)
    except InfrastructureError as exc:
        if not settings.storage_allow_local_fallback:
            raise
        logger.error("MongoDB 不可用，退回内存存储（重启即丢）：%s", exc.message)
        return None


def _as_async_store(store: ConversationStore | AsyncConversationStore) -> AsyncConversationStore:
    """注入同步存储时包一层。测试常传 ``InMemoryConversationStore``，它两套接口都有，
    但类型上仍是两个协议，这里收口，免得每个调用点都写 isinstance。"""
    if isinstance(store, InMemoryConversationStore):
        return store
    return cast(AsyncConversationStore, store)


def _make_reviewer(harness: HarnessConfig, settings: Settings) -> ReviewGate:
    """评审用「思考模型」，但**没有密钥不是错误**：评审退化成规则档继续服务。

    这条决定和启动顺序里的「提示词缺失必须退出」是相反的，理由不同：
    没有提示词 Agent 根本不会干活；没有评审模型只是少了一层保障。
    ``harness.yaml`` 可以只用 ``review.model`` 把 grader 换成便宜的模型，主对话不变。
    """
    grader = None
    if harness.review.strategy != "rules":
        try:
            grader = get_thinking_model(settings, model=harness.review.model)
        except ConfigError as exc:
            logger.warning("评审模型不可用，评审退化为规则档：%s", exc.message)
    return ReviewGate(harness, grader=grader)


def _make_classifier(harness: HarnessConfig, settings: Settings) -> Classifier | None:
    """混合路由的分类器。没有模型就返回 None——路由退回纯规则，不影响启动。"""
    if harness.review.strategy != "hybrid":
        return None
    try:
        model = get_thinking_model(settings)
    except ConfigError as exc:
        logger.warning("分类模型不可用，路由退回纯规则：%s", exc.message)
        return None

    async def _classify(prompt: str) -> str:
        result = await model.ainvoke(prompt)
        content = getattr(result, "content", result)
        return content if isinstance(content, str) else str(content)

    return _classify


def create_app(
    *,
    tool_source: MCPSource | None = None,
    store: ConversationStore | AsyncConversationStore | None = None,
    settings: Settings | None = None,
    model: BaseChatModel | None = None,
    workspace: Workspace | None = None,
    artifacts: ArtifactStore | None = None,
    reviewer: ReviewGate | None = None,
) -> FastAPI:
    """装配应用。参数都可注入，默认按配置取（生产路径）。

    ``model`` 是给测试用的：真模型要联网要密钥，而这里要验的是「流怎么走」。
    ``reviewer`` 同理：默认按配置造，测试可以换成带假 grader 的评审门。
    """
    resolved = settings or get_settings()
    source: MCPSource = tool_source if tool_source is not None else resolved.mcp_sse_url

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        configure_logging(resolved.log_level)
        # 进程内直连 MCP 时，信封也在这个进程里产出，所以落盘目录要在这里配；
        # 走 SSE 的话由 MCP Server 进程自己配（见 ``mcp/server.py:main``）。
        configure_dump_dir(resolved.tool_result_dump_dir)
        configure_budget(resolved.tool_result_max_tokens, resolved.tool_result_max_chars)
        # 审批中断必须能把回合存下来等用户点，所以图需要 checkpointer。
        # 配了 Mongo 就落库：否则重启后「等待审批的操作」消失，用户点批准只会拿到 404。
        mongo = _open_storage(resolved)
        if mongo is not None:
            # 索引建不上不该拦住启动（缺索引只是慢），但必须说出来
            try:
                ensure_indexes(mongo)
            except Exception as exc:
                logger.warning("建索引失败，按缺索引继续：%s", exc)
        prompt = load_prompt(settings=resolved)
        memory_config = MemoryConfig.from_settings(resolved)
        # 技能目录的实时视图：索引与工具目录共用同一份，改完文件下一轮就生效。
        skill_library = SkillLibrary(resolved.skills_dir)
        skills = skill_library()
        if memory_config.tools_enabled:
            # 工具开着却不告诉模型怎么用，等于把一个能力藏在工具箱里
            prompt = f"{prompt}\n{MEMORY_USAGE_PROMPT}\n"
        # 只注入槽位，不注入索引：索引由 SkillCatalogMiddleware 每轮重填。
        # 拼死字符串的话，改一份手册就得重启进程。
        prompt = f"{prompt}\n{SKILLS_SLOT}\n"
        logger.info(
            "starting: version=%s env=%s prompts=%s",
            __version__,
            resolved.app_env,
            ",".join(available_prompts(resolved)) or "none",
        )

        async with AsyncExitStack() as stack:
            harness = load_harness_config(settings=resolved)
            # 长期记忆：跨会话的稳定偏好 + 情节摘要。配了 Mongo 就落库（重启不丢 +
            # 天然按用户隔离），否则只存内存（重启即忘，演示够用）。
            memory_collection = mongo.client[resolved.mongo_db][MEMORIES] if mongo else None
            if memory_collection is not None:
                # 旧版是把每条偏好存成一行的，直接换结构会让用户静默丢掉记过的东西
                try:
                    migrate_legacy_memories(memory_collection)
                except Exception as exc:  # 迁移失败不拦住启动
                    logger.warning("旧记忆迁移失败：%s", exc)
            memory = (
                MongoBackend(memory_collection)
                if memory_collection is not None
                else InMemoryBackend()
            )
            # 产物（生成的文件）：配了 Mongo 就落库（重启不丢 + 下载链接在多副本间有效），
            # 否则只存内存（重启即失效）。注入的那份由调用方管生命周期。
            # 不能就地赋值给 ``artifacts``：那会让它在嵌套函数里变成局部变量，读不到外层参数。
            files_store: ArtifactStore = artifacts or (
                MongoArtifactStore(mongo.client[resolved.mongo_db][ARTIFACTS])
                if mongo is not None
                else InMemoryArtifactStore()
            )
            # 沙箱工作区：按用户分目录、跨轮保留的草稿区（进程退出即删）
            work_area = workspace or create_workspace()
            if workspace is None:
                # 只关自己建的：注入进来的（测试/上层管理）由调用方管生命周期，
                # 这里顺手删掉会让调用方手里那份凭空消失
                stack.callback(work_area.close)
            tools = await open_tools_or_empty(stack, source)
            # Agent 只装配一次：图（graph）的编译不便宜，而且它本身是不可变的，
            # 按请求重画一张图纯属浪费。
            # 交互工具（补全表单）不依赖 ERP：MCP 挂了也照样能问用户要字段。
            # 分析子 Agent 用同一个模型：它和主 Agent 的区别是**工具权限**，不是模型。
            resolved_model = model or get_tool_model()
            # 沙箱执行器只建一个：run_python 与 run_skill 共用一个（预热池才有意义）。
            # 先建它再拼工具：图表的「出 PNG」能力需要沙箱，而 interaction_tools
            # 是 extras 的第一项——顺序反了就只能把 chart 拆出来单独追加，
            # 那样工具列表的顺序会随配置变化，不利于模型理解。
            sandbox = _sandbox_executor(resolved)
            # 没有工具就没有数据源：这时开分析子 Agent 只会让它凭印象编数字，
            # 所以降级模式下只保留交互工具（问用户要字段）。
            extras = [
                *interaction_tools(artifacts=files_store, png=_chart_runner(resolved)),
                # 记忆工具：显式写 + 按需检索。关闭时不注册，提示词也不提
                *(memory_tools(memory, memory_config) if memory_config.tools_enabled else []),
                # 文档与表格：产出可下载的文件，模板与转义都在后端，模型只给内容
                document_tool(files_store),
                table_tool(files_store),
                # 计划与待办：写进图状态，前端读 state 里的 todos 渲染进度
                todo_tool(),
            ]
            if resolved.web_tools_enabled:
                # 默认关闭：外部网络是新的故障源与合规面，要用就显式打开
                extras.extend(web_tools())
            if skills:
                # run_skill 只在开了沙箱时注册：在宿主上跑技能脚本等于把 shell 交给模型。
                # store 一路传下去，技能声明的产物才能变成用户可下载的文件。
                extras.extend(
                    skill_tools(
                        skill_library,
                        runner=_skill_runner(resolved, sandbox),
                        store=files_store,
                    )
                )
            if sandbox is not None:
                # 默认关闭的能力：开启后模型才能跑代码做精确计算
                extras.append(
                    sandbox_tool(
                        sandbox,
                        artifacts=files_store,
                        workspace_dir=lambda: workspace_dir_for(work_area),
                    )
                )
                # 工作区：跨轮改脚本要靠它，不然每轮都只能一次给全。
                # 预热池挂不了 /work，就只给读写三个工具（run_workspace_file 不注册）。
                runner = (
                    (lambda code, where: sandbox.run(code, workdir=where))
                    if sandbox.supports_workdir
                    else None
                )
                extras.extend(workspace_tools(work_area, run=runner))
                # 产出物要能被再次引用：模型得知道「刚才那个文件」叫什么
                extras.extend(sandbox_file_tools(files_store))
                if isinstance(sandbox, SandboxPool):
                    # 预热是后台动作：起不来只打日志，不能拖住启动
                    app.state.warmup = asyncio.create_task(sandbox.warm())
                    stack.push_async_callback(sandbox.close)
            if tools:
                extras.append(
                    build_delegate_tool(
                        # 把 extras 也传进去：子 Agent 拿到图表/联网/技能读取后，
                        # 才能真的做「查完自己出图」这种任务。写工具与
                        # 改全局状态的工具由 read_only_subset 统一刷掉。
                        [*tools, *extras],
                        model=resolved_model,
                        specs=load_subagents(resolved.subagents_dir),
                        # 子 Agent 也要看得见技能目录，否则它们手里的 read_skill 等于盲取
                        skills=skill_library,
                    )
                )
            agent = build_agent(
                [*tools, *extras],
                model=resolved_model,
                prompt=prompt,
                middlewares=build_middlewares(
                    harness,
                    # 自动压缩：不装它，长会话迟早把上下文撑爆
                    summarize_model=resolved_model if resolved.summarize_enabled else None,
                    summary_trigger_tokens=resolved.summary_trigger_tokens,
                    summary_keep_messages=resolved.summary_keep_messages,
                    warm_memory=warm_memory_from_tool(_find(tools, "inventory_warning")),
                    # 关掉记忆工具时注入与写入也一起停：否则模型没有 read_memory
                    # 却仍被塞一段「记忆」，看到的内容和能做的事对不上
                    memory=memory if memory_config.tools_enabled else None,
                    memory_config=memory_config,
                    task_types={
                        task_type.value: keywords
                        for task_type, keywords in harness.task_types.items()
                    },
                    sandbox=sandbox,
                    # 技能索引每轮重填：技能是运行期资产，改完不用重启
                    skills=skill_library,
                    # 调用上限是部署参数（MAX_MODEL_CALLS / MAX_TOOL_CALLS）：
                    # 不同模型的「想不清楚但一直想」阈值差得很远，不该写死在代码里。
                    limits=CallLimits(
                        model_calls=resolved.max_model_calls,
                        tool_calls=resolved.max_tool_calls,
                    ),
                ),
                checkpointer=mongo.checkpointer if mongo else InMemorySaver(),
                # 比 CallLimits 更宽松的图步数兜底，否则默认的 25 步会先报一个看不懂的错误
                recursion_limit=resolved.graph_recursion_limit,
            )
            app.state.context = AppContext(
                tools=tuple(tools),
                prompt=prompt,
                store=(
                    _as_async_store(store)
                    if store is not None
                    else (mongo.sessions if mongo else InMemoryConversationStore())
                ),
                agent=agent,
                harness=harness,
                memory=memory,
                artifacts=files_store,
                traces=(
                    MongoTraceStore(mongo.client, resolved.mongo_db)
                    if mongo is not None
                    else InMemoryTraceStore()
                ),
                skills=skills,
                # 追踪是可选能力：没配 key / 没装包就是空元组
                callbacks=tuple(langfuse_callbacks(resolved)),
                reviewer=reviewer if reviewer is not None else _make_reviewer(harness, resolved),
                classifier=_make_classifier(harness, resolved),
            )
            logger.info(
                "ready: tools=%s harness=%s skills=%s storage=%s degraded=%s",
                len(tools),
                harness.source,
                len(skills),
                "mongo" if mongo else "memory",
                harness.degraded,
            )
            yield

        if mongo is not None:
            mongo.close()
        logger.info("stopped")

    app = FastAPI(
        title="汽车零部件智能采购助手",
        description="基于 MCP 工具与四阶段 Harness 的采购 Agent 后端",
        version=__version__,
        lifespan=lifespan,
    )
    # CORS 必须在 include_router 之前装上：中间件是「包住整个 app」的，
    # 后加也能生效，但放在这里读起来就是「谁进来先过这道关」。
    # ``allow_credentials`` 不能与通配符并存（浏览器会直接拒掉预检），所以只在
    # 配了具体来源时才开。
    origins = list(resolved.cors_origins)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=origins,
        allow_credentials="*" not in origins,
        allow_methods=["*"],
        allow_headers=["*"],
        expose_headers=["X-Request-Id"],
    )
    install_error_handlers(app)
    app.include_router(health.router)
    app.include_router(chat.router)
    app.include_router(history.router)
    app.include_router(artifacts_router.router)
    app.include_router(traces_router.router)
    return app
