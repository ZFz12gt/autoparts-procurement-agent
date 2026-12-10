"""命令行入口：``python -m autoparts.agent "查一下低库存"``。

用途是「不启前端也能验收 Agent」。它按真实拓扑连 MCP Server（SSE），而不是把服务器
塞进进程里——否则本地跑通、部署时才发现连接配置写错。
"""

from __future__ import annotations

import asyncio
import sys

from ..settings import get_settings
from ..shared.log import configure_logging, get_logger
from .mcp_tools import open_tools
from .runtime import ask, build_agent

__all__ = ["main"]

logger = get_logger(__name__)


async def _run(question: str) -> str:
    settings = get_settings()
    async with open_tools(settings.mcp_sse_url) as tools:
        logger.info("agent ready: tools=%s mcp=%s", len(tools), settings.mcp_sse_url)
        runtime = build_agent(tools)
        return await ask(runtime, question)


def main(argv: list[str] | None = None) -> int:
    arguments = sys.argv[1:] if argv is None else argv
    if not arguments:
        print('用法：python -m autoparts.agent "查一下低库存"')
        return 2

    configure_logging()
    try:
        answer = asyncio.run(_run(" ".join(arguments)))
    except KeyboardInterrupt:
        return 130
    except Exception as exc:  # 边界：CLI 不该把 traceback 糊在用户脸上
        print(f"出错了：{exc}", file=sys.stderr)
        return 1
    print(answer)
    return 0


if __name__ == "__main__":  # pragma: no cover - 只在 python -m 时执行
    raise SystemExit(main())
