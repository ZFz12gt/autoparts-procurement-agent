"""``python -m autoparts.api`` —— 本地起 HTTP 服务（生产用 uvicorn/gunicorn 托管）。"""

from __future__ import annotations

import uvicorn

from ..settings import get_settings
from .app import create_app


def main() -> None:  # pragma: no cover - 进程入口，逻辑都在 create_app 里
    settings = get_settings()
    uvicorn.run(create_app(settings=settings), host="0.0.0.0", port=settings.api_port)  # noqa: S104


if __name__ == "__main__":  # pragma: no cover
    main()
