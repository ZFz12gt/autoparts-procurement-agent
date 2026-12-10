# 开发入口（Makefile 只是 backend/tasks.py 的薄封装）
# Windows 上没有 make 时，直接：cd backend && uv run python tasks.py check

BACKEND := backend
TASKS := uv run python tasks.py

.DEFAULT_GOAL := help
.PHONY: help install lint format type import-lint test cov check build clean

help:
	@echo "install      安装开发依赖"
	@echo "lint         ruff 静态检查"
	@echo "format       ruff 格式化"
	@echo "type         mypy 类型检查"
	@echo "import-lint  分层依赖契约校验"
	@echo "test         运行测试（含覆盖率门槛）"
	@echo "cov          生成 HTML 覆盖率报告"
	@echo "check        提交前全量校验"
	@echo "build        打包并校验 wheel 内容"
	@echo "clean        清理缓存"

install:
	cd $(BACKEND) && uv sync --group dev

lint:
	cd $(BACKEND) && $(TASKS) lint

format:
	cd $(BACKEND) && $(TASKS) format

type:
	cd $(BACKEND) && $(TASKS) type

import-lint:
	cd $(BACKEND) && $(TASKS) import-lint

test:
	cd $(BACKEND) && $(TASKS) test

cov:
	cd $(BACKEND) && $(TASKS) cov

check:
	cd $(BACKEND) && $(TASKS) check

build:
	cd $(BACKEND) && $(TASKS) build

clean:
	cd $(BACKEND) && $(TASKS) clean
