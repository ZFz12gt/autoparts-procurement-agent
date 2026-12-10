"""配置层测试。

重点不是「默认值对不对」，而是三件事：
1. 配置错了要在启动时报出来，并且报错信息能直接照做；
2. 报错信息里绝不能出现密钥明文；
3. get_settings 必须真的是单例，否则各处拿到不同快照。
"""

from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError

from autoparts import settings as settings_module
from autoparts.settings import Settings, get_settings, reset_settings_cache
from autoparts.shared.errors import ConfigError

VALID_KEY = "sk-test-0123456789"
MISSING_ENV_FILE = Path("_no_such_env_file_.env")


@pytest.fixture(autouse=True)
def _isolate(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """把所有配置测试与开发机上的 backend/.env 隔离。"""
    monkeypatch.setattr(settings_module, "ENV_FILE", tmp_path / MISSING_ENV_FILE.name)
    for name in (
        "APP_ENV",
        "LOG_LEVEL",
        "DEEPSEEK_API_KEY",
        "LLM_MODEL",
        "LLM_BASE_URL",
        "ERP_BASE_URL",
        "ERP_TIMEOUT_SECONDS",
        "ERP_MAX_RETRIES",
        "MCP_HOST",
        "MCP_PORT",
        "API_PORT",
    ):
        monkeypatch.delenv(name, raising=False)
    reset_settings_cache()
    yield
    reset_settings_cache()


def build(**overrides: object) -> Settings:
    return Settings(**{"deepseek_api_key": VALID_KEY, **overrides})  # type: ignore[arg-type]


# ---------------------------------------------------------------- 启动校验


def test_processes_without_llm_do_not_need_a_key() -> None:
    """MCP Server / 假 ERP 不调模型，凭什么要求它们提供 LLM 密钥。"""
    assert get_settings().deepseek_api_key is None


def test_require_llm_key_fails_loudly_when_missing() -> None:
    settings = build(deepseek_api_key=None)
    with pytest.raises(ConfigError) as excinfo:
        settings.require_llm_key()
    message = str(excinfo.value)
    assert "DEEPSEEK_API_KEY" in message
    assert excinfo.value.hint  # 必须告诉人下一步做什么


def test_require_llm_key_returns_the_secret() -> None:
    assert build().require_llm_key().get_secret_value() == VALID_KEY


def test_invalid_value_names_the_field_and_the_reason(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DEEPSEEK_API_KEY", VALID_KEY)
    monkeypatch.setenv("MCP_PORT", "70000")

    with pytest.raises(ConfigError) as excinfo:
        get_settings()

    message = str(excinfo.value)
    assert "MCP_PORT" in message
    assert "65535" in message


def test_validation_error_never_leaks_the_secret(monkeypatch: pytest.MonkeyPatch) -> None:
    secret = "sk-1"  # 太短，必然触发校验失败
    monkeypatch.setenv("DEEPSEEK_API_KEY", secret)

    with pytest.raises(ConfigError) as excinfo:
        get_settings()

    assert secret not in str(excinfo.value)


def test_direct_construction_without_key_is_allowed() -> None:
    """密钥是可选的；只有 require_llm_key() 才把它变成硬要求。"""
    assert Settings().deepseek_api_key is None


# ---------------------------------------------------------------- 默认值与派生


def test_defaults() -> None:
    settings = build()
    assert settings.app_env == "dev"
    assert settings.log_level == "INFO"
    assert settings.llm_model == "deepseek-chat"
    assert settings.erp_timeout_seconds == 15.0
    assert settings.erp_max_retries == 2
    assert settings.mcp_port == 9000
    assert settings.api_port == 8000
    assert settings.is_prod is False


def test_is_prod_follows_app_env() -> None:
    assert build(app_env="prod").is_prod is True


def test_mcp_sse_url_uses_loopback_when_listening_on_all_interfaces() -> None:
    assert build(mcp_host="0.0.0.0", mcp_port=9000).mcp_sse_url == "http://127.0.0.1:9000/sse"


def test_mcp_sse_url_keeps_explicit_host() -> None:
    assert build(mcp_host="10.0.0.5", mcp_port=9100).mcp_sse_url == "http://10.0.0.5:9100/sse"


def test_config_is_immutable() -> None:
    settings = build()
    with pytest.raises(ValidationError):
        settings.mcp_port = 1234  # type: ignore[misc]


# ---------------------------------------------------------------- 字段校验


@pytest.mark.parametrize("key", ["", "   ", "sk-1"])
def test_api_key_must_look_real_when_provided(key: str) -> None:
    with pytest.raises(ValidationError):
        Settings(deepseek_api_key=key)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("app_env", "staging"),
        ("log_level", "TRACE"),
        ("llm_base_url", "api.deepseek.com"),
        ("erp_base_url", "ftp://127.0.0.1:8081"),
        ("llm_model", "  "),
        ("mcp_host", ""),
        ("erp_timeout_seconds", 0),
        ("erp_timeout_seconds", 121),
        ("erp_max_retries", -1),
        ("mcp_port", 0),
        ("api_port", 65_536),
    ],
)
def test_invalid_enum_and_numeric_ranges(field: str, value: object) -> None:
    with pytest.raises(ValidationError):
        build(**{field: value})


def test_url_trailing_slash_is_normalized() -> None:
    settings = build(erp_base_url="http://127.0.0.1:8081/", llm_base_url="https://api.deepseek.com/")
    assert settings.erp_base_url == "http://127.0.0.1:8081"
    assert settings.llm_base_url == "https://api.deepseek.com"


# ---------------------------------------------------------------- 单例与安全输出


def test_get_settings_is_cached(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DEEPSEEK_API_KEY", VALID_KEY)
    assert get_settings() is get_settings()


def test_env_file_is_read(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text(
        f"DEEPSEEK_API_KEY={VALID_KEY}\nAPP_ENV=prod\nAPI_PORT=8123\n", encoding="utf-8"
    )
    monkeypatch.setattr(settings_module, "ENV_FILE", env_file)

    settings = get_settings()

    assert settings.app_env == "prod"
    assert settings.api_port == 8123


def test_env_var_overrides_env_file(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text(f"DEEPSEEK_API_KEY={VALID_KEY}\nAPI_PORT=8123\n", encoding="utf-8")
    monkeypatch.setattr(settings_module, "ENV_FILE", env_file)
    monkeypatch.setenv("API_PORT", "9001")

    assert get_settings().api_port == 9001


def test_safe_dict_masks_the_secret() -> None:
    snapshot = build().safe_dict()
    assert snapshot["deepseek_api_key"] == "***"
    assert VALID_KEY not in str(snapshot)


def test_repr_does_not_expose_the_secret() -> None:
    assert VALID_KEY not in repr(build())
