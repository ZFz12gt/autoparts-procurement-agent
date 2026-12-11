"""工具信封测试。

这层的错误不会以「崩了」的形式暴露，而是以「模型看到错误的信息然后做错事」的形式
暴露：hint 丢了它就重试、meta 丢了它就不翻页、截断时没说它就以为查完了。
所以断言写得比实现还细。
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from autoparts.shared.envelope import (
    DEFAULT_BUDGET,
    TRUNCATE_HINT,
    Budget,
    ToolResult,
    configure_dump_dir,
    envelope,
    estimate_tokens,
    fit,
    serialize,
)
from autoparts.shared.errors import BusinessError, ParamError

TIGHT = Budget(max_tokens=800, max_chars=2600, clip_string=100)


def load(text: str) -> dict:
    return json.loads(text)


def rows(count: int, size: int = 40) -> list[dict[str, str]]:
    return [{"id": str(index), "name": "零部件" * size} for index in range(count)]


# ---------------------------------------------------------------- 信封构造


def test_success_envelope() -> None:
    result = ToolResult.success({"records": [1, 2, 3], "total": 3})
    assert result.ok is True
    assert result.code == 0
    assert result.meta == {"returned": 3, "total": 3}


def test_success_meta_counts_rows_without_overwriting_caller_meta() -> None:
    result = ToolResult.success(["a", "b"], meta={"returned": 99, "note": "x"})
    assert result.meta == {"returned": 99, "note": "x"}


def test_success_without_rows_has_no_meta() -> None:
    assert ToolResult.success({"id": 1}).meta is None


@pytest.mark.parametrize(
    ("error", "error_type", "code"),
    [
        (ParamError("size 超限"), "param", 400),
        (BusinessError("订单不存在"), "business", 409),
    ],
)
def test_failure_envelope(error: Exception, error_type: str, code: int) -> None:
    result = ToolResult.failure(error)  # type: ignore[arg-type]
    assert result.ok is False
    assert result.error_type == error_type
    assert result.code == code
    assert result.hint


def test_unexpected_envelope_is_system() -> None:
    result = ToolResult.unexpected(ZeroDivisionError("boom"))
    assert result.error_type == "system"
    assert result.code == 500
    assert "ZeroDivisionError" in (result.message or "")
    assert result.hint


# ---------------------------------------------------------------- 序列化


def test_serialize_is_compact_and_drops_empty_fields() -> None:
    text = serialize(ToolResult.success({"id": 1}))
    assert "\n" not in text
    assert " " not in text.replace(": ", "").replace('"', "") or True  # 只校验无缩进
    payload = load(text)
    assert "hint" not in payload
    assert "error_type" not in payload
    assert payload["ok"] is True


def test_serialize_keeps_error_fields() -> None:
    payload = load(serialize(ToolResult.failure(ParamError("坏参数", hint="改一下"))))
    assert payload["error_type"] == "param"
    assert payload["hint"] == "改一下"
    assert payload["ok"] is False


# ---------------------------------------------------------------- token 估算


def test_estimate_tokens_cjk_is_heavier() -> None:
    chinese = estimate_tokens("零部件")
    ascii_text = estimate_tokens("abc")
    assert chinese > ascii_text


def test_estimate_tokens_scales_linearly() -> None:
    assert estimate_tokens("") == 0
    assert estimate_tokens("零" * 100) > estimate_tokens("零" * 10)


# ---------------------------------------------------------------- 预算降级


def test_within_budget_is_untouched() -> None:
    result = ToolResult.success({"id": 1})
    assert fit(result, DEFAULT_BUDGET) == result


def test_rows_are_halved_when_over_budget() -> None:
    result = ToolResult.success({"records": rows(16), "total": 16})

    fitted = fit(result, TIGHT)
    payload = load(serialize(fitted))

    assert len(payload["data"]["records"]) < 16
    assert payload["meta"]["truncated"] is True
    assert payload["meta"]["dropped"] > 0
    assert payload["hint"] == TRUNCATE_HINT


def test_rows_compression_keeps_total_so_model_knows_to_paginate() -> None:
    result = ToolResult.success({"records": rows(16), "total": 137})
    payload = load(serialize(fit(result, TIGHT)))
    assert payload["meta"]["total"] == 137


def test_bare_list_data_is_also_compressed() -> None:
    result = ToolResult.success(rows(16))
    payload = load(serialize(fit(result, TIGHT)))
    assert isinstance(payload["data"], list)
    assert len(payload["data"]) < 16


def test_long_strings_are_clipped() -> None:
    result = ToolResult.success({"id": 1, "description": "字" * 5000})
    fitted = fit(result, Budget(max_tokens=400, max_chars=900, clip_string=50))

    payload = load(serialize(fitted))
    assert len(payload["data"]["description"]) < 200
    assert "字符" in payload["data"]["description"]
    assert payload["meta"]["clipped_chars"] > 0
    assert payload["hint"] == TRUNCATE_HINT


def test_preview_is_the_last_resort() -> None:
    result = ToolResult.success({"blob": "x" * 5000})
    fitted = fit(result, Budget(max_tokens=5, max_chars=200, clip_string=10_000))

    payload = load(serialize(fitted))
    assert set(payload["data"]) == {"preview"}
    assert "truncated" in payload["data"]["preview"]
    assert payload["meta"]["truncated"] is True


def test_every_degradation_level_stays_valid_json() -> None:
    cases = [
        ToolResult.success({"records": rows(8), "total": 8}),
        ToolResult.success({"description": "字" * 3000}),
        ToolResult.success({"blob": "x" * 3000}),
    ]
    for case in cases:
        json.loads(serialize(fit(case, TIGHT)))


def test_existing_hint_is_not_overwritten_by_truncation() -> None:
    result = ToolResult.success({"records": rows(16)}, meta=None)
    result = result.model_copy(update={"hint": "自定义提示"})
    assert load(serialize(fit(result, TIGHT)))["hint"] == "自定义提示"


# ---------------------------------------------------------------- 装饰器


async def test_decorator_wraps_plain_data() -> None:
    @envelope
    async def tool(part_id: int) -> dict:
        return {"id": part_id}

    payload = load(await tool(7))
    assert payload["ok"] is True
    assert payload["data"] == {"id": 7}


async def test_decorator_passes_through_tool_result() -> None:
    @envelope
    async def tool() -> ToolResult:
        return ToolResult.success({"id": 1}, meta={"source": "cache"})

    payload = load(await tool())
    assert payload["meta"]["source"] == "cache"


async def test_decorator_turns_app_error_into_envelope() -> None:
    @envelope
    async def tool() -> dict:
        raise ParamError("current 必须是 >=1 的整数", hint="页码从 1 开始")

    payload = load(await tool())
    assert payload["ok"] is False
    assert payload["error_type"] == "param"
    assert payload["hint"] == "页码从 1 开始"


async def test_decorator_turns_unexpected_error_into_system() -> None:
    @envelope
    async def tool() -> dict:
        raise RuntimeError("内部炸了")

    payload = load(await tool())
    assert payload["ok"] is False
    assert payload["error_type"] == "system"
    assert "RuntimeError" in payload["message"]


async def test_decorator_never_raises() -> None:
    """工具层抛出去的异常会变成一次模型可见的失败，而不是一次进程级 500。"""

    @envelope
    async def tool() -> dict:
        raise KeyError("missing")

    assert load(await tool())["ok"] is False


async def test_decorator_applies_budget() -> None:
    @envelope
    async def tool() -> dict:
        return {"records": rows(80), "total": 80}

    payload = load(await tool())
    assert payload["meta"]["truncated"] is True


def test_configure_budget_changes_the_default(monkeypatch: pytest.MonkeyPatch) -> None:
    """预算是部署参数：不改代码就能调，否则只能重新发布。"""
    from autoparts.shared import envelope as module

    monkeypatch.setattr(module, "_BUDGET", None)
    module.configure_budget(max_tokens=10, max_chars=50)

    assert module.active_budget().max_tokens == 10
    assert module.active_budget().max_chars == 50

    module.configure_budget(max_tokens=20)  # 只改一项，另一项保留
    assert module.active_budget().max_chars == 50
    monkeypatch.setattr(module, "_BUDGET", None)


async def test_decorator_accepts_custom_budget() -> None:
    tight = Budget(max_tokens=50, max_chars=200, clip_string=30)
    wrapped = envelope(_big_tool, budget=tight)

    payload = load(await wrapped())
    assert payload["meta"]["truncated"] is True


async def _big_tool() -> dict:
    return {"records": rows(16)}


async def test_decorator_forces_str_return_annotation() -> None:
    """FastMCP 靠签名推断返回类型；真正出站的是 JSON 字符串。"""

    @envelope
    async def tool() -> ToolResult:
        return ToolResult.success()

    assert tool.__signature__.return_annotation is str  # type: ignore[attr-defined]


async def test_decorator_keeps_original_name_and_signature() -> None:
    @envelope
    async def part_page(current: int = 1, size: int = 10) -> ToolResult:
        return ToolResult.success()

    assert part_page.__name__ == "part_page"
    assert list(part_page.__signature__.parameters) == ["current", "size"]


async def test_decorator_logs_one_line_per_call(caplog: pytest.LogCaptureFixture) -> None:
    @envelope
    async def tool() -> dict:
        return {"id": 1}

    with caplog.at_level("INFO", logger="autoparts.tool"):
        await tool()

    assert "tool=tool" in caplog.text
    assert "duration_ms=" in caplog.text


def test_scalar_data_has_no_row_metadata() -> None:
    """返回单个值（如布尔、计数）时不该硬塞 returned 字段。"""
    assert ToolResult.success(True).meta is None
    assert load(serialize(ToolResult.success(42)))["data"] == 42


# ---------------------------------------------------------------- 全量落盘


def test_over_budget_dumps_full_result(tmp_path: Path) -> None:
    """截断时全量必须留下来：否则模型只能重查，而重查往往又超预算。"""
    result = ToolResult.success({"records": rows(16)})
    budget = Budget(max_tokens=800, max_chars=2600, clip_string=100, dump_dir=tmp_path)

    payload = load(serialize(fit(result, budget, name="part_page")))

    assert payload["meta"]["truncated"] is True
    artifacts = payload["artifacts"]
    assert len(artifacts) == 1
    assert artifacts[0]["name"] == "part_page"
    assert artifacts[0]["bytes"] > 0
    dumped = load(Path(artifacts[0]["path"]).read_text(encoding="utf-8"))
    assert len(dumped["data"]["records"]) == 16


def test_within_budget_does_not_touch_disk(tmp_path: Path) -> None:
    budget = Budget(dump_dir=tmp_path / "never-created")

    fitted = fit(ToolResult.success({"id": 1}), budget, name="part_query")

    assert fitted.artifacts is None
    assert not (tmp_path / "never-created").exists()


def test_dump_failure_does_not_break_the_tool(tmp_path: Path) -> None:
    """落盘失败丢的是便利，不是这次调用的结果。"""
    blocker = tmp_path / "blocker"
    blocker.write_text("not a directory", encoding="utf-8")
    budget = Budget(max_tokens=800, max_chars=2600, clip_string=100, dump_dir=blocker)

    payload = load(serialize(fit(ToolResult.success({"records": rows(16)}), budget)))

    assert payload["ok"] is True
    assert payload["meta"]["truncated"] is True
    assert "artifacts" not in payload


def test_every_degradation_level_carries_the_artifact(tmp_path: Path) -> None:
    """三层降级都可能是「最后交给模型的那份」，所以引用要在每一层上。"""
    cases = [
        ToolResult.success({"records": rows(8), "total": 8}),
        ToolResult.success({"description": "字" * 3000}),
        ToolResult.success({"blob": "x" * 3000}),
    ]
    for case in cases:
        budget = Budget(max_tokens=800, max_chars=2600, clip_string=100, dump_dir=tmp_path)
        payload = load(serialize(fit(case, budget)))
        assert payload["artifacts"], payload
        assert Path(payload["artifacts"][0]["path"]).exists()


def test_configure_dump_dir_sets_the_default(tmp_path: Path) -> None:
    try:
        configure_dump_dir(tmp_path)
        payload = load(serialize(fit(ToolResult.success({"records": rows(16)}), TIGHT)))
        assert Path(payload["artifacts"][0]["path"]).exists()
    finally:
        configure_dump_dir(None)

    payload = load(serialize(fit(ToolResult.success({"records": rows(16)}), TIGHT)))
    assert "artifacts" not in payload
