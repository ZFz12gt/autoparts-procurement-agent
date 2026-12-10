"""文档生成：把一段内容变成用户能下载的文件（Markdown / HTML / CSV / JSON / 纯文本）。

为什么不让模型直接把文件内容吐在对话里：
- 内容一长，对话就不可读了，而且下一次对话它还在上下文里占预算；
- 用户要的是「能拿去用的文件」，不是聊天记录里的代码块。

为什么格式由工具校验而不是让模型自由发挥：
模型给 ``format="pdf"`` 是很常见的——它不知道后端不支持。此时必须明确报错并列出
支持的格式，而不是悄悄按 markdown 存下来：用户下载到一个后缀是 .md 的「PDF」，
比报错更让人不信任系统。
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass
from typing import Literal

from langchain_core.tools import BaseTool, tool
from pydantic import BaseModel, Field

from ..shared.envelope import ToolResult, serialize
from ..shared.errors import ParamError
from .artifacts import ArtifactStore

__all__ = [
    "FORMATS",
    "MAX_CONTENT",
    "MAX_ROWS",
    "DocumentSpec",
    "TableSpec",
    "build_document",
    "build_table",
    "document_tool",
    "table_tool",
]

#: 支持格式 → (扩展名, MIME)。表驱动，加格式只改这里一处。
FORMATS: dict[str, tuple[str, str]] = {
    "markdown": (".md", "text/markdown; charset=utf-8"),
    "html": (".html", "text/html; charset=utf-8"),
    "csv": (".csv", "text/csv; charset=utf-8"),
    "json": (".json", "application/json; charset=utf-8"),
    "text": (".txt", "text/plain; charset=utf-8"),
}

#: 正文上限。超过就该分节生成，而不是让一次工具调用撑爆上下文与下载体验。
MAX_CONTENT = 20_000

#: 表格最多多少行（含表头）。再多请先汇总。
MAX_ROWS = 200

Format = Literal["markdown", "html", "csv", "json", "text"]


@dataclass(frozen=True, slots=True)
class DocumentSpec:
    title: str
    content: str
    format: str = "markdown"
    filename: str = ""


def _stamp() -> str:
    return time.strftime("%Y%m%d_%H%M%S")


def _safe_name(raw: str) -> str:
    """文件名只留安全字符。

    路径分隔符必须挡掉：``../../etc/passwd`` 这种标题一旦进了 Content-Disposition，
    下载端怎么处理就由客户端决定了。中文保留（``isalnum()`` 对 CJK 为真），
    其余一律换成下划线。
    """
    cleaned = "".join(char if char.isalnum() or char in "-_" else "_" for char in raw.strip())
    cleaned = cleaned.strip("_")
    return cleaned[:60] or "document"


def _named(title: str, filename: str, extension: str) -> str:
    """文件名 = 词干 + 时间戳 + 后缀。时间戳是刚需：同名生成两次不该互相覆盖。"""
    stem = _safe_name(filename) if filename.strip() else _safe_name(title)
    return f"{stem}_{_stamp()}{extension}"


def _checked(spec: DocumentSpec) -> tuple[str, str, bytes]:
    """校验并渲染。返回 (文件名, MIME, 字节)。所有拒绝都带 hint。"""
    title = spec.title.strip()
    if not title:
        raise ParamError("标题为空", hint="给文档一个能看懂的名字，例如「6 月采购分析」")
    fmt = spec.format.strip().lower()
    if fmt not in FORMATS:
        raise ParamError(
            f"不支持的格式 {spec.format}",
            hint=f"可选：{'、'.join(FORMATS)}；要 PDF 请先存 markdown 再另存",
        )
    content = spec.content.strip()
    if not content:
        raise ParamError("内容为空", hint="先把要写的内容准备好；空文件对用户没有价值")
    if len(content) > MAX_CONTENT:
        raise ParamError(
            f"内容过长（{len(content)} 字，上限 {MAX_CONTENT}）",
            hint="拆成多份文档，或只导出用户要看的部分",
        )

    body = _render(fmt, title, content)
    extension, media_type = FORMATS[fmt]
    return _named(title, spec.filename, extension), media_type, body.encode("utf-8")


def _render(fmt: str, title: str, content: str) -> str:
    """按格式包装。CSV/JSON 只做轻量校验——模型给的内容通常已经是 CSV/JSON 了。"""
    if fmt == "markdown":
        return f"# {title}\n\n{content}\n"
    if fmt == "html":
        return (
            "<!doctype html>\n<html lang=\"zh-CN\">\n<head>\n"
            '<meta charset="utf-8">\n'
            f"<title>{_escape(title)}</title>\n"
            "<style>body{font-family:system-ui,sans-serif;max-width:820px;margin:40px auto;"
            "line-height:1.7;padding:0 16px}table{border-collapse:collapse}"
            "td,th{border:1px solid #ddd;padding:6px 10px}</style>\n"
            f"</head>\n<body>\n<h1>{_escape(title)}</h1>\n<pre>{_escape(content)}</pre>\n"
            "</body>\n</html>\n"
        )
    if fmt == "json":
        try:
            json.loads(content)
        except ValueError as exc:
            raise ParamError(
                f"内容不是合法 JSON：{exc}",
                hint="检查引号与逗号；也可以改用 csv 或 markdown 格式",
            ) from exc
        return content if content.endswith("\n") else f"{content}\n"
    if fmt == "csv":
        rows = [line for line in content.splitlines() if line.strip()]
        if len(rows) < 2:
            raise ParamError(
                "CSV 至少要有一行表头 + 一行数据",
                hint="用逗号分隔列；只有一行的话改用 markdown 表格或纯文本",
            )
        return "\n".join(rows) + "\n"
    return f"{title}\n{'=' * len(title)}\n\n{content}\n"


def _escape(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def build_document(spec: DocumentSpec) -> tuple[str, str, bytes]:
    """渲染一份文档，返回 (文件名, MIME, 内容)。校验失败抛 ``ParamError``。"""
    return _checked(spec)


class DocumentInput(BaseModel):
    title: str = Field(description="文档标题，会写进文件名")
    content: str = Field(description=f"正文，最长 {MAX_CONTENT} 字")
    # 用 str 而不是 Literal：格式错要给模型一条带 hint 的 ParamError（列出可选值），
    # 而 Literal 会让 pydantic 在工具入口就把它拦成 ValidationError，模型只看到一串 schema 报错。
    format: str = Field(default="markdown", description="markdown/html/csv/json/text")
    filename: str | None = Field(default=None, description="文件名（不含扩展名），留空按标题取")


def document_tool(store: ArtifactStore) -> BaseTool:
    """造一个 generate_document 工具。产物进 ``store``，返回下载信息。"""

    @tool("generate_document", args_schema=DocumentInput)
    def generate_document(
        title: str,
        content: str,
        format: str = "markdown",
        filename: str | None = None,
    ) -> str:
        """把分析结果、报告、导出数据写成可下载的文件。

        用户说「给我一份报告 / 导出成表格 / 我要下载」时用。正文要基于工具查到的真实数据，
        不要编数字。只支持 markdown/html/csv/json/text，别的格式会报错。
        """
        name, media_type, body = build_document(
            DocumentSpec(title=title, content=content, format=format, filename=filename or "")
        )
        artifact = store.put(name, media_type, body)
        return serialize(
            ToolResult.success(
                {
                    "kind": "artifact",
                    "title": title.strip(),
                    "artifact": artifact.to_payload(),
                }
            )
        )

    return generate_document


class TableSpec(BaseModel):
    """表格入参。必须是 pydantic 模型：它同时充当工具的 args_schema。"""

    title: str = Field(description="表格标题，会写进文件名")
    columns: list[str] = Field(description="表头，列数 1..12")
    rows: list[list[str]] = Field(description=f"数据行，最多 {MAX_ROWS} 行，每行列数要与表头一致")
    format: Literal["csv", "markdown"] = Field(default="csv", description="csv 或 markdown")


def build_table(spec: TableSpec) -> tuple[str, str, bytes]:
    """表格 → 文件。列数要对齐，否则渲染出来是错位的表，比没有更糟。"""
    title = spec.title.strip()
    if not title:
        raise ParamError("表格没有标题", hint="给表一个能看懂的名字，例如「供应商报价对比」")
    columns = [column.strip() for column in spec.columns]
    if not columns or any(not column for column in columns):
        raise ParamError("表头有空列", hint="每一列都要有名字，否则用户看不懂这列是什么")
    if not spec.rows:
        raise ParamError("表格没有数据行", hint="先查数据；空表不用生成")
    if len(spec.rows) > MAX_ROWS:
        raise ParamError(
            f"行数过多（{len(spec.rows)}，上限 {MAX_ROWS}）",
            hint="先汇总再导出，或只导出前若干行",
        )
    width = len(columns)
    for index, row in enumerate(spec.rows, start=1):
        if len(row) != width:
            raise ParamError(
                f"第 {index} 行有 {len(row)} 列，表头是 {width} 列",
                hint="每一行的列数必须与表头一致，缺的用空字符串占位",
            )

    if spec.format == "csv":
        extension, media_type = FORMATS["csv"]
        lines = [",".join(_csv_cell(cell) for cell in columns)]
        lines.extend(",".join(_csv_cell(cell) for cell in row) for row in spec.rows)
        body = "\n".join(lines) + "\n"
    elif spec.format == "markdown":
        extension, media_type = FORMATS["markdown"]
        rows = "\n".join(
            "| " + " | ".join(_cell(cell) for cell in row) + " |" for row in spec.rows
        )
        body = (
            f"# {title}\n\n"
            "| " + " | ".join(columns) + " |\n"
            "| " + " | ".join("---" for _ in columns) + " |\n"
            f"{rows}\n"
        )
    else:
        raise ParamError(
            f"不支持的表格格式 {spec.format}",
            hint="可选：csv（Excel 可开）、markdown（贴文档里）",
        )

    return _named(title, "", extension), media_type, body.encode("utf-8")


def _cell(value: str) -> str:
    return str(value).replace("|", "\\|").replace("\n", " ")


def _csv_cell(value: str) -> str:
    """CSV 转义：逗号、引号、换行都要包引号，否则 Excel 打开会错列。"""
    text = str(value)
    if any(char in text for char in ',"\n'):
        return '"' + text.replace('"', '""') + '"'
    return text


def table_tool(store: ArtifactStore) -> BaseTool:
    """造一个 generate_table_report 工具：模型只给表头和数据，格式由这里保证。"""

    @tool("generate_table_report", args_schema=TableSpec)
    def generate_table_report(
        title: str,
        columns: list[str],
        rows: list[list[str]],
        format: Literal["markdown", "csv"] = "csv",
    ) -> str:
        """把一批数据导成表格文件（csv 或 markdown）。

        用户说「导成表格 / 导出 CSV」时用。数据必须来自工具返回，一行的列数要和表头一致。
        CSV 更通用；markdown 适合贴在文档里。
        """
        spec = TableSpec(title=title, columns=columns, rows=rows, format=format)
        name, media_type, body = build_table(spec)
        artifact = store.put(name, media_type, body)
        return serialize(
            ToolResult.success(
                {
                    "kind": "artifact",
                    "title": title.strip(),
                    "rows": len(rows),
                    "artifact": artifact.to_payload(),
                }
            )
        )

    return generate_table_report
