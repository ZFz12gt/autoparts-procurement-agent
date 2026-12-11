"""抓一个网页，抽成标题/正文/表格/链接。

只跑在沙箱里（根只读、除声明外的能力都没有）。刻意只用标准库：沙箱镜像是
python:3.13-slim，装依赖会让「跑一个技能」变成一次构建。
"""

import json
import sys
from html.parser import HTMLParser
from urllib.parse import urlparse
from urllib.request import Request, urlopen

MAX_BYTES = 200_000
MAX_TEXT = 4000
BLOCKED_PREFIX = ("localhost", "127.", "10.", "192.168.", "169.254.", "0.")
BLOCKED_SUFFIX = (".local", ".internal", ".localhost")


class Reader(HTMLParser):
    """一次性走完 HTML：标题、正文、表格、链接。不建 DOM，页面再大也只占一份文本。"""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.title: list[str] = []
        self.text: list[str] = []
        self.links: list[str] = []
        self.rows: list[list[str]] = []
        self._skip = 0
        self._in_title = False
        self._row: list[str] | None = None
        self._cell: list[str] | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in ("script", "style"):
            self._skip += 1
        elif tag == "title":
            self._in_title = True
        elif tag == "a":
            href = dict(attrs).get("href") or ""
            if href.startswith(("http://", "https://")):
                self.links.append(href)
        elif tag == "tr":
            self._row = []
        elif tag in ("td", "th") and self._row is not None:
            self._cell = []

    def handle_endtag(self, tag: str) -> None:
        if tag in ("script", "style"):
            self._skip = max(self._skip - 1, 0)
        elif tag == "title":
            self._in_title = False
        elif tag in ("td", "th") and self._row is not None and self._cell is not None:
            self._row.append(" ".join(self._cell).strip())
            self._cell = None
        elif tag == "tr" and self._row is not None:
            if self._row:
                self.rows.append(self._row)
            self._row = None

    def handle_data(self, data: str) -> None:
        if self._skip:
            return
        if self._in_title:
            self.title.append(data)
        text = " ".join(data.split())
        if not text:
            return
        self.text.append(text)
        if self._cell is not None:
            self._cell.append(text)


def parse_args(argv: list[str]) -> dict[str, str]:
    args: dict[str, str] = {}
    for index, item in enumerate(argv):
        if item.startswith("--") and index + 1 < len(argv):
            args[item[2:]] = argv[index + 1]
    return args


def guard(url: str) -> str:
    """只放 http/https，且拒绝内网与云元数据地址。

    沙箱能联网之后，这段检查就成了唯一挡在「模型让容器去打内网」前面的东西，
    所以它是脚本的一部分，而不是「反正有容器隔离」。
    """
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
    limit = int(args.get("limit", "20"))

    request = Request(guard(url), headers={"User-Agent": "autoparts-procurement-agent/1.0"})
    # guard() 已拒掉非 http(s) 与内网地址，这里的 scheme 是受控的
    with urlopen(request, timeout=15) as response:
        raw = response.read(MAX_BYTES)
        charset = response.headers.get_content_charset() or "utf-8"

    reader = Reader()
    reader.feed(raw.decode(charset, "replace"))
    print(
        json.dumps(
            {
                "url": url,
                "title": " ".join(reader.title).strip(),
                "text": " ".join(reader.text)[:MAX_TEXT],
                "tables": reader.rows[:limit],
                "links": reader.links[:limit],
            },
            ensure_ascii=False,
        )
    )


if __name__ == "__main__":
    main()
