"""工作区的三个工具：列、读、写。

为什么这三个工具值得存在：模型在沙箱里跑代码是**一次性**的，脚本只能一次给全。
有了工作区，它可以「先写脚本 → 跑 → 看报错 → 改一行 → 再跑」，和人在终端里一样。

工具本身只碰宿主上的工作区目录，不进容器——写文件不需要容器，跑文件才需要
（``run_python`` 会把这块目录挂到容器的 ``/work``）。
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from pathlib import Path

from langchain_core.tools import BaseTool, tool

from ..shared.envelope import ToolResult, serialize
from ..shared.errors import BusinessError
from .request_scope import current_user
from .sandbox import SandboxResult, check_code
from .workspace import MAX_FILE_BYTES, Workspace

#: 「把这段代码在沙箱里跑一遍」。app 装配时把 `sandbox.run` 包一层传进来。
WorkspaceRunner = Callable[[str, Path], Awaitable[SandboxResult]]

__all__ = [
    "LIST_TOOL",
    "MAX_FILE_BYTES",
    "READ_TOOL",
    "RUN_TOOL",
    "WRITE_TOOL",
    "WorkspaceRunner",
    "workspace_dir_for",
    "workspace_tools",
]

LIST_TOOL = "list_workspace_files"
RUN_TOOL = "run_workspace_file"
READ_TOOL = "read_workspace_file"
WRITE_TOOL = "write_workspace_file"

#: 读回来的内容上限：工作区的一个用处是「看自己上一轮写了什么」，不是把文件搬进上下文。
MAX_READ = 4000


def workspace_tools(
    workspace: Workspace, *, run: WorkspaceRunner | None = None
) -> list[BaseTool]:
    """造工具。按当前请求的用户取目录（和沙箱容器同一个粒度）。

    ``run`` 给了才有 ``run_workspace_file``：那个工具要真的进沙箱跑，没沙箱就不该出现。
    """

    @tool(LIST_TOOL)
    def list_workspace_files() -> str:
        """列出工作区里已经有的文件（跨轮保留）。改脚本前先看这里，别猜文件名。"""
        files = [item.to_payload() for item in workspace.list(current_user())]
        return serialize(ToolResult.success({"files": files, "total": len(files)}))

    @tool(READ_TOOL)
    def read_workspace_file(name: str) -> str:
        """读工作区里的一个文本文件。

        ``name`` 是相对路径（如 ``step1.py`` 或 ``steps/step1.py``）。
        内容超过 4000 字符时只回前面一段，并说明被截断。
        """
        raw = workspace.read(current_user(), name)
        text = raw.decode("utf-8", errors="replace")
        truncated = len(text) > MAX_READ
        preview = text[:MAX_READ]
        return serialize(
            ToolResult.success(
                {
                    "path": name,
                    "content": preview,
                    "truncated": truncated,
                    "bytes": len(raw),
                },
                meta={
                    "hint": "改脚本时用 write_workspace_file 覆盖，再用 run_python 跑"
                    if not truncated
                    else f"只回了前 {MAX_READ} 字符；完整大小 {len(raw)} 字节"
                },
            )
        )

    @tool(WRITE_TOOL)
    def write_workspace_file(name: str, content: str) -> str:
        """把一段文本写进工作区（跨轮保留，重名覆盖）。

        典型用法：把要跑的脚本写进来（``steps/step1.py``），再让 ``run_python``
        去 ``exec(open('/work/steps/step1.py').read())`` 或直接按需读数据。
        单文件上限 200KB；要给用户下载的文件写到 ``/output``，不要堆在这里。
        """
        saved = workspace.write(current_user(), name, content)
        return serialize(ToolResult.success(saved.to_payload()))

    if run is None:
        return [list_workspace_files, read_workspace_file, write_workspace_file]

    @tool(RUN_TOOL)
    async def run_workspace_file(name: str) -> str:
        """跑工作区里的一个 .py 文件。

        这是「改一行再跑」的路子：先用 write_workspace_file 写好，跑这个；
        报错就改那一个文件再跑一次，不用把整段代码重贴一遍。
        限制和 run_python 一样（不能联网、不能碰 /work 以外的文件），
        要交给用户下载的文件仍然写到 /output。
        """
        code = check_code(workspace.read(current_user(), name).decode("utf-8", "replace"))
        result = await run(code, workspace.of(current_user()))
        if not result.ok:
            raise BusinessError(
                f"{name} 执行失败（退出码 {result.exit_code}）",
                hint=f"改这个文件再来一次：{result.stderr.strip()[:300] or '（无输出）'}",
            )
        return f"{result.summary()}\n\n（跑的是工作区里的 {name}）"

    return [list_workspace_files, read_workspace_file, write_workspace_file, run_workspace_file]


def workspace_dir_for(workspace: Workspace) -> Path:
    """给 ``run_python`` 用的挂载源目录。读一次 ContextVar，避免工具层各写一遍。"""
    return workspace.of(current_user())


