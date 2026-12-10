"""异常体系测试：一个类属性错、一条 hint 写错，都会让模型或前端做出错误决策。"""

from __future__ import annotations

import builtins

import pytest

from autoparts.shared.errors import (
    AppError,
    BusinessError,
    ConfigError,
    InfrastructureError,
    ParamError,
    describe,
    error_type_of,
    http_status_of,
)

# (异常类, code, error_type, http_status)
CONTRACTS = [
    (ParamError, "param.invalid", "param", 400),
    (BusinessError, "business.rejected", "business", 409),
    (InfrastructureError, "system.unavailable", "system", 503),
    (ConfigError, "config.invalid", "config", 500),
]


@pytest.mark.parametrize(("error_class", "code", "error_type", "http_status"), CONTRACTS)
def test_class_attributes(
    error_class: type[AppError], code: str, error_type: str, http_status: int
) -> None:
    error = error_class("出错了")
    assert error.code == code
    assert error.error_type == error_type
    assert error.http_status == http_status


@pytest.mark.parametrize(("error_class", "code", "error_type", "http_status"), CONTRACTS)
def test_default_hint_is_always_actionable(
    error_class: type[AppError], code: str, error_type: str, http_status: int
) -> None:
    """每条 hint 都必须告诉调用方下一步做什么，不能为空。"""
    assert error_class("出错了").hint
    assert len(error_class("出错了").hint) >= 8


def test_explicit_hint_overrides_default() -> None:
    error = ParamError("size 必须是 1..50 的整数", hint="单页上限 50 条，需要更多请翻页")
    assert error.hint == "单页上限 50 条，需要更多请翻页"


def test_message_is_truncated_to_avoid_poisoning_context() -> None:
    error = ParamError("错" * 1000)
    assert len(error.message) == 300
    assert str(error) == error.message


def test_to_dict_omits_empty_fields() -> None:
    payload = ParamError("quantity 必须是 >=1 的整数").to_dict()
    assert payload == {
        "code": "param.invalid",
        "error_type": "param",
        "message": "quantity 必须是 >=1 的整数",
        "hint": ParamError.default_hint,
    }
    assert "context" not in payload


def test_to_dict_includes_context_when_present() -> None:
    payload = BusinessError("订单不存在", context={"orderNumber": "PO20260101001"}).to_dict()
    assert payload["context"] == {"orderNumber": "PO20260101001"}


def test_context_is_copied_not_referenced() -> None:
    source = {"partId": 1}
    error = BusinessError("零部件不存在", context=source)
    source["partId"] = 2
    assert error.context == {"partId": 1}


def test_repr_is_debuggable() -> None:
    assert repr(ParamError("坏参数")) == "ParamError(code='param.invalid', message='坏参数')"


@pytest.mark.parametrize(("error_class", "code", "error_type", "http_status"), CONTRACTS)
def test_describe_returns_to_dict(
    error_class: type[AppError], code: str, error_type: str, http_status: int
) -> None:
    error = error_class("出错了")
    assert describe(error) == error.to_dict()


def test_describe_falls_back_to_system_for_unexpected_errors() -> None:
    """没人预料到的异常不让模型去改参数重试。"""
    payload = describe(ZeroDivisionError("division by zero"))
    assert payload["error_type"] == "system"
    assert payload["code"] == "system.unexpected"
    assert payload["message"] == "ZeroDivisionError: division by zero"


def test_unexpected_message_is_truncated() -> None:
    payload = describe(RuntimeError("x" * 1000))
    assert len(payload["message"]) == 300
    assert payload["message"].startswith("RuntimeError: ")


@pytest.mark.parametrize(("error_class", "code", "error_type", "http_status"), CONTRACTS)
def test_error_type_and_status_of(
    error_class: type[AppError], code: str, error_type: str, http_status: int
) -> None:
    error = error_class("出错了")
    assert error_type_of(error) == error_type
    assert http_status_of(error) == http_status


def test_error_type_and_status_of_unexpected() -> None:
    assert error_type_of(KeyError("missing")) == "system"
    assert http_status_of(KeyError("missing")) == 500


def test_app_error_does_not_shadow_builtin_system_error() -> None:
    """Python 有内置 SystemError(OSError 子类)，我们的异常绝不能混进那条继承链。"""
    assert not issubclass(InfrastructureError, builtins.SystemError)
    assert not issubclass(AppError, OSError)
