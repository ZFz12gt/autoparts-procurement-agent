"""集中式配置：全项目唯一读取环境变量的地方。

设计约束：
1. 只有本模块可以读环境变量（CI 用 ruff 的 `os` 用法约束 + code review 保证），
   其余模块一律通过 `get_settings()` 拿配置，避免散落的 os.getenv 变成隐性约定。
2. 缺必填项在**启动时**就报错，而不是拖到第一次请求才 500。
3. 字段名与 .env 变量名一一对应（pydantic-settings 大小写不敏感匹配），
   不做 alias 映射——alias 是第二份真相，改一处忘一处就会静默读错配置。
4. 密钥用 SecretStr：日志、repr、异常信息里都拿不到明文。
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr, ValidationError, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from .shared.errors import ConfigError

#: backend/（与 cwd 无关：在子目录里跑也不会漏读配置或提示词）
BACKEND_ROOT = Path(__file__).resolve().parents[2]

ENV_FILE = BACKEND_ROOT / ".env"

_LOOPBACK = "127.0.0.1"


class Settings(BaseSettings):
    """运行期配置。字段名即环境变量名（小写形式）。"""

    model_config = SettingsConfigDict(
        env_file_encoding="utf-8",
        extra="ignore",  # 未声明的环境变量（PATH 等）不应报错
        frozen=True,  # 配置不可变：谁都不许中途改一个字段再跑
        # 不让 pydantic-settings 对复杂字段自动 json.loads：列表在 .env 里写
        # `a,b` 比写 `["a","b"]` 自然，统一交给下面的 before 校验器切分。
        enable_decoding=False,
    )

    # ---------- 应用 ----------
    app_env: Literal["dev", "prod"] = "dev"
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"

    # ---------- 提示词 ----------
    # 默认 backend/prompts。提示词是运维资产：改 md 重启进程即生效，不需要重新部署代码。
    prompts_dir: Path = BACKEND_ROOT / "prompts"
    #: 操作手册目录（Skills）。空目录或缺失都只是「没有技能」，不影响启动。
    skills_dir: Path = BACKEND_ROOT / "skills"
    #: 子 Agent 声明目录（YAML）；不存在就用内置声明
    subagents_dir: Path = BACKEND_ROOT / "subagents"

    # ---------- 沙箱 ----------
    #: 默认关闭：能跑模型给的代码是高风险能力，必须是显式开启。
    sandbox_enabled: bool = False
    sandbox_image: str = "python:3.13-slim"
    sandbox_timeout_seconds: float = Field(default=5.0, gt=0, le=60)
    #: 出图单独一套超时：matplotlib 首次启动要扫字体表（没烤缓存的话 1~3 秒），
    #: 用算账的 5 秒去卡它，结果就是「图表偶尔失败」这种最难受的故障。
    sandbox_chart_timeout_seconds: float = Field(default=25.0, gt=0, le=120)
    #: 预热容器数。0 = 每次新起一个容器（慢但简单）；>0 则复用空转容器
    sandbox_pool_size: int = Field(default=0, ge=0, le=8)
    #: 关掉它要显式写 False：Docker 默认档允许 ptrace 等一批沙箱用不到的系统调用。
    sandbox_seccomp: bool = True
    #: 不给就用随仓库发布的那份允许表（backend/config/sandbox-seccomp.json）。
    sandbox_seccomp_profile: Path | None = None

    # ---------- 联网工具 ----------
    #: 默认关闭：外部请求是新的故障源与合规面（内网出口、数据外发）。
    web_tools_enabled: bool = False

    # ---------- 持久化 ----------
    # 留空 = 只用内存（重启即丢）。填了就连 MongoDB；连不上默认启动失败，
    # 见 STORAGE_ALLOW_LOCAL_FALLBACK 的那条注释。
    mongo_uri: str | None = None
    mongo_db: str = "autoparts"
    #: true 才允许「Mongo 连不上 → 退回内存并打 ERROR」。默认 false：
    #: 持久化是用户以为已经生效的承诺，静默降级会让人在重启后才发现数据没了。
    storage_allow_local_fallback: bool = False

    # ---------- 长期记忆 ----------
    # 记忆是增强：关掉只是不再写/注入，对话主流程不受影响。
    #: 关掉后 remember / read_memory 不注册，提示词也不提记忆（避免模型空调用）
    memory_tools_enabled: bool = True
    #: 单条 remember 的内容上限。记忆越长越像日志，日志不该进上下文。
    memory_max_note_chars: int = Field(default=200, ge=20, le=2000)
    memory_episode_summary_chars: int = Field(default=400, ge=80, le=4000)
    #: 每位用户保留的情节条数，超出删最旧
    memory_max_episodes: int = Field(default=200, ge=10, le=5000)
    #: preferences.notes 条数上限
    memory_max_notes: int = Field(default=20, ge=1, le=200)
    memory_max_recent_queries: int = Field(default=5, ge=0, le=50)
    memory_max_recent_suppliers: int = Field(default=10, ge=0, le=100)
    #: 注入时只看最近几天的情节（更早的靠 read_memory 按需检索）
    memory_warm_episode_days: int = Field(default=7, ge=0, le=365)
    memory_max_warm_episodes: int = Field(default=5, ge=0, le=50)
    #: 注入段落里每条内容截到多少字
    memory_warm_brief_chars: int = Field(default=160, ge=40, le=1000)
    #: 注入段落缓存秒数；0 = 每轮重算（存储读放大）
    memory_warm_cache_seconds: int = Field(default=60, ge=0, le=3600)
    #: read_memory 默认返回条数
    memory_retrieval_k: int = Field(default=5, ge=1, le=20)

    # ---------- Harness ----------
    # 声明式流程配置：改这里不用改代码；写坏了会降级并打 ERROR 日志。
    harness_config: Path = BACKEND_ROOT / "harness.yaml"

    # ---------- 追踪（可选） ----------
    # 配了 key 且装了 langfuse 包才启用；否则只打本地结构化日志。
    langfuse_public_key: SecretStr | None = None
    langfuse_secret_key: SecretStr | None = None
    langfuse_host: str = "https://cloud.langfuse.com"

    # ---------- 上下文压缩 ----------
    # 长会话必须压缩，否则迟早撑爆上下文：参考实现靠 deepagents 自带的摘要中间件，
    # 这里显式装一个（``SummarizationMiddleware``），阈值可配。
    summarize_enabled: bool = True
    #: 触发压缩的 token 数。deepseek-chat 上下文 64k，留一半余量给系统提示与工具结果。
    summary_trigger_tokens: int = Field(default=48_000, ge=4_000, le=1_000_000)
    #: 压缩后保留多少条最近消息（AI/Tool 成对保留由中间件保证）。
    summary_keep_messages: int = Field(default=20, ge=2, le=200)

    # ---------- Agent ----------
    #: 一个回合里允许几次模型调用 / 几次工具调用。超了就把回合停掉：
    #: 模型陷进工具循环时会一直调下去，每次看起来都「有进展」，止损只能靠这两道上限。
    max_model_calls: int = Field(default=50, ge=1, le=500)
    max_tool_calls: int = Field(default=30, ge=1, le=500)

    # ---------- LLM ----------
    # 不设成必填：MCP Server、假 ERP 这些进程根本不调模型，凭什么要它们提供 LLM 密钥。
    # 需要模型的地方显式调 ``require_llm_key()``，缺了就在那个进程启动时报错。
    deepseek_api_key: SecretStr | None = None
    # 只要目标宿主持 OpenAI 兼容协议，换家只需改这两行：base_url 指到它，
    # 变量名里的 deepseek 是历史包袱，值是别家的 key 也能用。
    llm_base_url: str = "https://api.deepseek.com"
    #: 主循环模型名。留空 = ``TOOL_PROFILE`` 的实现默认值（deepseek-chat）。
    #: 换成别家的名字时，调用姿态（温度、max_tokens、可绑工具）仍沿用 TOOL_PROFILE。
    llm_model: str | None = None
    #: 评审/分析模型名。留空 = ``THINKING_PROFILE`` 默认；
    #: ``harness.yaml: review.model`` 写了具体名字时以那份为准（那是流程配置）。
    llm_thinking_model: str | None = None

    # ---------- ERP 后端 ----------
    erp_base_url: str = "http://127.0.0.1:8081"
    erp_timeout_seconds: float = Field(default=15.0, gt=0, le=120)
    erp_max_retries: int = Field(default=2, ge=0, le=5)

    # ---------- MCP Server ----------
    # MCP Server
    mcp_host: str = "0.0.0.0"  # noqa: S104 - 容器/内网部署需要监听全部网卡，对外由网关收敛
    mcp_port: int = Field(default=9000, ge=1, le=65_535)
    #: 单页条数上限。默认 100（与参考实现一致）：再大就不是分页，是一次性搬库。
    mcp_max_page_size: int = Field(default=100, ge=1, le=1000)
    #: 工具结果超输出预算时，把全量落盘到这里，信封里只给 artifacts 引用。
    #: 留空 = 不落盘（信封行为与没有这个能力时完全一致）。
    tool_result_dump_dir: Path | None = None
    #: 单个工具结果的输出预算。3000 token / 8000 字符是「够看一屏表格、又不会
    #: 把上下文挤爆」的经验值：预算给小了会频繁截断，给大了等于没有预算。
    tool_result_max_tokens: int = Field(default=3000, ge=200, le=100_000)
    tool_result_max_chars: int = Field(default=8000, ge=200, le=500_000)

    # ---------- HTTP API ----------
    api_port: int = Field(default=8000, ge=1, le=65_535)
    #: 允许跨域访问的来源。默认全开只适用于开发；生产写具体域名（逗号分隔）。
    #: 前后端分端口部署时没有它，浏览器会直接拦掉所有请求。
    cors_origins: list[str] = Field(default_factory=lambda: ["*"])

    # ---------- 校验 ----------
    @field_validator("deepseek_api_key")
    @classmethod
    def _check_key_shape(cls, value: SecretStr | None) -> SecretStr | None:
        # 空字符串等同于没填：.env.example 里就是 `DEEPSEEK_API_KEY=`，照拄一份后
        # 假 ERP / MCP Server 仍应能启动（它们不调模型，见 require_llm_key 的注释）
        if value is None or not value.get_secret_value().strip():
            return None
        if len(value.get_secret_value().strip()) < 8:
            raise ValueError("长度至少 8 位，看起来不是一个有效的 API Key")
        return value

    @field_validator("llm_base_url", "erp_base_url")
    @classmethod
    def _check_url(cls, value: str) -> str:
        # 不引 AnyUrl：它会静默补尾斜杠、改写路径，反而让人对不上实际请求地址
        candidate = value.strip()
        if not candidate.startswith(("http://", "https://")):
            raise ValueError("必须以 http:// 或 https:// 开头")
        return candidate.rstrip("/")

    @field_validator("llm_model", "llm_thinking_model")
    @classmethod
    def _blank_model_is_default(cls, value: str | None) -> str | None:
        # 留空/纯空白 = 用实现里的默认模型名（compose 里 ${LLM_MODEL:-} 就是空串）
        if value is None or not value.strip():
            return None
        return value.strip()

    @field_validator("mcp_host")
    @classmethod
    def _check_not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("不能为空字符串")
        return value.strip()

    @field_validator("cors_origins", mode="before")
    @classmethod
    def _split_origins(cls, value: object) -> object:
        """`.env` / compose 里传进来的是一整串（`*` 或 `a,b`），先切开再校验。

        不切开就得靠 pydantic-settings 的 json 解码，而 `CORS_ORIGINS=*` 会直接
        在读取阶段抛 SettingsError——文档写的是逗号分隔，实现要跟文档一致。
        """
        if isinstance(value, str):
            return [item.strip() for item in value.split(",") if item.strip()]
        return value

    @field_validator("cors_origins")
    @classmethod
    def _check_origins(cls, value: list[str]) -> list[str]:
        cleaned = [item.strip() for item in value if item.strip()]
        if not cleaned:
            # 空列表会让 CORSMiddleware 一句都不放行，看起来像「前端挂了」
            raise ValueError("不能为空；要么写 '*'，要么写具体来源，例：https://a.example.com")
        return cleaned

    # ---------- 派生 ----------
    def require_llm_key(self) -> SecretStr:
        """取 LLM 密钥。只有真正调模型的进程才需要它。"""
        if self.deepseek_api_key is None:
            raise ConfigError(
                "DEEPSEEK_API_KEY 未配置",
                hint="在 backend/.env 里填写 DEEPSEEK_API_KEY；MCP Server 和假 ERP 不需要它",
            )
        return self.deepseek_api_key

    @property
    def mcp_sse_url(self) -> str:
        """MCP 客户端连接地址。

        监听地址是 0.0.0.0 时不能拿去连（它是「所有网卡」的占位写法），
        客户端要用回环地址。
        """
        host = _LOOPBACK if self.mcp_host == "0.0.0.0" else self.mcp_host  # noqa: S104
        return f"http://{host}:{self.mcp_port}/sse"

    @property
    def graph_recursion_limit(self) -> int:
        """主图最大步数（LangGraph 的 ``recursion_limit``）。

        LangGraph 默认只有 25 步。本项目自己的止损是 ``MAX_MODEL_CALLS`` /
        ``MAX_TOOL_CALLS``，而一次模型调用加一次工具回填往往就吃掉 3～4 个超步，
        四阶段中间件还要推进——于是**图上先炸**，报的是「Recursion limit of 25
        reached」，一个只有我们自己才看得懂的错误，而不是「模型调用次数超限」
        那条能照着做的提示。

        所以按调用上限放大：保证 ``CallLimitMiddleware`` 先到，图只当个宽容的兜底。
        """
        return 4 * (self.max_model_calls + self.max_tool_calls) + 20

    def safe_dict(self) -> dict[str, object]:
        """可安全写进日志/启动信息的配置快照。"""
        return {
            "app_env": self.app_env,
            "log_level": self.log_level,
            "llm_base_url": self.llm_base_url,
            "llm_model": self.llm_model or "default",
            "llm_thinking_model": self.llm_thinking_model or "default",
            "deepseek_api_key": "***" if self.deepseek_api_key is not None else "",
            "erp_base_url": self.erp_base_url,
            "erp_timeout_seconds": self.erp_timeout_seconds,
            "erp_max_retries": self.erp_max_retries,
            "prompts_dir": str(self.prompts_dir),
            "skills_dir": str(self.skills_dir),
            "subagents_dir": str(self.subagents_dir),
            "mongo_db": self.mongo_db if self.mongo_uri else None,
            "harness_config": str(self.harness_config),
            "sandbox_enabled": self.sandbox_enabled,
            "sandbox_pool_size": self.sandbox_pool_size,
            "sandbox_image": self.sandbox_image,
            "sandbox_seccomp": self.sandbox_seccomp,
            "web_tools_enabled": self.web_tools_enabled,
            "tool_result_dump_dir": str(self.tool_result_dump_dir or ""),
            "mcp_sse_url": self.mcp_sse_url,
            "api_port": self.api_port,
            "cors_origins": self.cors_origins,
        }


def _format_validation_error(exc: ValidationError) -> str:
    """把 pydantic 的报错整理成人能直接照做的一句话。

    只取 loc 与 msg，**不取 input**：input 里可能是密钥明文。
    """
    problems = []
    for error in exc.errors():
        field = ".".join(str(part) for part in error["loc"]) or "<root>"
        problems.append(f"{field.upper()} -> {error['msg']}")
    return "配置校验未通过：" + "；".join(problems)


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """取配置单例。校验失败抛 ConfigError，进程启动阶段就失败。"""
    try:
        # `_env_file` 是 pydantic-settings 文档明确支持的运行期参数，但它的类型标注里
        # 没暴露出来，所以这里必须局部忽略。开启 warn_unused_ignores 后，等上游补上
        # 类型会变成「无用忽略」报错，提醒我们删掉这行。
        return Settings(_env_file=ENV_FILE if ENV_FILE.exists() else None)  # type: ignore[call-arg]
    except ValidationError as exc:
        raise ConfigError(_format_validation_error(exc)) from exc


def reset_settings_cache() -> None:
    """仅供测试使用：清缓存后重新读取环境变量。"""
    get_settings.cache_clear()
