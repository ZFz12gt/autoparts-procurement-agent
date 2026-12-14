"""记忆工具：``remember`` / ``read_memory``。

两个入口，分工不同：
- 写入是**显式**的（用户说「记住…」时才写），因为写错一次会被之后每一轮引用；
- 读取是**按需**的：系统提示里已经有 warm brief（稳定偏好 + 近期任务），更早的细节
  才用 ``read_memory`` 检索。

用户身份取自 ContextVar 而不是工具参数：它一旦出现在签名里，模型就有机会改写它，
那就成了「模型可以冒用别人的记忆」。
"""

from __future__ import annotations

from langchain_core.tools import BaseTool, tool

from ...shared.errors import ParamError
from ...shared.log import get_logger
from ..observability import event
from ..request_scope import current_user
from .backend import MemoryBackend
from .config import DEFAULT_MEMORY_CONFIG, MemoryConfig
from .keeper import MemoryKeeper
from .middlewares import invalidate
from .namespaces import SEMANTIC_KINDS

__all__ = ["memory_tools"]

logger = get_logger(__name__)

_MAX_LIMIT = 20


def memory_tools(
    backend: MemoryBackend | None, config: MemoryConfig | None = None
) -> list[BaseTool]:
    """造两个记忆工具。``backend`` 为 None 时仍注册（返回「不可用」而不是消失），
    免得提示词里提到的工具在降级模式下不存在，模型只能干瞪眼。"""
    cfg = config or DEFAULT_MEMORY_CONFIG

    def keeper() -> MemoryKeeper:
        return MemoryKeeper(backend, current_user(), cfg)

    @tool("remember")
    def remember(content: str, key: str = "", memory_type: str = "semantic") -> str:
        """把需要长期记住的信息写进用户记忆，后续会话自动生效。

        当用户说「记住…」「以后都…」「默认…」时调用本工具，而不是只在当前回答里应付。

        key 是冲突键：同一 key 再次写入会替换旧值（例如图表偏好用
        ``preferred_chart_type``）；留空则按内容自动生成。
        memory_type 取 ``semantic``（事实/偏好，默认）或 ``procedural``（做事的方法）。
        """
        text = (content or "").strip()
        if not text:
            raise ParamError("记忆内容不能为空", hint="写成一句稳定的事实，例如「下单默认现结」")
        if len(text) > cfg.max_note_chars:
            raise ParamError(
                f"记忆太长了（{len(text)} 字）",
                hint=f"压到 {cfg.max_note_chars} 字以内，只留结论，不要贴原始数据",
            )
        kind = (memory_type or "semantic").strip().lower()
        if kind not in SEMANTIC_KINDS:
            raise ParamError(
                f"不支持的记忆类型：{memory_type}",
                hint="可选 semantic（事实/偏好）或 procedural（做法/经验）",
            )

        written = keeper().remember(text, key=key, kind=kind)
        if not written:
            return "没记住：记忆存储暂时不可用，稍后再试"
        invalidate(current_user())
        return f"已记住（{kind}）：{written['content']}"

    @tool("read_memory")
    def read_memory(query: str, limit: int | None = None) -> str:
        """检索与当前问题相关的历史记忆（跨会话）。

        出现这些情况先调用本工具，再回答：
        - 用户提到「上次」「之前」「之前那家供应商」等跨会话指代；
        - 用户问起过去做过的分析、下过的订单、得出的结论；
        - 需要沿用用户此前表达过的偏好或约定。

        limit 默认取配置（一般 5 条），超出范围会被夹到 1..20。
        """
        k = max(1, min(int(limit or cfg.retrieval_k), _MAX_LIMIT))
        text = (query or "").strip()

        def report(hits: list[tuple[str, float]]) -> None:
            """把「查了但一条没命中」也记下来。

            这是「要不要上语义检索」的判据：空召回次数 / 总轮次。
            只记日志里看不见它的话，那个决定就只能靠拍脑袋。
            """
            event("memory.read", hits=len(hits), query_chars=len(text))

        return keeper().search_text(text, k=k, on_result=report)

    return [remember, read_memory]
