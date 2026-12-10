"""docker-compose 也是代码：它的接错方式都很安静。

这里只做静态校验（真起服务在 README 的手工验收里）：容器内用 127.0.0.1 连别的服务、
构建期变量写成运行期变量、少了健康检查导致 web 抢跑——这三类错 compose 不会报，
只会让本地「一键启动」变成一堆要人肉排查的容器。
"""

from __future__ import annotations

import pathlib
from typing import Any

import pytest
import yaml

ROOT = pathlib.Path(__file__).resolve().parents[3]
COMPOSE = ROOT / "docker-compose.yml"

pytestmark = pytest.mark.skipif(not COMPOSE.exists(), reason="compose 文件不在仓库根目录")


def load() -> dict[str, Any]:
    return yaml.safe_load(COMPOSE.read_text(encoding="utf-8"))


def test_all_four_services_are_defined() -> None:
    services = load()["services"]

    assert set(services) == {"mock-erp", "mcp", "api", "web"}


def test_containers_talk_to_each_other_by_service_name() -> None:
    """容器里的 127.0.0.1 是容器自己——这是「本地能跑、容器跑不通」的头号原因。"""
    services = load()["services"]

    for name in ("mcp", "api"):
        env = services[name]["environment"]
        for key in ("ERP_BASE_URL", "MCP_HOST"):
            assert "127.0.0.1" not in str(env[key]), f"{name}.{key} 用了回环地址"

    assert services["api"]["environment"]["MCP_HOST"] == "mcp"
    assert services["mcp"]["environment"]["ERP_BASE_URL"] == "http://mock-erp:8081"


def test_api_image_is_reused_by_the_tool_processes() -> None:
    """三个后端进程共用一个镜像：拆开只会让构建慢三倍，还会慢慢漂成不同版本。"""
    services = load()["services"]
    builds = {name: services[name].get("build") for name in ("mock-erp", "mcp", "api")}

    assert set(builds.values()) == {"./backend"}


def test_frontend_api_url_is_a_build_argument() -> None:
    """NEXT_PUBLIC_* 会被内联进产物：写成运行期环境变量等于没写。"""
    web = load()["services"]["web"]

    assert "NEXT_PUBLIC_API_BASE_URL" in web["build"]["args"]


def test_web_waits_for_a_healthy_api() -> None:
    services = load()["services"]

    assert services["web"]["depends_on"]["api"]["condition"] == "service_healthy"
    assert services["mcp"]["depends_on"]["mock-erp"]["condition"] == "service_healthy"


def test_api_starts_even_if_mcp_is_not_healthy() -> None:
    """api 只要求 mcp 已启动，不要求健康：MCP 不可用时 API 设计上就降级继续跑。"""
    assert load()["services"]["api"]["depends_on"] == ["mcp"]


def test_health_endpoints_are_polled() -> None:
    services = load()["services"]

    for name in ("mock-erp", "api"):
        probe = " ".join(services[name]["healthcheck"]["test"])
        assert "/health" in probe
