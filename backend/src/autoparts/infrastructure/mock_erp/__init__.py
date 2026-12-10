"""演示用假 ERP：内存数据 + FastAPI，用于在无真实 ERP 时跑通全链路。"""

from .app import create_app
from .store import MockErpStore

__all__ = ["MockErpStore", "create_app"]
