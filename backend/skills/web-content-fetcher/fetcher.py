"""网页 → 可引用的 Markdown。

和 web-scraper 的分工：那个抽结构化字段，这个保留可读结构（标题层级、段落、表格）。
"""

import sys
from html.parser import HTMLParser
from urllib.parse import urlparse
from urllib.request import Request, urlopen

MAX_BYTES = 200_000
MAX_TEXT = 4000
BLOCKED_PREFIX = ("localhost", "127.", "10.", "192.168.", "169.254.", "0.")
BLOCKED_SUFFIX = (".local", ".internal", ".localhost")
SKIP_TAGS = {"script", "style", "nav", "footer", "header", "aside", "form", "noscript"}
BLOCK_TAGS = {"p", "div", "section", "article", "li", "tr", "br"}


class ToMarkdown(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.out: list[str] = []
        self.title: list[str] = []
        self._skip = 0
        self._in_title = False
        self._heading: str | None = None
        self._row: list[str] | None = None
        self._cell: list[str] | None = None
        self._in_code = False
        self._header_done = False
        self.rows_seen: list[list[str]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in SKIP_TAGS:
            self._skip += 1
        elif tag == "title":
            self._in_title = True
        elif tag in ("h1", "h2", "h3"):
            self._heading = tag
        elif tag == "code":
            self._in_code = True
        elif tag == "tr":
            self._row = []
            if not self._header_done:
                self._header_done = True
        elif tag in ("td", "th") and self._row is not None:
            self._cell = []

    def handle_endtag(self, tag: str) -> None:
        if tag in SKIP_TAGS:
            self._skip = max(self._skip - 1, 0)
        elif tag == "title":
            self._in_title = False
        elif tag in ("h1", "h2", "h3"):
            self.out.append("\n")
            self._heading = None
        elif tag == "code":
            self._in_code = False
        elif tag in ("td", "th") and self._row is not None and self._cell is not None:
            self._row.append(" ".join(self._cell).strip())
            self._cell = None
        elif tag == "tr" and self._row is not None:
            if self._row:
                self.out.append("| " + " | ".join(self._row) + " |\n")
                if len(self.rows_seen) == 0:
                    # 第一行当表头，补一条分隔线，否则 markdown 渲染不成表格
                    self.out.append("|" + " --- |" * len(self._row) + "\n")
                self.rows_seen.append(self._row)
            self._row = None
        elif tag in BLOCK_TAGS:
            self.out.append("\n")

    def handle_data(self, data: str) -> None:
        if self._skip:
            return
        if self._in_title:
            self.title.append(data)
            return
        text = " ".join(data.split())
        if not text:
            return
        if self._cell is not None:
            self._cell.append(text)  # 表格单元只收集，等 tr 结束再整行输出
            return
        if self._heading:
            prefix = {"h1": "# ", "h2": "## ", "h3": "### "}[self._heading]
            self.out.append(f"\n{prefix}{text}\n")
        elif self._in_code:
            self.out.append(f"`{text}`")
        else:
            self.out.append(text + " ")

    def markdown(self) -> str:
        body = "".join(self.out)
        lines = [" ".join(line.split()) for line in body.splitlines()]
        cleaned: list[str] = []
        for line in lines:
            if line or (cleaned and cleaned[-1]):
                cleaned.append(line)
        return "\n".join(cleaned).strip()[:MAX_TEXT]


def parse_args(argv: list[str]) -> dict[str, str]:
    args: dict[str, str] = {}
    for index, item in enumerate(argv):
        if item.startswith("--") and index + 1 < len(argv):
            args[item[2:]] = argv[index + 1]
    return args


def guard(url: str) -> str:
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https"):
        raise SystemExit(f"只支持 http/https：{url}")
    host = (parsed.hostname or "").lower()
    if not host or host.startswith(BLOCKED_PREFIX) or host.endswith(BLOCKED_SUFFIX):
        raise SystemExit(f"拒绝抓取内网地址：{host}")
    return url


def main() -> None:
    args = parse_args(sys.argv[1:])
    url = args.get("url", "").strip()
    if not url:
        raise SystemExit("缺少 --url")

    request = Request(guard(url), headers={"User-Agent": "autoparts-procurement-agent/1.0"})
    # guard() 已拒掉非 http(s) 与内网地址，这里的 scheme 是受控的
    with urlopen(request, timeout=15) as response:
        raw = response.read(MAX_BYTES)
        charset = response.headers.get_content_charset() or "utf-8"

    parser = ToMarkdown()
    parser.feed(raw.decode(charset, "replace"))
    title = " ".join(parser.title).strip()
    body = parser.markdown()
    if not body:
        raise SystemExit("没有抽到正文（可能是登录墙或纯脚本渲染）")
    print(f"# {title}\n\n{body}" if title else body)


if __name__ == "__main__":
    main()
