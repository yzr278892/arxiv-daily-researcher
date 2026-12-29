# syntax=docker/dockerfile:1
# 统一多阶段构建：`--target worker` 或 `--target webui`。
# 两个目标共享 slim 基底 + 公共依赖层（L2），各自的独有依赖只装一份；
# 构建时生成 Python 字节码，运行用户读取镜像内的缓存。

# ==================== 公共层：基底 + 时区 + 共享 Python 依赖 ====================
FROM python:3.12-slim AS common

# 国内网络默认使用阿里云镜像；遇到镜像源异常时可在 compose 构建时覆盖。
ARG PIP_INDEX_URL=https://mirrors.aliyun.com/pypi/simple/
ARG PIP_TRUSTED_HOST=mirrors.aliyun.com

LABEL maintainer="yzr278892"

ENV TZ=Asia/Shanghai \
    HOME=/app \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_INDEX_URL=${PIP_INDEX_URL} \
    PIP_TRUSTED_HOST=${PIP_TRUSTED_HOST}

RUN apt-get update && \
    apt-get install -y --no-install-recommends gosu tzdata && \
    rm -rf /var/lib/apt/lists/* && \
    ln -snf /usr/share/zoneinfo/$TZ /etc/localtime && \
    echo $TZ > /etc/timezone

WORKDIR /app

RUN groupadd --gid 1000 adr && \
    useradd --uid 1000 --gid adr --home-dir /app --shell /bin/bash --no-create-home adr

COPY docker/runtime-user.sh /usr/local/bin/adr-runtime-user.sh
RUN chmod 0755 /usr/local/bin/adr-runtime-user.sh

RUN --mount=type=cache,target=/app/.cache/pip \
    pip install \
      json5==0.13.0 requests==2.32.5 'webdavclient3>=3.14.0' && \
    python -m compileall -q -x '/site-packages/' /usr/local/lib/python3.12

# ==================== Worker 依赖层 ====================
FROM common AS worker-deps

COPY requirements-core.txt .
RUN --mount=type=cache,target=/app/.cache/pip \
    pip install \
      -r requirements-core.txt

# ==================== WebUI 依赖层 ====================
FROM common AS webui-deps

COPY requirements-webui.txt .
RUN --mount=type=cache,target=/app/.cache/pip \
    pip install \
      -r requirements-webui.txt

# ==================== Worker 最终镜像（target: worker） ====================
FROM worker-deps AS worker

LABEL description="ArXiv Daily Researcher - LLM-powered paper monitoring and analysis"

# cron 只属于 worker；WebUI 目标不装它。
RUN apt-get update && \
    apt-get install -y --no-install-recommends cron && \
    rm -rf /var/lib/apt/lists/*

COPY main.py VERSION* ./
# Worker does not include presentation-layer code.
COPY src/agents/ ./src/agents/
COPY src/config.py ./src/
COPY src/keyword_tracker/ ./src/keyword_tracker/
COPY src/modes/ ./src/modes/
COPY src/notifications/ ./src/notifications/
COPY src/parsers/ ./src/parsers/
COPY src/report/ ./src/report/
COPY src/scoring_policy.py ./src/
COPY src/sources/ ./src/sources/
COPY src/utils/ ./src/utils/
COPY .env.example ./
COPY configs/ ./configs/

# 镜像内的应用文件必须能由映射后的运行用户读取。
RUN touch ./src/__init__.py && \
    chmod -R a+rX main.py VERSION* .env.example src configs && \
    python -m compileall -q main.py src

COPY docker/entrypoint.sh /entrypoint.sh
RUN chmod +x /entrypoint.sh
COPY docker/arxiv-collector-entrypoint.sh /arxiv-collector-entrypoint.sh
RUN chmod 0755 /arxiv-collector-entrypoint.sh

RUN mkdir -p /app/data/reports/daily_research/markdown \
             /app/data/reports/daily_research/html \
             /app/data/reports/trend_research/markdown \
             /app/data/reports/trend_research/html \
             /app/data/reports/keyword_trend/markdown \
             /app/data/reports/keyword_trend/html \
             /app/data/reports/other_reports/supplement/markdown \
             /app/data/reports/other_reports/supplement/html \
             /app/data/daily_research /app/data/keywords \
             /app/data/history /app/data/reference_pdfs \
             /app/data/downloaded_pdfs /app/logs \
    && chown -R adr:adr /app/data /app/logs

HEALTHCHECK --interval=60s --timeout=20s --retries=3 --start-period=30s \
    CMD python /app/src/utils/container_health.py worker || exit 1

ENTRYPOINT ["/entrypoint.sh"]

# ==================== Modern WebUI image (target: webui) ====================
FROM webui-deps AS webui

LABEL description="ArXiv Daily Researcher - modern management WebUI"

COPY src/utils/config_io.py src/utils/request_identity.py ./src/utils/
COPY src/utils/runtime_settings.py ./src/utils/
COPY src/utils/llm_protocol.py src/utils/llm_parameters.py src/utils/llm_endpoint_capabilities.py ./src/utils/
COPY src/utils/secret_redaction.py ./src/utils/
COPY src/utils/llm_proxy.py ./src/utils/
COPY src/utils/subscription_state.py ./src/utils/
COPY src/utils/subscription_siwc.py ./src/utils/
COPY src/utils/llm_request_budget.py ./src/utils/
COPY src/utils/llm_health.py ./src/utils/
COPY src/utils/llm_providers.py src/utils/llm_model_catalog.py ./src/utils/
COPY src/utils/history_maintenance.py ./src/utils/
COPY src/utils/supplement_report_migration.py ./src/utils/
COPY src/utils/html_report_styles.py src/utils/html_report_templates.py ./src/utils/
COPY src/utils/backup.py ./src/utils/
COPY src/utils/daily_research_store.py src/utils/daily_research_store_schema.py ./src/utils/
COPY src/utils/paper_search_index.py ./src/utils/
COPY src/utils/legacy_history.py ./src/utils/
COPY src/utils/run_lock.py ./src/utils/
COPY src/utils/safe_url.py ./src/utils/
COPY src/utils/safe_markdown.py ./src/utils/
COPY src/utils/source_registry.py ./src/utils/
COPY src/utils/updater.py ./src/utils/
COPY src/utils/webdav_sync.py src/utils/report_publication.py ./src/utils/
COPY src/utils/webui_trigger.py ./src/utils/
COPY src/utils/trend_request.py ./src/utils/
COPY src/utils/zotero.py ./src/utils/
COPY src/utils/container_health.py ./src/utils/
COPY src/utils/arxiv_request.py src/utils/arxiv_cache.py src/utils/arxiv_collector.py src/utils/arxiv_client.py ./src/utils/
COPY src/modern_webui/ ./src/modern_webui/
COPY src/notifications/ ./src/notifications/
COPY VERSION* ./
COPY .env.example ./
COPY configs/ ./configs/

RUN touch ./src/__init__.py ./src/utils/__init__.py && \
    chmod -R a+rX VERSION* .env.example src configs && \
    python -m compileall -q src

RUN mkdir -p /app/data /app/logs /app/.modern-webui && \
    chown -R adr:adr /app/data /app/logs /app/.modern-webui

COPY docker/webui-entrypoint.sh /webui-entrypoint.sh
RUN chmod 0755 /webui-entrypoint.sh

EXPOSE 8501

HEALTHCHECK --interval=30s --timeout=15s --retries=3 --start-period=20s \
    CMD python /app/src/utils/container_health.py webui --url http://127.0.0.1:8501/api/health || exit 1

ENTRYPOINT ["/webui-entrypoint.sh"]
CMD ["uvicorn", "src.modern_webui.app:app", "--host", "127.0.0.1", "--port", "8501"]
