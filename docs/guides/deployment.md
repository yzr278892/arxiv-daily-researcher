# 部署与升级

[English](deployment-en.md) · [项目首页](../../README.md) · [更新日志](../../CHANGELOG.md)

<a id="installation"></a>

## 安装与初始化

准备一台支持 Docker Compose 的 Linux AMD64 或 ARM64 主机。选择源码包和两套 GHCR 镜像均已发布的同一版本，从发布页下载源码包并解压。根目录的 `docker-compose.yml` 拉取固定版本的 Worker 和 WebUI。Worker 运行定时和手动任务，WebUI 管理设置、任务和报告。[GitHub Releases](https://github.com/yzr278892/arxiv-daily-researcher/releases)

在解压目录准备文件与挂载目录。用 `id 用户名` 查询部署账户的 UID 和 GID，把非零的 UID 和 GID 分别填入 `.env` 的 `PUID` 和 `PGID`。该账户需要能写入 `.env` 和四个目录。把下方命令生成的随机令牌填入 `WEBUI_SETUP_TOKEN`，长度至少 32 个字符。

```bash
install -m 600 .env.example .env
mkdir -p configs data logs runtime
python3 -c 'import secrets; print(secrets.token_urlsafe(32))'
```

填写并保存 `.env` 后启动服务。

```bash
docker compose config --quiet
docker compose pull
docker compose up -d
docker compose ps
```

在 Docker 主机的浏览器打开 `http://127.0.0.1:8501`，输入初始化令牌并创建管理员。使用 SSH 隧道或反向代理时也输入同一令牌。本机健康检查可访问 `/api/health`。登录后，按快速开始设置模型、关键词和数据源。[首次运行](../../README.md#quick-start)

| 挂载路径 | 用途 |
| :--- | :--- |
| `.env` | 容器参数、服务凭据与 WebUI 账户配置 |
| `runtime/` | 当前应用配置 `config.json`、会话和订阅授权状态 |
| `configs/` | 配置样例、默认模板和用于迁移的旧版配置 |
| `data/` | SQLite、报告、任务队列、arXiv 缓存和冷却状态 |
| `logs/` | Worker 与任务日志 |

在「配置 → 账户」管理账户。管理员分配角色和启停 MCP；高级用户可以管理服务凭据；普通用户可以运行任务和修改业务配置；访客可以浏览报告、检索和查看用量。公开访客注册默认关闭，在可信网络有需要时可以设置 `WEBUI_GUEST_REGISTRATION_ENABLED=true`，再重建 WebUI。

<a id="network"></a>

## 面板访问、模型与代理

- **本机与 SSH 隧道**。WebUI 默认只绑定 Docker 主机的 `127.0.0.1:8501`。在远端设备运行 `ssh -N -L 8501:127.0.0.1:8501 -l YOUR_USER YOUR_HOST`，再用该设备的浏览器打开 `http://127.0.0.1:8501`。
- **LAN 或 Tailscale 直连**。在 `.env` 将 `ADR_WEBUI_BIND_ADDRESS` 设为宿主机在该网络的接口地址，再执行 `docker compose up -d config-panel`。通过该地址和 8501 端口访问。浏览器走 HTTP 时使用 `WEBUI_COOKIE_SECURE=false`。
- **HTTPS 反向代理**。同机代理可转发至回环地址上的 WebUI。浏览器统一通过 HTTPS 访问时，在 `.env` 设置 `WEBUI_COOKIE_SECURE=true` 并执行 `docker compose up -d config-panel`。保留登录验证。通过代理连接 MCP 时，客户端使用同一 HTTPS 入口下的 `/mcp`。

Worker 使用宿主机网络，WebUI 使用 Docker 网桥。模型服务或代理的共用地址需要两边都能访问。如果服务监听宿主机的回环地址，Worker 可以通过该地址访问，WebUI 则需要一个从网桥可达的监听接口。`host.docker.internal` 是 WebUI 的宿主机网关别名。将它用作共用地址前，先确认 Worker 也能解析并访问。使用两边均可路由的宿主机接口时，限制接口的访问来源。调整 UID、监听地址或 Secure Cookie 等 Compose 参数后，用原来的 Compose 文件和项目名重建相关服务。

在「配置 → 高级设置」按服务选择代理。LLM 范围涵盖模型目录、连接测试、研究调用和订阅授权。直连列表接受域名、地址和 CIDR。ChatGPT 订阅使用独立的授权回调。面板的「测试模型」会做一次简短的推理检查，消耗少量模型额度。订阅模型测试检查能否返回评分需要的 JSON，完整论文评分还会校验各项评分字段。[订阅授权与回调](subscription-providers.md)

<a id="upgrade"></a>

## 从已发布版本升级

1. 等待研究、Zotero 同步和维护任务结束。在「系统 → 备份与同步」生成 SQLite 备份。按当前部署的项目名、Compose 文件和 profile 执行 `docker compose stop`，再将 `.env`、`runtime/`、`data/`、`configs/` 和自定义挂载目录完整备份到部署目录之外。保留文件权限与属主、原 Compose 文件及覆盖文件，记下正在使用的固定镜像标签。SQLite 备份用于恢复数据库，完整备份用于回退整套部署。
2. 将目标发行版的源码包解压到另一目录。取出新 Compose 文件、`.env.example`、默认模板和 `scripts/check_upgrade_mounts.py`。继续使用原项目名、挂载路径、`PUID` 和 `PGID`。将需要的新变量合并到原 `.env`，保留其中的账户和凭据。自行修改过的模板也逐项合并。
3. 检查 WebUI 监听地址和 Compose 覆盖文件。移除旧补丁在 `/app/sitecustomize.py`、`/app/src/utils/history_report_patch.py` 或 `/usr/local/lib/python3.12/site-packages/sitecustomize.py` 的代码挂载。使用目标 Compose 文件及保留的覆盖文件运行下方检查。自定义部署在每条 Compose 命令中使用同一组 `-f` 参数和项目名。[面板访问](#network)

```bash
(
  set -o pipefail
  docker compose --profile '*' config --format json \
    | python3 scripts/check_upgrade_mounts.py
)
```

检查通过后，再拉取目标镜像并启动。共享采集主机在拉取、启动和查看状态的命令中加入 `--profile arxiv-collector`。

```bash
docker compose pull
docker compose up -d
docker compose ps
```

确认 Worker 和 WebUI 使用同一个固定版本标签，并等待已启用服务健康。重新登录，核对账户、历史报告、待处理队列和模型设置。在开始新任务前检查 Worker 能否加载配置。[检查 Worker 的配置](#verify-worker-config)

<a id="rollback"></a>

### 回退到升级前的部署

1. 等任务结束后按当前 Compose 配置停止服务。把升级后的挂载目录和 `.env` 另存一份，保留这期间新增的数据。
2. 用升级前的完整备份恢复一套干净的挂载目录与 `.env`，保留原有权限与属主。把原 Compose 文件和覆盖文件放回原位，确认两套镜像都使用之前的固定版本。
3. 使用原项目名和 profile 执行 `docker compose up -d`。检查服务健康状态，登录核对历史报告及配置。

<a id="verify-worker-config"></a>

### 检查 Worker 的配置

镜像健康检查确认 Worker 正在运行并可接收任务。升级或恢复配置后，可以用 Worker 的运行用户加载一次配置。配置检查不会启动研究或调用模型。

```bash
docker compose exec -T -u adr -e PYTHONPATH=/app/src arxiv-daily-researcher \
  python -c 'from config import settings; print("Worker configuration loaded")'
```

加载失败时，按错误提示检查 `runtime/config.json` 和 `.env`。修改后重新运行检查，再启动研究任务。

### 旧配置、账户与归档

- 启动时若缺少 `runtime/config.json`，会尝试从旧 `configs/config.json` 复制一份，原文件保留。默认值见 `configs/config.example.json`。
- 原管理员可沿用账户和密码；旧版其他账户以访客身份登录。管理员可为访客设定密码，再分配普通用户或高级用户角色。
- Zotero 未设置读取上限时，每次最多读取 100 篇。升级后的首次同步可能重新提取所选文献的关键词，并消耗模型额度。
- 每日研究中的 HTML 模板设置适用于新生成的日报、专题和关键词趋势报告。转换现有归档时，在「系统 → 历史维护」点击「创建历史维护任务」，选中「转换 HTML 报告模板」，再点项目标题选择目标模板。转换会改写可识别的异版本报告。需要保留原件时先备份报告目录。

<a id="data-backup"></a>

## 定时、备份与恢复

在「运行 → 每日研究」设置运行时间并保存。定时以 Worker 的容器时区为准，发布版 Compose 默认使用 `Asia/Shanghai`。点击侧边栏的「重启容器」，Worker 会在运行中的任务结束后重启。使用终端时，等任务结束再执行 `docker compose restart arxiv-daily-researcher`。源码 Compose 的 Worker 默认按需运行。

在「系统 → 历史维护」点击「创建历史维护任务」，勾选要执行的项目，点击已选项目标题可展开其中的参数。创建任务时会保存所选步骤、参数和运行方式。「每步论文上限」适用于历史补全、遗漏扫描和旧历史补充报告。填 0 表示不限。任务在 Worker 空闲时启动，指定时间段按容器时区计算。已启动的任务可在时段结束后继续运行。展开记录可查看进度，失败或部分完成后可重试剩余步骤。

在「系统 → 备份与同步」管理这些文件。

- **本地 SQLite 备份**。「生成备份」创建快照，「导入备份」校验文件并加入列表。每行的三点菜单提供重命名、导出、恢复和删除。恢复需要 Worker 空闲，并会为已有数据库保留回滚快照。恢复期间暂停收藏和点踩写入，完成后可重新操作。
- **WebDAV**。可同步配置、历史数据库、关键词数据和报告文件。管理员或高级用户可以配置凭据，在卡片上测试连接、上传或下载。选择「定时」时可设置每日同步时间，已有的自定义 Cron 表达式可原样编辑。定时同步按发布版 Worker 的容器时区执行。下载默认读取当前备份，早期目录结构使用「下载旧版备份」。恢复前先备份当前文件。面板会暂存所选内容并按 Worker 的规则校验配置，随后在 Worker 空闲时写入。[检查恢复后的配置](#verify-worker-config)
- **配置 ZIP**。导出需验证当前密码。管理员和高级用户可导出 `config.json` 与 `.env`；普通用户可导出 `config.json`。ZIP 可能含有凭据，请保存到受控位置。

如设置自定义 `paths.data_dir`，数据库、报告、历史文件和 PDF 默认随该目录调整，单独设置的路径优先。为所用目录配置持久挂载，并确保两个容器的可见路径和权限一致。

Worker 在启动时和每天 03:23 清理到期任务日志，包括手动任务和通知日志。容器的 `LOG_KEEP_DAYS` 默认为 30 天。按文件修改时间计算，并跳过容器内仍打开的日志。

<a id="arxiv-collector"></a>

## 多主机共享 arXiv 采集

同一实例的日报、专题和历史补查共用串行请求队列。默认在上一条上游请求完成后至少等待 6 秒，再开始下一条。成功分页和冷却状态保存在数据目录的 `arxiv/` 下。限流后，任务按 `Retry-After` 或本地退避规则给出的时间重试。

在「配置 → 数据源 → arXiv」可填写可选的联系邮箱，保存到 `runtime/config.json` 的 `sources.arxiv.contact_email`。邮箱只随直接发往 arXiv 官方查询接口的请求发送。启用共享采集后，以实际查询 arXiv 的采集端设置为准。采集器读取启动时的配置，修改采集端联系邮箱后需要重建采集器。[本机采集设置](../../assets/webui_arxiv_local.png)

1. 在采集主机的 `.env` 设置 `ARXIV_COLLECTOR_TOKEN`。使用 32–512 个字母、数字或 `-._~+/=` 内的字符。该主机的 `ARXIV_COLLECTOR_URL` 留空。
2. 将 `ADR_ARXIV_COLLECTOR_BIND_ADDRESS` 设为可信网络的接口地址，或使用 HTTPS 代理转发回环监听。端口默认 8731，可用 `ADR_ARXIV_COLLECTOR_PORT` 调整。启动采集器。

   ```bash
   docker compose --profile arxiv-collector up -d arxiv-collector
   ```

3. 以管理员或高级用户在各客户端的「配置 → 数据源」打开「共享 arXiv 采集服务」，填入各客户端可访问的地址和同一令牌，再保存。设置从下一次任务生效。[共享采集设置](../../assets/webui_arxiv_collector.png)

修改采集端配置后，在上面的启动命令中加入 `--force-recreate`。轮换令牌时，同时更新各客户端的令牌。

采集端暂时不可用时保留任务进度。过去日报可在重试时间到达后选择「继续待处理队列」。关闭共享开关后保存，可恢复本机采集并保留已填的地址和令牌。纯 `.env` 配置的客户端可设置 `ARXIV_COLLECTOR_ENABLED=false` 切回本机。省略该变量时，已配置的 `ARXIV_COLLECTOR_URL` 会启用共享采集。

<a id="source-deployment"></a>

## 本机源码与单独运行

`tests/docker-compose.yml` 构建源码镜像。为验证准备独立检出的源码、`.env` 和空的运行数据目录，按安装步骤设置 UID、GID 与初始化令牌。[安装与初始化](#installation)

源码 Compose 使用固定的容器名和镜像标签。下方的覆盖文件隔离容器名、镜像标签和 WebUI 端口，可在已有源码容器的主机并行运行。命令在这个独立检出目录执行。

```bash
cat > tests/compose.verify.yml <<'YAML'
services:
  worker:
    container_name: adr-source-check-worker
    image: adr-source-check-worker:local
  config-panel:
    container_name: adr-source-check-webui
    image: adr-source-check-webui:local
  arxiv-collector:
    image: adr-source-check-worker:local
YAML
export ADR_TEST_WEBUI_PORT=18501
docker compose --env-file .env -p adr-source-check \
  -f tests/docker-compose.yml -f tests/compose.verify.yml config --quiet
docker compose --env-file .env -p adr-source-check \
  -f tests/docker-compose.yml -f tests/compose.verify.yml up -d --build worker config-panel
docker compose --env-file .env -p adr-source-check \
  -f tests/docker-compose.yml -f tests/compose.verify.yml ps
```

在 `http://127.0.0.1:18501` 打开验证面板。如果启用源码采集器，使用同一组 Compose 参数并分配独立的 `ADR_ARXIV_COLLECTOR_PORT`。实际验证论文流程时，可将单次最大处理论文数设为 5 以控制用量。

在独立的 Python 环境中，`python main.py --retry-due` 接手到期的日报重试，`python main.py --mode backfill_run --resume-pending` 继续已有的过去日报队列。

<a id="github-actions"></a>

## 用 GitHub Actions 运行研究

使用 **ArXiv Daily Research** 生成日报，使用 **ArXiv Trend Research** 运行专题。按工作流定义将两档模型的 API Key、端点和模型名存入仓库 Secrets。未填写的可选温度和通知设置使用应用默认值。[日报工作流](../../.github/workflows/daily-run.yml) · [专题工作流](../../.github/workflows/trend-research.yml)

日报手动运行时填写 `keywords`，也可设置仓库变量 `DAILY_RESEARCH_KEYWORDS`。专题任务填写关键词，按需指定时间范围和分类。关键词用空格分隔，含空格的词组用引号包裹，如 `"reduction map" entanglement`。日报的定时触发默认关闭。验证一次手动运行后，可在工作流文件中启用 `schedule`。

两个工作流在同一仓库共享 Actions 缓存中的 SQLite 数据和 arXiv 冷却与分页状态。每次运行的报告和日志作为工作流产物保留 30 天。使用共享采集器时，将地址设为仓库变量 `ARXIV_COLLECTOR_URL`，令牌存入 Secret `ARXIV_COLLECTOR_TOKEN`，并确认运行器能访问采集端。地址也可放入同名 Secret，仓库变量优先。
