# 单镜像跑三个进程（假 ERP / MCP Server / API）：它们的依赖完全相同，
# 拆成三个镜像只会让构建慢三倍、让三个镜像慢慢漂移成不同的版本。
FROM python:3.13-slim

COPY --from=ghcr.io/astral-sh/uv:0.9.7 /uv /usr/local/bin/uv

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    PATH="/app/.venv/bin:$PATH"

WORKDIR /app

# 先只拷依赖清单：改业务代码时这一层命中缓存，不用重装依赖
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project

COPY src ./src
# 运行期配置与提示词：settings.py 用 parents[2] 定位 backend 根目录，所以这些要放在 /app 下
COPY harness.yaml ./
COPY prompts ./prompts
COPY skills ./skills
# 沙箱的 seccomp 允许表：不拷进去，容器里的沙箱就只能用 Docker 默认档
COPY config ./config

RUN uv sync --frozen --no-dev \
    && useradd --create-home --uid 10001 app \
    && chown -R app:app /app

USER app

EXPOSE 8000 8081 9000

# 默认起 API；compose 里用 command 覆盖成另外两个进程
CMD ["python", "-m", "autoparts.api"]
