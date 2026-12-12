# 开发入口（Makefile 只是 backend/tasks.py 的薄封装）
# Windows 上没有 make 时，直接：cd backend && uv run python tasks.py check

BACKEND := backend
FRONTEND := frontend
TASKS := uv run python tasks.py

.DEFAULT_GOAL := help
.PHONY: help install lint format type import-lint test cov check build clean dev web-install web-dev web-check up down

help:
	@echo "install      安装开发依赖"
	@echo "lint         ruff 静态检查"
	@echo "format       ruff 格式化"
	@echo "type         mypy 类型检查"
	@echo "import-lint  分层依赖契约校验"
	@echo "test         运行测试（含覆盖率门槛）"
	@echo "cov          生成 HTML 覆盖率报告"
	@echo "check        提交前全量校验"
	@echo "dev          起假 ERP + MCP + API（前台，Ctrl+C 一起停）"
	@echo "build        打包并校验 wheel 内容"
	@echo "clean        清理缓存"
	@echo "web-install  安装前端依赖"
	@echo "web-dev      启动前端开发服务器（需先起后端）"
	@echo "web-check    前端类型检查、单测与构建"
	@echo "up           docker compose 一键启动整套服务（需要 DEEPSEEK_API_KEY）"
	@echo "down         停止并清理容器"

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

dev:
	cd $(BACKEND) && $(TASKS) dev

build:
	cd $(BACKEND) && $(TASKS) build

clean:
	cd $(BACKEND) && $(TASKS) clean

web-install:
	cd $(FRONTEND) && npm ci

web-dev:
	cd $(FRONTEND) && npm run dev

web-check:
	cd $(FRONTEND) && npm run check && npm run build

up:
	docker compose up --build -d

down:
	docker compose down
