"""包骨架冒烟测试：确保分层目录结构可导入，且版本号唯一可信。

这些测试只验证「骨架存在」，不验证任何业务行为。
"""

import autoparts
from autoparts import agent, api, domain, infrastructure, mcp, shared

SUBPACKAGES = (shared, domain, infrastructure, mcp, agent, api)


def test_version_is_semver() -> None:
    parts = autoparts.__version__.split(".")
    assert len(parts) == 3
    assert all(part.isdigit() for part in parts)


def test_all_subpackages_importable() -> None:
    for package in SUBPACKAGES:
        assert package.__name__.startswith("autoparts.")


def test_subpackage_docstrings_explain_responsibility() -> None:
    """每个层都必须用 docstring 写清职责，避免后来者乱塞代码。"""
    for package in SUBPACKAGES:
        assert package.__doc__, f"{package.__name__} 缺少职责说明 docstring"
        assert len(package.__doc__.strip()) >= 10
