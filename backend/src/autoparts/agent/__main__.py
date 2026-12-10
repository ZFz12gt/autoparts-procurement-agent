"""``python -m autoparts.agent`` —— 命令行跑一轮对话。"""

from .cli import main

if __name__ == "__main__":  # pragma: no cover - 只在 python -m 时执行
    raise SystemExit(main())
