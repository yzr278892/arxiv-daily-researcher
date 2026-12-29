.PHONY: build up run stop logs run-once run-now build-multi deploy clean

# 路径按本 Makefile 定位，支持 make -C scripts 或 make -f scripts/Makefile。
PROJECT_DIR := $(abspath $(dir $(lastword $(MAKEFILE_LIST)))/..)
COMPOSE_FILE := $(PROJECT_DIR)/tests/docker-compose.yml
COMPOSE := docker compose --env-file "$(PROJECT_DIR)/.env" -f "$(COMPOSE_FILE)"
DEPLOY_COMPOSE := docker compose --env-file "$(PROJECT_DIR)/.env" -f "$(PROJECT_DIR)/docker-compose.yml"

# 构建本机源码 Worker/WebUI 镜像
build:
	$(COMPOSE) build

# 启动本机源码服务；tests Compose 的 Worker 使用 manual 模式。
up run:
	$(COMPOSE) up -d

# 停止本机源码服务
stop:
	$(COMPOSE) down

# 查看本机源码服务的实时日志
logs:
	$(COMPOSE) logs -f

# 立即运行一次 (容器运行完即退出)
run-once:
	$(COMPOSE) run --rm -e MODE=run-once worker

# 启动本机源码服务并立即运行一次
run-now:
	$(COMPOSE) up -d
	$(COMPOSE) exec -T --user adr worker python main.py

# 分别构建 Worker/WebUI 的多架构目标（支持 NAS ARM64）。
build-multi:
	docker buildx build --platform linux/amd64,linux/arm64 \
		--target worker -f "$(PROJECT_DIR)/docker/Dockerfile" \
		-t arxiv-daily-researcher-test-worker:local "$(PROJECT_DIR)"
	docker buildx build --platform linux/amd64,linux/arm64 \
		--target webui -f "$(PROJECT_DIR)/docker/Dockerfile" \
		-t arxiv-daily-researcher-test-webui:local "$(PROJECT_DIR)"

# 部署已发布的 GHCR 镜像，版本由根目录 docker-compose.yml 指定。
deploy:
	$(DEPLOY_COMPOSE) pull
	$(DEPLOY_COMPOSE) up -d

# 本机源码服务使用持久运行数据；清理容器时保留镜像和挂载数据。
clean: stop
