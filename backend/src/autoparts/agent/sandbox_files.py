"""沙箱产物的两个浏览工具：列一下、取一个。

沙箱执行完的产物已经被收进产物库（``ArtifactStore``），所以这两个工具只是**视图**，
不再去碰容器：容器执行完就删了，事后 `docker cp` 是取不回来的。

为什么还要有它们（前端已经能自动展示产物卡片）：模型需要知道「这一轮之前生成过什么」。
用户问「刚才那个报表再发一次」时，模型手里没有文件名就只能瞎猜一个。
"""

from __future__ import annotations

from langchain_core.tools import BaseTool, tool

from ..shared.envelope import ToolResult, serialize
from ..shared.errors import ParamError
from .artifacts import ArtifactStore

__all__ = ["DOWNLOAD_FILE_TOOL", "LIST_FILES_TOOL", "sandbox_file_tools"]

LIST_FILES_TOOL = "list_sandbox_files"
DOWNLOAD_FILE_TOOL = "download_sandbox_file"


def sandbox_file_tools(store: ArtifactStore) -> list[BaseTool]:
    """造两个只读工具。都在产物库上操作，不进沙箱。"""

    @tool(LIST_FILES_TOOL)
    def list_sandbox_files() -> str:
        """列出当前可下载的产物（沙箱脚本或文档工具生成的都算），新的在前。

        用户说「刚才那个文件」时，先用这个确认叫什么名字。
        """
        items = [artifact.to_payload() for artifact in store.list()]
        return serialize(ToolResult.success({"files": items, "total": len(items)}))

    @tool(DOWNLOAD_FILE_TOOL)
    def download_sandbox_file(name: str) -> str:
        """按文件名或产物 id 取下载链接。

        ``name`` 可以写文件名（``report.csv``）也可以写 id。找不到时会把可用的列出来。
        """
        wanted = name.strip()
        if not wanted:
            raise ParamError("要取哪个文件？", hint="先用 list_sandbox_files 看有哪些")
        available = store.list()
        for artifact in available:
            if wanted in (artifact.id, artifact.filename):
                return serialize(ToolResult.success(artifact.to_payload()))
        names = "、".join(artifact.filename for artifact in available) or "（还没有任何产物）"
        raise ParamError(f"没有这个产物：{wanted}", hint=f"可下载的有：{names}")

    return [list_sandbox_files, download_sandbox_file]
