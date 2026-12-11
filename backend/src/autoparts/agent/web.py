"""联网工具：web_search / web_fetch。

采购场景里它们解决的是「ERP 里没有的外部事实」：某个型号的公开报价、厂商公告、
法规更新。所以两个工具都按「只读、限流、可失败」设计：

- **默认关闭**：外部请求是新的故障源与合规面（内网出口、数据外发），必须显式开启；
- **不限域名但限协议与尺寸**：只允许 http/https，禁内网地址（SSRF 的老套路：
  让服务端去请求 127.0.0.1 或 169.254.169.254 元数据接口），单次响应截断到 200KB；
- **抓回来的内容先转纯文本**：把 <script>/<style> 去掉、标签剥掉、连续空行折叠，
  否则模型拿到的是几十万字符的 HTML，预算一下子被吃光；
- **失败必须带 hint**：网络问题模型改不了，所以要告诉它「换个来源或直接用 ERP 数据」，
  而不是让它反复重试同一个地址。
"""

from __future__ import annotations

import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

import httpx
from langchain_core.tools import BaseTool, tool

from ..shared.envelope import ToolResult, serialize
from ..shared.errors import ParamError
from .documents import MAX_CONTENT  # 复用同一个正文上限

__all__ = [
    "FETCH_TOOL",
    "MAX_BYTES",
    "SEARCH_TOOL",
    "SearchHit",
    "fetch_tool",
    "parse_hits",
    "plain_text",
    "search_tool",
    "web_tools",
]

#: 单次抓取上限。再大就是「下载文件」而不是「读一页」了。
MAX_BYTES = 200_000

#: 超时：外部站点不可控，超过这个时间就该放弃并告诉模型换个来源。
TIMEOUT = 8.0

UA = "autoparts-procurement-agent/0.1 (+https://example.invalid/bot)"

SEARCH_TOOL = "web_search"
FETCH_TOOL = "web_fetch"

#: 抓回来的内容保留多久。模型读不完的长度会给上下文塞垃圾。
#: 调用方可以按需放大（``max_chars``），但永远不许超过信封预算太多——
#: 抓一本电子书进来，除了把上下文挤爆没有别的作用。
MAX_TEXT = 8000
MAX_TEXT_LIMIT = 40_000

_TAG = re.compile(r"<[^>]+>")
_SCRIPT = re.compile(r"<(script|style)[^>]*>.*?</\1>", re.DOTALL | re.IGNORECASE)
_BLANK = re.compile(r"\n{3,}")
_SPACES = re.compile(r"[ \t]{2,}")
# 属性的顺序不固定（DDG 有时 href 在前、有时 class 在后），所以整段 <a> 一起匹配，
# 再从属性串里单独抽 href。
_ANCHOR = re.compile(r'<a\b([^>]*class="result__a"[^>]*)>(.*?)</a>', re.DOTALL)
_HREF = re.compile(r'href="([^"]+)"')
_SNIPPET = re.compile(r'class="result__snippet"[^>]*>(.*?)</a>', re.DOTALL)

#: 抓取器签名：给测试注入 MockTransport 用，生产走真实 httpx。
Fetcher = Callable[[str], Awaitable[tuple[int, str]]]


@dataclass(frozen=True, slots=True)
class SearchHit:
    title: str
    url: str
    snippet: str = ""


def plain_text(html: str) -> str:
    """HTML → 纯文本。顺序很重要：先删 script/style，再剥标签，否则脚本内容会被当正文。"""
    text = _SCRIPT.sub(" ", html)
    text = _TAG.sub(" ", text)
    text = text.replace("&nbsp;", " ").replace("&amp;", "&").replace("&lt;", "<")
    text = text.replace("&gt;", ">").replace("&quot;", '"')
    text = _SPACES.sub(" ", text)
    return _BLANK.sub("\n\n", text).strip()


def parse_hits(html: str, *, limit: int = 5) -> list[SearchHit]:
    """从 DuckDuckGo 的 HTML 结果页里抠标题与链接。

    不引 bs4：这里只需要两组正则。解析失败时返回空列表，由调用方给出「没搜到」的回话——
    为空不等于出错，模型该知道区别。
    """
    snippets = [plain_text(item) for item in _SNIPPET.findall(html)]
    hits: list[SearchHit] = []
    for index, (attrs, inner) in enumerate(_ANCHOR.findall(html)[:limit]):
        href = _HREF.search(attrs)
        hits.append(
            SearchHit(
                title=plain_text(inner),
                url=href.group(1) if href else "",
                snippet=snippets[index] if index < len(snippets) else "",
            )
        )
    return hits


def _guard_url(url: str) -> str:
    """只允许 http/https 且不允许内网地址。"""
    cleaned = url.strip()
    if not cleaned.startswith(("http://", "https://")):
        raise ParamError(
            f"不支持的地址 {url}",
            hint="只接受 http/https 开头的公开网页地址",
        )
    host = httpx.URL(cleaned).host
    if not host or _is_private(host):
        raise ParamError(
            f"拒绝访问内网地址 {host}",
            hint="只能抓公开站点；内网 ERP 的数据请用对应工具查询",
        )
    return cleaned


def _is_private(host: str) -> bool:
    return (
        host in {"localhost", "127.0.0.1", "::1", "0.0.0.0"}  # noqa: S104 - 这是黑名单，不是绑定
        or host.startswith(("127.", "10.", "192.168.", "169.254."))
        or re.match(r"^172\.(1[6-9]|2\d|3[01])\.", host) is not None
    )


async def _http_get(url: str) -> tuple[int, str]:
    """默认抓取器：真实网络。超时与体积都在这里收口。"""
    async with (
        httpx.AsyncClient(
            timeout=TIMEOUT, follow_redirects=True, headers={"User-Agent": UA}
        ) as client,
        client.stream("GET", url) as response,
    ):
        chunks: list[bytes] = []
        total = 0
        async for chunk in response.aiter_bytes():
            chunks.append(chunk)
            total += len(chunk)
            if total >= MAX_BYTES:
                break
        return response.status_code, b"".join(chunks).decode("utf-8", "replace")


def search_tool(fetcher: Fetcher | None = None) -> BaseTool:
    """造一个 web_search 工具。``fetcher`` 可注入（测试用假网络）。"""
    get = fetcher or _http_get

    @tool(SEARCH_TOOL)
    async def web_search(query: str, max_results: int = 5) -> str:
        """在公开网络上搜索（用户问的东西 ERP 里没有、或需要外部依据时用）。

        返回标题、链接和摘要。搜到的内容要标明来源，不要把网页内容当成 ERP 数据。
        最多 5 条；搜不到就说搜不到，不要编。
        """
        cleaned = query.strip()
        if not cleaned:
            raise ParamError("搜索词为空", hint="给出具体的关键词，例如「博世 刹车片 型号」")
        limit = max(1, min(int(max_results), 5))
        url = f"https://html.duckduckgo.com/html/?q={httpx.QueryParams({'q': cleaned})['q']}"
        status, html = await get(url)
        hits = parse_hits(html, limit=limit) if status == 200 else []
        if not hits:
            return serialize(
                ToolResult.success(
                    {
                        "query": cleaned,
                        "results": [],
                        "hint": "没有搜到结果：换更具体的关键词，或用 ERP 数据回答",
                    }
                )
            )
        return serialize(
            ToolResult.success(
                {
                    "query": cleaned,
                    "results": [
                        {"title": hit.title, "url": hit.url, "snippet": hit.snippet[:200]}
                        for hit in hits
                    ],
                }
            )
        )

    return web_search


def _clip_chars(value: object) -> int:
    """把 max_chars 夹到 1..MAX_TEXT_LIMIT；非整数按默认值处理。"""
    if isinstance(value, bool) or not isinstance(value, (int, str, float)):
        return MAX_TEXT
    try:
        requested = int(value)
    except (TypeError, ValueError):
        return MAX_TEXT
    return max(1, min(requested, MAX_TEXT_LIMIT))


def fetch_tool(fetcher: Fetcher | None = None) -> BaseTool:
    """造一个 web_fetch 工具：抓一页正文，转成纯文本。"""
    get = fetcher or _http_get

    @tool(FETCH_TOOL)
    async def web_fetch(url: str, max_chars: int = MAX_TEXT) -> str:
        """抓取一个公开网页并返回正文（已去掉标签与脚本）。

        只用于补充外部信息；内网地址会被拒绝。正文会被截断，长文请只引需要的段落。
        max_chars 控制返回字符数（默认 8000，上限 40000）：只读需要的段落，别整页搬。
        """
        limit = _clip_chars(max_chars)
        target = _guard_url(url)
        status, body = await get(target)
        if status >= 400:
            return serialize(
                ToolResult.failure(
                    ParamError(
                        f"抓取失败（HTTP {status}）",
                        hint="换个来源，或者直接告诉用户这个链接打不开",
                    )
                )
            )
        text = plain_text(body)
        if not text:
            return serialize(
                ToolResult.failure(
                    ParamError("页面没有可读正文", hint="可能是纯前端渲染的页面，换个来源")
                )
            )
        return serialize(
            ToolResult.success(
                {
                    "url": target,
                    "chars": len(text),
                    "text": text[: min(limit, MAX_CONTENT)],
                    "truncated": len(text) > min(limit, MAX_CONTENT),
                }
            )
        )

    return web_fetch


def web_tools(fetcher: Fetcher | None = None) -> list[BaseTool]:
    return [search_tool(fetcher), fetch_tool(fetcher)]
