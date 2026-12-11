"""沙箱工作区：一块**跨轮保留**的可写目录，挂在容器的 ``/work``。

为什么要有它：一次性容器算得对，但模型没法「先写个脚本、跑、看报错、改一行再跑」——
每一轮都是从零开始，脚本只能一次给全。有了工作区，第一步写文件、第二步跑、第三步改，
和人在终端里干活是同一个节奏。

三个关键决定：

1. **工作区在宿主，不在容器**。容器照旧一次性（用完就删），持久化只发生在宿主目录上。
   这样不必让容器活着，也就不需要租约、热替换、泄漏清理那一套。
2. **按用户分桶**，和沙箱容器同一个粒度。不同用户不共用目录，避免「读到上一个人的草稿」。
3. **配额在入口卡死**：单文件 200KB、总量 2MB、文件数 50。写不进去比写进去把盘吃光好，
   而且模型看到的是人话报错，能自己收敛。

进程退出时整个根目录删掉：工作区是「这一段时间的草稿」，不是用户资产（要长期留的东西
走产物库）。
"""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import tempfile
from dataclasses import dataclass
from pathlib import Path

from ..shared.errors import ParamError
from ..shared.log import get_logger

__all__ = [
    "MAX_FILES",
    "MAX_FILE_BYTES",
    "MAX_TOTAL_BYTES",
    "WORKSPACE_DIR",
    "Workspace",
    "WorkspaceFile",
    "create_workspace",
]

logger = get_logger(__name__)

#: 容器里工作区的挂载点。写死是为了让提示词、工具与脚本能引用同一个路径。
WORKSPACE_DIR = "/work"

#: 配额。按「一份草稿」的尺度取，不是按「网盘」。
MAX_FILES = 50
MAX_FILE_BYTES = 200_000
MAX_TOTAL_BYTES = 2_000_000

#: 文件名白名单：允许子目录，但不允许 ``..``、绝对路径、控制字符。
_SAFE_NAME = re.compile(r"^[^\\:*?\"<>|\x00-\x1f]{1,120}$")


@dataclass(frozen=True, slots=True)
class WorkspaceFile:
    """工作区里的一个文件。``path`` 是相对工作区根的路径（用 / 分隔）。"""

    path: str
    size: int

    def to_payload(self) -> dict[str, object]:
        return {"path": self.path, "size": self.size}


class Workspace:
    """按用户分目录的工作区。所有方法都只碰 ``root`` 之下的东西。"""

    def __init__(self, root: Path) -> None:
        self._root = root
        self._root.mkdir(parents=True, exist_ok=True)

    @property
    def root(self) -> Path:
        return self._root

    def of(self, user: str) -> Path:
        """拿到某个用户的目录（不存在就建）。用户名要洗一遍才能当目录名。"""
        directory = self._root / _dir_of(user)
        directory.mkdir(parents=True, exist_ok=True)
        # 统一成 realpath：Windows 上同一个目录可能同时存在长名与 8.3 短名，
        # 两种写法混用会让 relative_to / 前缀判断莫名其妙地失败。
        return Path(os.path.realpath(directory))

    def list(self, user: str) -> tuple[WorkspaceFile, ...]:
        base = self.of(user)
        found: list[WorkspaceFile] = []
        for path in sorted(base.rglob("*")):
            if path.is_file() and not path.is_symlink():
                found.append(
                    WorkspaceFile(
                        path=path.relative_to(base).as_posix(), size=path.stat().st_size
                    )
                )
        return tuple(found)

    def read(self, user: str, name: str) -> bytes:
        path = self._resolve(user, name)
        if not path.is_file():
            available = "、".join(item.path for item in self.list(user)) or "（空的）"
            raise ParamError(f"工作区里没有 {name}", hint=f"现在是这些：{available}")
        if path.stat().st_size > MAX_FILE_BYTES:
            raise ParamError(
                f"{name} 太大（超过 {MAX_FILE_BYTES} 字节）",
                hint="只读自己写进去的草稿；大文件走产物库下载",
            )
        return path.read_bytes()

    def write(self, user: str, name: str, content: str) -> WorkspaceFile:
        path = self._resolve(user, name)
        data = content.encode("utf-8")
        if len(data) > MAX_FILE_BYTES:
            raise ParamError(
                f"{name} 超过单文件上限（{MAX_FILE_BYTES} 字节）",
                hint="拆成几个文件，或者只写关键片段",
            )
        self._check_quota(user, path, len(data))
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return WorkspaceFile(path=path.relative_to(self.of(user)).as_posix(), size=len(data))

    def clear(self, user: str) -> None:
        """删掉某个用户的整块工作区（会话/用户被删时调用）。"""
        directory = self._root / _dir_of(user)
        if directory.exists():
            shutil.rmtree(directory, ignore_errors=True)

    def close(self) -> None:
        shutil.rmtree(self._root, ignore_errors=True)

    def _resolve(self, user: str, name: str) -> Path:
        """把名字解析成真实路径，并保证它落在该用户目录内。"""
        raw = (name or "").strip().replace("\\", "/")
        if not raw:
            raise ParamError("文件名不能为空", hint="例如 notes.md 或 steps/step1.py")
        if raw.startswith("/") or raw.startswith("./"):
            raw = raw.lstrip("/").removeprefix("./")
        if any(part in ("", ".", "..") for part in raw.split("/")):
            # `..` 是路径穿越的最小形态；单点与空段也不接受，避免歧义
            raise ParamError(f"文件名不合法：{name}", hint="只写相对路径，不能有 ..")
        if not _SAFE_NAME.match(raw):
            raise ParamError(f"文件名里有不支持的字符：{name}")
        # realpath 而不是 resolve：Windows 上同一目录可能同时有长名和 8.3 短名，
        # 两边用不同的写法比较就会把「自己人」判成「外面的路径」。
        base = self.of(user)
        target = Path(os.path.realpath(base / raw))
        if base not in target.parents and target != base:
            # resolve 之后再比一次：符号链接也能把路径指到外面去
            raise ParamError(f"文件名不合法：{name}")
        return target

    def _check_quota(self, user: str, target: Path, incoming: int) -> None:
        files = [item for item in self.list(user) if self._resolve(user, item.path) != target]
        if len(files) >= MAX_FILES:
            raise ParamError(
                f"工作区最多 {MAX_FILES} 个文件",
                hint="先删掉不用的，或者合并成一个脚本",
            )
        total = sum(item.size for item in files) + incoming
        if total > MAX_TOTAL_BYTES:
            raise ParamError(
                f"工作区总量会超过 {MAX_TOTAL_BYTES} 字节",
                hint="清一下旧的草稿；要给用户的大文件写到 /output",
            )


def _dir_of(user: str) -> str:
    """用户名 → 安全的目录名。非法字符统一换掉，再加一段哈希防撞名。"""
    cleaned = re.sub(r"[^A-Za-z0-9_-]", "_", user or "anon")[:32] or "anon"
    digest = hashlib.sha256((user or "anon").encode("utf-8")).hexdigest()[:8]
    return f"{cleaned}-{digest}"


def create_workspace() -> Workspace:
    """进程级工作区根目录。用 mkdtemp：本机临时目录 + 随机后缀，不会跟别人撞。"""
    return Workspace(Path(tempfile.mkdtemp(prefix="autoparts-work-")))
