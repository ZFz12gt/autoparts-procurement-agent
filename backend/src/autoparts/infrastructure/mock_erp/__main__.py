"""``python -m autoparts.infrastructure.mock_erp``

默认监听 127.0.0.1:8081，与 backend/.env.example 里的 ERP_BASE_URL 对齐。
"""

from __future__ import annotations

import argparse

import uvicorn

from .app import create_app


def main() -> None:
    parser = argparse.ArgumentParser(description="启动演示用假 ERP")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8081)
    args = parser.parse_args()

    uvicorn.run(create_app(), host=args.host, port=args.port, log_level="warning")


if __name__ == "__main__":  # pragma: no cover - 只在 python -m 时执行
    main()
