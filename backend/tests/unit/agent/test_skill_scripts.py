"""两个可执行技能的脚本：解析逻辑与内网防护。

脚本是仓库里被评审过的代码，跑在容器里；但**解析逻辑本身**必须能在测试里离线验证——
否则「抓回来一堆乱码」这种问题只能等演示时才发现。
"""

from __future__ import annotations

import importlib.util
from pathlib import Path
from types import ModuleType

import pytest

SKILLS = Path(__file__).resolve().parents[3] / "skills"

PAGE = """<html><head><title>报价单</title></head><body>
<nav>导航栏</nav>
<h1>刹车片报价</h1>
<p>单价 120 元。</p>
<table><tr><th>型号</th><th>价格</th></tr><tr><td>BP-01</td><td>120</td></tr></table>
<script>var x = 1</script>
</body></html>"""


def load(name: str) -> ModuleType:
    path = next(SKILLS.glob(f"*/{name}"))
    spec = importlib.util.spec_from_file_location(name.replace(".py", "") + "_mod", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_scraper_extracts_title_text_tables_and_links() -> None:
    module = load("scraper.py")
    reader = module.Reader()
    reader.feed(PAGE.replace("</body>", '<a href="https://x.test/a">链接</a></body>'))

    assert " ".join(reader.title).strip() == "报价单"
    assert reader.rows == [["型号", "价格"], ["BP-01", "120"]]
    assert reader.links == ["https://x.test/a"]
    assert "单价 120 元" in " ".join(reader.text)


def test_scraper_skips_script_content() -> None:
    module = load("scraper.py")
    reader = module.Reader()
    reader.feed(PAGE)

    assert "var x" not in " ".join(reader.text)


def test_fetcher_keeps_headings_and_makes_a_markdown_table() -> None:
    module = load("fetcher.py")
    parser = module.ToMarkdown()
    parser.feed(PAGE)

    text = parser.markdown()

    assert text.startswith("# 刹车片报价")
    assert "| 型号 | 价格 |" in text
    assert "| --- | --- |" in text  # 没这条分隔线 markdown 渲染不成表格
    assert "导航栏" not in text  # nav 整段丢掉


@pytest.mark.parametrize(
    "url",
    [
        "http://127.0.0.1/x",
        "http://localhost:8000/x",
        "http://192.168.1.5/x",
        "http://10.0.0.7/x",
        "http://169.254.169.254/latest/meta-data/",  # 云元数据
        "http://printer.local/x",
        "file:///etc/passwd",
    ],
)
def test_both_scripts_refuse_internal_and_non_http(url: str) -> None:
    """沙箱能联网之后，这段检查就是唯一挡在「打内网」前面的东西。"""
    for name in ("scraper.py", "fetcher.py"):
        module = load(name)
        with pytest.raises(SystemExit):
            module.guard(url)


def test_guard_lets_a_normal_public_url_through() -> None:
    module = load("scraper.py")

    assert module.guard("https://example.com/a") == "https://example.com/a"


def test_args_are_parsed_from_argv() -> None:
    module = load("scraper.py")

    assert module.parse_args(["--url", "https://x.test", "--limit", "5"]) == {
        "url": "https://x.test",
        "limit": "5",
    }
