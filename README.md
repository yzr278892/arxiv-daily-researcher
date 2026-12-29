<div align="center">

<img src="assets/icon.svg" alt="" width="80" />

# ArXiv Daily Researcher

**按研究方向追踪论文，生成日报与专题报告**

<p>
  <a href="https://github.com/yzr278892/arxiv-daily-researcher/releases"><img alt="Release" src="https://img.shields.io/github/v/release/yzr278892/arxiv-daily-researcher?label=release" /></a>
  <a href="LICENSE"><img alt="AGPL-3.0" src="https://img.shields.io/badge/License-AGPL%20v3-blue.svg" /></a>
  <a href="#deployment"><img alt="Docker Compose" src="https://img.shields.io/badge/Docker-Compose-2496ED?logo=docker&amp;logoColor=white" /></a>
  <a href="README_EN.md"><img alt="English" src="https://img.shields.io/badge/README-English-blue.svg" /></a>
</p>

[快速开始](#quick-start) · [界面预览](#webui-preview) · [MCP 连接](#mcp-connection) · [部署与升级](#deployment)

</div>

ArXiv Daily Researcher 是自托管的论文追踪与分析工具。配置研究方向、词库与模型后，Worker 采集新论文和修订版，按关键词策略筛选相关工作，再对通过筛选的论文做全文分析。管理面板采用现代 ASGI WebUI（默认端口 `8501`），可在线阅读中文日报、补跑历史日期、检索论文归档、管理账户权限和配置通知。论文元数据、任务队列和交付状态保存在 SQLite，报告可输出为 HTML、Markdown 及供程序读取的 `manifest.json`。

## 核心功能

<table>
<tr>
<td colspan="2" align="center"><sub>— 数据采集与筛选 —</sub></td>
</tr>
<tr>
<td width="50%" valign="top">
<h3>数据源与词库</h3>
按分类追踪 arXiv，也可启用 OpenAlex 期刊（如 PRL、JCAP、Nature Astronomy、Science Bulletin 等）、Hugging Face Papers 与 Semantic Scholar TL;DR。支持手填关键词、参考 PDF 提取和 Zotero 同步词库。
</td>
<td width="50%" valign="top">
<h3>多模型评分与全文分析</h3>
为初筛和深度分析分别配置模型供应商，支持多个 OpenAI 兼容服务、免密钥服务以及可选的 ChatGPT 订阅授权。提供核心相关性 V2 与加权扣分策略、作者加分和阅读偏好，PDF 解析支持 PyMuPDF 或 MinerU。
</td>
</tr>
<tr>
<td colspan="2" align="center"><sub>— 报告生成与归档阅读 —</sub></td>
</tr>
<tr>
<td width="50%" valign="top">
<h3>日报、补跑与专题研究</h3>
定时或手动生成日报，按日期区间补跑过去日报并在冷却或中断后续跑队列；支持按主题和时间范围执行趋势研究与关键词趋势追踪。
</td>
<td width="50%" valign="top">
<h3>沙箱预览与论文管理</h3>
在浏览器内安全预览归档报告与 KaTeX 公式，也可单独打开 HTML。按来源、日期、分数检索历史论文，标记点赞/点踩、站内收藏，或将论文题录与 PDF 流式保存到 Zotero。
</td>
</tr>
<tr>
<td colspan="2" align="center"><sub>— 运维诊断与开放集成 —</sub></td>
</tr>
<tr>
<td width="50%" valign="top">
<h3>运行诊断、用量与通知</h3>
实时查看任务阶段、失败摘要、可搜索的完整日志以及输入、缓存输入和输出 Token 统计。结果通知支持邮件、企业微信、钉钉、Telegram、Slack 与通用 Webhook，发送失败按渠道持久化重试。
</td>
<td width="50%" valign="top">
<h3>权限、备份、维护与 MCP</h3>
提供四级账户角色、本地与 WebDAV 备份恢复、多步骤历史维护、多机共享 arXiv 采集器，以及按角色授权的 MCP 服务。
</td>
</tr>
</table>

## 目录

| 章节 |
| :--- |
| [快速开始](#quick-start) |
| [界面预览](#webui-preview) |
| [日常使用](#usage) |
| [账户权限与访问边界](#accounts-and-security) |
| [MCP 连接](#mcp-connection) |
| [部署与升级](#deployment) |
| [故障排查](#troubleshooting) |
| [许可证与反馈](#license) |

<a id="quick-start"></a>

## 快速开始

准备一台装有 Docker Compose 的 Linux AMD64 或 ARM64 主机，以及 Worker 和 WebUI 均可访问的模型服务。请使用同一 Release 对应的源码与镜像，可从发行页下载源码包或按下方命令检出标签。[GitHub Releases](https://github.com/yzr278892/arxiv-daily-researcher/releases)

### 1. 准备部署目录

```bash
git clone --branch v5.0 --depth 1 https://github.com/yzr278892/arxiv-daily-researcher.git
cd arxiv-daily-researcher
install -m 600 .env.example .env
mkdir -p configs data logs runtime
id -u
id -g
python3 -c 'import secrets; print(secrets.token_urlsafe(32))'
```

编辑 `.env`（保持 `0600` 权限），把运行账户的非零 UID 和 GID 填入 `PUID`、`PGID`，把生成的随机令牌填入 `WEBUI_SETUP_TOKEN`（至少 32 个字符）。该账户需对 `.env`、`configs/`、`data/`、`logs/` 和 `runtime/` 具有写权限。已有部署请按升级指南保留原有配置与数据。[安装与初始化](docs/guides/deployment.md#installation) · [升级步骤](docs/guides/deployment.md#upgrade)

### 2. 启动服务并创建管理员

```bash
docker compose config --quiet
docker compose pull
docker compose up -d
docker compose ps
```

确认 Worker 与 WebUI 均显示健康后，在 Docker 主机访问 `http://127.0.0.1:8501`。输入初始化令牌创建管理员账户。WebUI 默认只监听宿主机回环地址 `127.0.0.1:8501`；从其他设备访问时建议使用 SSH 隧道，或按部署指南配置 HTTPS 反向代理与 `WEBUI_COOKIE_SECURE=true`。[访问 WebUI](docs/guides/deployment.md#network)

### 3. 生成第一份日报

1. 打开「配置 → API」，添加模型供应商，分别为低成本评分与高成本深度分析选择模型，各点击一次「测试模型」确认可用。
2. 在「配置 → 关键词」填写研究背景与主关键词，在「配置 → 评分 → 词库来源」启用手填词库，在「配置 → 数据源」确认需要追踪的 arXiv 分类。
3. 打开「运行 → 每日研究」，先将单次论文上限设为 `5`，点击「保存所有更改」，再点击「开始每日研究」。
4. 任务完成后在「内容 → 报告」检查结果与评分；确认符合预期后，再调高日常处理上限并按需配置定时时间和通知渠道。

<a id="webui-preview"></a>

## 界面预览

点击截图可查看大图。侧边栏支持切换中英文、配色主题、浅色/深色模式与液态玻璃效果。

<table>
<tr>
<td width="50%" align="center" valign="top"><a href="assets/webui_daily_push_v4.png"><img src="assets/webui_daily_push_v4.png" alt="每日研究的运行阶段、处理进度和设置" width="100%" /></a><br /><b>每日研究</b></td>
<td width="50%" align="center" valign="top"><a href="assets/webui_model_options.png"><img src="assets/webui_model_options.png" alt="为评分与全文分析选择模型和参数" width="100%" /></a><br /><b>模型设置</b></td>
</tr>
<tr>
<td width="50%" align="center" valign="top"><a href="assets/webui_report_directory.png"><img src="assets/webui_report_directory.png" alt="按报告类型和来源浏览归档" width="100%" /></a><br /><b>报告归档</b></td>
<td width="50%" align="center" valign="top"><a href="assets/webui_report_actions.png"><img src="assets/webui_report_actions.png" alt="在报告中收藏论文或标记阅读偏好" width="100%" /></a><br /><b>报告阅读</b></td>
</tr>
<tr>
<td width="50%" align="center" valign="top"><a href="assets/webui_history_import_v4.png"><img src="assets/webui_history_import_v4.png" alt="历史维护任务的步骤结果、参数和重试入口" width="100%" /></a><br /><b>历史维护</b></td>
<td width="50%" align="center" valign="top"><a href="assets/webui_local_backups.png"><img src="assets/webui_local_backups.png" alt="生成、导入和管理 SQLite 备份" width="100%" /></a><br /><b>本地备份</b></td>
</tr>
<tr>
<td width="50%" align="center" valign="top"><a href="assets/webui_analytics_v4.png"><img src="assets/webui_analytics_v4.png" alt="模型输入、缓存输入和输出 Token 的用量统计" width="100%" /></a><br /><b>用量统计</b></td>
<td width="50%" align="center" valign="top"><a href="assets/webui_mcp.png"><img src="assets/webui_mcp.png" alt="MCP 服务、令牌和可用工具" width="100%" /></a><br /><b>MCP 工具</b></td>
</tr>
</table>

<a id="usage"></a>

## 日常使用

### 配置筛选策略、模型与采集

- **评分与词库**：在「配置 → 评分」选择评分策略。使用「核心相关性 V2」时，由主关键词加权相关度与至少一个强匹配决定推荐资格，参考词与作者加分参与排序；也可启用加权关键词加扣分模式。词库可组合手填词、参考 PDF 与 Zotero。
- **模型供应商与订阅**：在「配置 → API」为不同供应商分别配置端点、凭据与模型列表（支持无密钥服务）。管理员与高级用户可启用实验性的 ChatGPT 订阅授权；远程浏览器若无法直达本地回调页，将地址栏中的完整回调地址粘贴回发起授权的面板即可完成授权。[订阅授权与排查](docs/guides/subscription-providers.md)
- **共享 arXiv 采集器**：多台实例可共用一台宿主机上的 `arxiv-collector` 服务统一限速与分页缓存，避免多实例触发上游限流。可选联系邮箱由直接查询 arXiv 官方接口的实例发送。[共享采集配置](docs/guides/deployment.md#arxiv-collector)

### 运行任务与阅读归档

| 常见需求 | WebUI 操作 |
| :--- | :--- |
| 定时生成日报 | 在「运行 → 每日研究」设定运行时间并保存，点击「重启容器」；Worker 会在当前任务结束后应用新计划。 |
| 补跑过去日期 | 在「运行 → 过去日报」提交日期区间；若中断或触发来源冷却，等待后点击「继续待处理队列」。 |
| 专题与趋势分析 | 在「运行 → 趋势任务」设置关键词、日期和分类并选择综合分析提示词；在「关键词趋势追踪」统计归档中的主题演变。 |
| 预览与整理论文 | 在「内容 → 报告」预览报告或新标签页打开独立 HTML。可点赞、点踩，点击星标加入站内收藏或保存题录与 PDF 到 Zotero。「内容 → 检索」支持按标题、来源、分数和日期筛选。 |
| 接收通知结果 | 在「配置 → 通知」启用邮件或机器人渠道并发送测试消息，确认收件和格式正常。 |

### 诊断、日志与维护

| 页面 | 用途 |
| :--- | :--- |
| 系统 → 运行诊断 | 查看任务运行阶段、失败摘要、各数据源状态与模型健康记录。 |
| 系统 → 用量统计 | 按模型与时间范围统计普通输入、缓存输入和输出 Token。 |
| 系统 → 日志 | 展开「运行日志」或「其他日志」按预设筛选，打开后支持全文关键词和日志级别检索。 |
| 系统 → 历史维护 | 组合执行旧历史导入、数据补全、遗漏扫描、链接修复或 HTML 模板转换；步骤进度保存在 SQLite，未完成步骤可直接重试。 |
| 系统 → 备份与同步 | 创建、导入、导出或恢复本地 SQLite 备份，或按每日时间 / 自定义 Cron 通过 WebDAV 同步数据与报告。[定时同步示例](assets/webui_webdav_restore.png) · [备份与恢复指南](docs/guides/deployment.md#data-backup) |

<a id="accounts-and-security"></a>

## 账户权限与访问边界

启用 WebUI 身份验证后，系统提供四级账户角色。密码变更、登录失败和配置导出均受限速保护；配置导出 ZIP 需验证当前登录账户的密码，且敏感凭据仅对具备环境凭据权限的角色可见。

| 角色 | 权限范围 |
| :--- | :--- |
| 管理员 | 管理全部账户与角色分配、创建各级账户、重置或删除任意非管理员账户、启用或停用 MCP、修改环境凭据与订阅账户、导出含 `.env` 的完整配置。 |
| 高级用户 | 修改研究设置、环境凭据、ChatGPT 订阅账户、备份与同步；管理普通用户与访客账户（不可更改角色，也不可重置或删除管理员、本人或其他高级用户）；导出含 `.env` 的配置。 |
| 普通用户 | 修改研究设置、运行研究任务、创建访客账户、修改本人密码、导出不含 `.env` 的业务配置。 |
| 访客 | 只读查看报告、检索历史论文、查看收藏与用量统计、切换界面外观与语言。 |

<a id="mcp-connection"></a>

## MCP 连接

管理员在「系统 → MCP」启用服务后，具备权限的用户可按自身角色签发令牌，并在展开卡片中复制仅显示一次的明文令牌。令牌默认可查询报告、论文、用量与运行状态；签发包含「运行任务」权限的令牌后，客户端可提交研究、历史维护或 Zotero 同步任务，并按返回的 `request_id` 查询进度与结果。

在启动 Codex 的环境中设置 `ARXIV_DAILY_MCP_TOKEN`，并将下方地址替换为客户端可访问的 WebUI HTTPS 入口（保留 `/mcp` 路径）：

```bash
codex mcp add arxiv_daily_researcher --url https://example.org/mcp   --bearer-token-env-var ARXIV_DAILY_MCP_TOKEN
```

[令牌权限、工具列表与任务参数](docs/guides/mcp.md)

<a id="deployment"></a>

## 部署与升级

根目录 `docker-compose.yml` 面向正式部署，固定引用同一 Release 的 GHCR 镜像，支持 Linux AMD64 与 ARM64。可选的共享 `arxiv-collector` 复用 Worker 镜像，仅通过只读挂载读取 `.env`，不向容器进程环境注入无关密钥。

| 服务 | 镜像 |
| :--- | :--- |
| Worker | `ghcr.io/yzr278892/arxiv-daily-researcher:5.0` |
| WebUI | `ghcr.io/yzr278892/arxiv-daily-researcher-config-panel:5.0` |

### 运行文件与目录

- `runtime/config.json`：当前生效的运行配置（`configs/config.example.json` 仅为示例模板，`configs/config.json` 仅在旧版首次启动时迁移）。
- `.env`：模型密钥、通知凭据、WebDAV 凭据、账户注册表和容器控制参数（权限建议保持 `0600`）。
- `data/` 与 `logs/`：SQLite 数据库、生成报告、本地备份、任务队列与运行日志，由 `PUID` / `PGID` 映射的非 root 用户写入。

### 升级与源码构建

- **升级与回退**：升级前等待活动任务结束，保留原 Compose 文件与镜像标签，并备份 `.env`、`runtime/`、`data/`、`configs/` 和自定义模板。[升级与回退步骤](docs/guides/deployment.md#upgrade)
- **本机源码验证**：本地源码构建和开发测试仅使用 `tests/docker-compose.yml` 并配合独立数据目录，不要改动根目录的正式部署 Compose 文件。也可通过 GitHub Actions 手动运行日报或专题研究。[源码构建指南](docs/guides/deployment.md#source-deployment) · [GitHub Actions](docs/guides/deployment.md#github-actions)

<a id="troubleshooting"></a>

## 故障排查

| 现象 | 排查方式 |
| :--- | :--- |
| 其他设备打不开面板 | 运行 `docker compose ps` 检查两个容器是否健康。默认配置仅监听 `127.0.0.1:8501`，远程访问请使用 SSH 隧道或按网络指南配置受控入口。[网络设置](docs/guides/deployment.md#network) |
| 初始化令牌被拒绝 | 确认 `.env` 中已设置至少 32 个字符的 `WEBUI_SETUP_TOKEN` 且权限可读，执行 `docker compose up -d config-panel` 重载环境变量后再试。 |
| 模型测试通过但日报评分失败 | 打开「系统 → 运行诊断」核对失败阶段、模型与授权方式。连接测试仅验证短推理，日报评分还要求每个关键词返回符合校验规则的分值。[模型问题排查](docs/guides/subscription-providers.md#quota-errors-and-troubleshooting) |
| 日报提示缺少可用关键词 | 检查「配置 → 评分 → 词库来源」及对应词库内容：手填词库需包含主关键词，参考 PDF 和 Zotero 词库需先完成关键词提取。 |
| arXiv 进入冷却或限流 | 查看面板给出的重试时间。Docker Worker 会自动接手到期日报；过去日报待冷却结束后点击「继续待处理队列」。 |
| 订阅授权回调无法打开或被拒 | 确认当前登录账户为管理员或高级用户；远程访问时从浏览器地址栏复制完整回调 URL 粘贴回发起授权的面板。 |
| MCP 客户端缺少运行任务工具 | 使用具备运行权限的账户签发带「运行任务」权限的新令牌，并更新客户端环境变量。 |

<a id="license"></a>

## 许可证与反馈

本项目采用 [AGPL-3.0](LICENSE) 许可协议。提交问题时请附上部署方式、版本标签、复现步骤以及脱敏后的错误摘要（勿包含密钥、密码、邮箱或内网地址）。[更新日志](CHANGELOG.md) · [GitHub Issues](https://github.com/yzr278892/arxiv-daily-researcher/issues)
