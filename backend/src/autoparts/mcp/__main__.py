"""``python -m autoparts.mcp`` —— 启动 MCP Server（SSE）。"""

from .server import main

if __name__ == "__main__":  # pragma: no cover - 只在 python -m 时执行
    main()
