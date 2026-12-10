"""文档生成与产物：渲染规则、校验、存取。

这些用例的重点不是「能不能生成一个文件」，而是**生成错了会不会被发现**：
空标题、不支持的格式、非法 JSON、CSV 列数不对齐、过大的内容、路径穿越的文件名。
每一条都对应一次真实的用户投诉。
"""

from __future__ import annotations

import json
import re

import pytest

from autoparts.agent.artifacts import MAX_ARTIFACTS, MAX_BYTES, InMemoryArtifactStore
from autoparts.agent.documents import (
    MAX_ROWS,
    DocumentSpec,
    TableSpec,
    build_document,
    build_table,
    document_tool,
    table_tool,
)
from autoparts.shared.errors import BusinessError, ParamError

# ---------------------------------------------------------------- 文档渲染


def test_markdown_has_a_title_and_utf8_name() -> None:
    name, media_type, body = build_document(
        DocumentSpec(title="6 月采购分析", content="本月采购额 2119 元")
    )

    assert name.startswith("6_月采购分析_")  # 空格转下划线，中文保留
    assert name.endswith(".md")
    assert media_type.startswith("text/markdown")
    assert body.decode("utf-8").startswith("# 6 月采购分析")


def test_html_is_wrapped_into_a_page_and_escaped() -> None:
    _, media_type, body = build_document(
        DocumentSpec(title="报表 <1>", content="<script>x</script>", format="html")
    )
    html = body.decode("utf-8")

    assert media_type.startswith("text/html")
    assert html.startswith("<!doctype html>")
    assert "&lt;script&gt;" in html  # 内容被转义，不会在下载后执行


def test_json_wrapper_rejects_invalid_json() -> None:
    with pytest.raises(ParamError) as excinfo:
        build_document(DocumentSpec(title="导出", content="{not json}", format="json"))

    hint = str(excinfo.value.to_dict()["hint"])
    assert "csv" in hint  # 顺带告诉模型还能换成什么格式


def test_json_is_passed_through_unchanged() -> None:
    payload = '{"total": 3}'
    name, media_type, body = build_document(
        DocumentSpec(title="导出", content=payload, format="json")
    )

    assert name.endswith(".json")
    assert media_type.startswith("application/json")
    assert body.decode("utf-8") == payload + "\n"


def test_csv_needs_a_header_and_at_least_one_row() -> None:
    with pytest.raises(ParamError):
        build_document(DocumentSpec(title="表", content="只有表头", format="csv"))

    name, _, body = build_document(
        DocumentSpec(title="表", content="型号,数量\n刹车片,5", format="csv")
    )

    assert name.endswith(".csv")
    assert body.decode("utf-8") == "型号,数量\n刹车片,5\n"


def test_text_format_is_supported() -> None:
    _, media_type, body = build_document(
        DocumentSpec(title="备忘", content="要点一", format="text")
    )

    assert media_type.startswith("text/plain")
    assert "要点一" in body.decode("utf-8")


@pytest.mark.parametrize("bad_format", ["pdf", "docx", ""])
def test_unknown_format_lists_the_supported_ones(bad_format: str) -> None:
    with pytest.raises(ParamError) as excinfo:
        build_document(DocumentSpec(title="x", content="y", format=bad_format))

    hint = str(excinfo.value.to_dict()["hint"])
    assert "markdown" in hint and "csv" in hint


def test_empty_title_or_content_is_rejected() -> None:
    with pytest.raises(ParamError):
        build_document(DocumentSpec(title="   ", content="有内容"))
    with pytest.raises(ParamError):
        build_document(DocumentSpec(title="有标题", content="  \n "))


def test_too_long_content_is_rejected() -> None:
    with pytest.raises(ParamError) as excinfo:
        build_document(DocumentSpec(title="长文", content="字" * 20_001))

    assert "上限" in excinfo.value.message


def test_filename_cannot_escape_the_download_directory() -> None:
    """标题里塞 ../ 是经典的下载口子：文件名必须只剩安全字符。"""
    name, _, _ = build_document(
        DocumentSpec(title="报告", content="x", filename="../../etc/passwd")
    )

    assert "/" not in name and "\\" not in name
    assert name.startswith("etc_passwd")  # 全被压成安全字符，跳不出目录


def test_explicit_filename_wins_over_title() -> None:
    name, _, _ = build_document(DocumentSpec(title="报告", content="x", filename="custom"))

    assert name.startswith("custom_")


def test_generated_names_sort_by_time() -> None:
    """同标题生成两次要能区分开（时间戳到秒，这里只要求名字不相等或格式正确）。"""
    first, _, _ = build_document(DocumentSpec(title="报表", content="a"))
    second, _, _ = build_document(DocumentSpec(title="报表", content="b"))

    assert re.fullmatch(r"报表_\d{8}_\d{6}\.md", first)
    assert re.fullmatch(r"报表_\d{8}_\d{6}\.md", second)


# ---------------------------------------------------------------- 表格


def test_table_csv_escapes_commas_quotes_and_newlines() -> None:
    name, media_type, body = build_table(
        TableSpec(
            title="报价对比",
            columns=["供应商", "备注"],
            rows=[["泰明顿", "含税,含运"], ["恒达", '说"明"']],
        )
    )
    text = body.decode("utf-8")

    assert name.endswith(".csv")
    assert media_type.startswith("text/csv")
    assert '"含税,含运"' in text
    assert '"说""明"""' in text


def test_table_markdown_has_header_and_separator() -> None:
    _, media_type, body = build_table(
        TableSpec(title="库存", columns=["件号", "数量"], rows=[["1", "8"]], format="markdown")
    )
    text = body.decode("utf-8")

    assert media_type.startswith("text/markdown")
    assert "| 件号 | 数量 |" in text
    assert "| --- | --- |" in text
    assert "| 1 | 8 |" in text


def test_table_rejects_misaligned_rows() -> None:
    with pytest.raises(ParamError) as excinfo:
        build_table(TableSpec(title="表", columns=["a", "b"], rows=[["1"]]))

    assert "第 1 行" in excinfo.value.message


def test_table_rejects_empty_data_or_headers() -> None:
    with pytest.raises(ParamError):
        build_table(TableSpec(title="表", columns=["a"], rows=[]))
    with pytest.raises(ParamError):
        build_table(TableSpec(title="表", columns=["a", ""], rows=[["1", "2"]]))


def test_table_rejects_too_many_rows() -> None:
    with pytest.raises(ParamError) as excinfo:
        build_table(
            TableSpec(title="表", columns=["a"], rows=[[str(i)] for i in range(MAX_ROWS + 1)])
        )

    assert str(MAX_ROWS) in excinfo.value.message


def test_table_rejects_unknown_format() -> None:
    with pytest.raises(ParamError):
        build_table(
            TableSpec.model_construct(title="表", columns=["a"], rows=[["1"]], format="xlsx")
        )


# ---------------------------------------------------------------- 产物库


def test_store_roundtrip() -> None:
    store = InMemoryArtifactStore()
    artifact = store.put("a.md", "text/markdown", b"# hi")

    assert store.get(artifact.id) is artifact
    assert store.list() == [artifact]
    assert artifact.size == 4
    assert artifact.to_payload()["downloadUrl"] == f"/api/artifacts/{artifact.id}"


def test_store_evicts_oldest_when_full() -> None:
    store = InMemoryArtifactStore(max_items=2)
    first = store.put("1.md", "text/markdown", b"1")
    second = store.put("2.md", "text/markdown", b"2")
    third = store.put("3.md", "text/markdown", b"3")

    assert [item.id for item in store.list()] == [second.id, third.id]
    with pytest.raises(BusinessError):
        store.get(first.id)


def test_store_rejects_empty_and_oversized_content() -> None:
    store = InMemoryArtifactStore()

    with pytest.raises(ParamError):
        store.put("a.md", "text/markdown", b"")
    with pytest.raises(ParamError) as excinfo:
        store.put("a.md", "text/markdown", b"x" * (MAX_BYTES + 1))
    assert "过大" in excinfo.value.message


def test_default_capacity_is_bounded() -> None:
    assert in_memory_capacity() == MAX_ARTIFACTS


def in_memory_capacity() -> int:
    store = InMemoryArtifactStore()
    for index in range(MAX_ARTIFACTS + 5):
        store.put(f"{index}.md", "text/markdown", b"x")
    return len(store.list())


# ---------------------------------------------------------------- 工具出口


def test_document_tool_returns_download_info() -> None:
    store = InMemoryArtifactStore()
    tool = document_tool(store)

    payload = json.loads(tool.invoke({"title": "报告", "content": "正文"}))

    assert payload["ok"] is True
    assert payload["data"]["kind"] == "artifact"
    assert payload["data"]["artifact"]["filename"].endswith(".md")
    assert len(store.list()) == 1


def test_table_tool_returns_row_count() -> None:
    store = InMemoryArtifactStore()
    tool = table_tool(store)

    payload = json.loads(
        tool.invoke(
            {"title": "表", "columns": ["a"], "rows": [["1"], ["2"]], "format": "csv"}
        )
    )

    assert payload["data"]["rows"] == 2
    assert store.list()[0].filename.endswith(".csv")


def test_tool_errors_are_param_errors_with_hint() -> None:
    tool = document_tool(InMemoryArtifactStore())

    with pytest.raises(ParamError) as excinfo:
        tool.invoke({"title": "报告", "content": "正文", "format": "pdf"})

    assert excinfo.value.to_dict()["hint"]
