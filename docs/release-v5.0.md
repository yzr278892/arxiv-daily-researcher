## 🚀 v5.0

ArXiv Daily Researcher 更新 Worker 和 WebUI 的模型配置、报告阅读、归档和运行管理。升级前核对备份、WebUI 监听地址和旧版代码挂载。[部署与升级指南](https://github.com/yzr278892/arxiv-daily-researcher/blob/v5.0/docs/guides/deployment.md#upgrade)

### ✨ 模型与研究

- **模型供应商**可各自设置端点、模型和凭据，并分别为低成本、高成本任务选择模型。支持无需密钥的兼容服务，也可按用途配置代理。
- **ChatGPT 订阅授权**作为实验性选项，可在自托管面板完成远程回调、管理多个授权账户，并为指定任务选择订阅模型。模型与额度取决于账号授权。连接测试使用与评分相同的 JSON 请求形态。[授权与故障排查](https://github.com/yzr278892/arxiv-daily-researcher/blob/v5.0/docs/guides/subscription-providers.md)
- **数据源与词库**增加 JCAP、Nature Astronomy 和 Science Bulletin。Zotero 同步支持读取上限和分批重试。arXiv 官方查询可配置联系邮箱，多个实例可共用同一采集器。

### ✨ 报告、归档与界面

- **报告**默认使用 v2 HTML 模板，日报附带 `manifest.json`。在报告浏览页右上角可刷新列表或预览所选报告。预览支持公式、主题同步和论文操作，可在新标签页打开独立 HTML。评分未达标的论文也可在预览中收藏，星形按钮按配置使用站内收藏或 Zotero。报告下拉框滚动时可加载较旧条目。
- **历史维护**可把多个步骤放进一个任务。SQLite 保存步骤进度和结果，队列回执轮换后仍可查询结果和重试未完成的步骤。归档 HTML 可在 v1 和 v2 间转换。转换会改写匹配的文件，请在运行前保留需要的原件。
- **任务与诊断**展示阶段进度、失败摘要、数据源和模型健康。运行日志和其他日志的预设筛选默认收起，点击对应标题展开。系统日志直接选择文件。可搜索已打开日志的完整内容。Token 用量可查看全部历史与不同显示单位。
- **账户和界面**提供四级权限、按角色授权的配置导出、窄屏布局和可关闭的液态玻璃效果。管理员可启用 MCP，用户可按角色签发、查看和撤销令牌。包含「运行任务」的新令牌可提交每日研究、过去日报、趋势任务、历史维护和 Zotero 关键词同步。客户端可按请求编号查询进度与续跑结果，或停止正在运行的研究任务。提交超时可用同一幂等键重发。[MCP 配置与工具](https://github.com/yzr278892/arxiv-daily-researcher/blob/v5.0/docs/guides/mcp.md)

### 🐛 可靠性与性能

- arXiv 冷却后，Docker 日报按原窗口恢复。过去日报继续处理剩余日期，批次结果也会计入以前失败的日期。Worker 心跳恢复后会继续领任务。闲时维护等待期间仍可提交研究任务。补充报告按完整 arXiv 版本补齐论文，积压按日期索引。面板发起的 Worker 重启会在当前任务结束后执行。
- 评分请求列出每个关键词的确切名称。模型漏掉或改写部分关键词时，Worker 保留已校验的分数，在评分预算内按编号补评一次。缓存参数兼容处理为实际推理保留一次请求。仍未通过校验的论文留在队列中，错误摘要仅记录校验问题。
- SQLite 保留报告交付与通知状态。日报邮件等附件就绪后发送，通知失败可按渠道重试。数据库恢复先校验备份，再归档当前库。WebDAV 支持手动、定时或报告完成后同步，已有的自定义 Cron 可继续编辑。恢复先暂存文件，按 Worker 的规则校验配置，随后在空闲时写入。
- PDF 下载与 Zotero 附件上传均通过临时文件流式传输，避免占用 WebUI 内存峰值并缩小并发锁粒度。报告预览、归档检索和日志采用按需读取，淘汰与短生命周期 SQLite 连接及时关闭。Worker 自动清理已过保留期的日志。
- 加固安全边界：WebUI 启用同源 CSRF 校验、默认安全响应头与有界登录/改密限速；归档报告预览改用严格白名单清理与随机 Nonce CSP，独立 HTML 报告统一使用带 SHA-384 SRI 校验的 KaTeX 0.19.1；对齐高级用户的订阅回调权限，限制同级与自删除/自重置；加固 SSRF、SMTP TLS 校验、Mermaid 标签清理与凭据脱敏。
- Docker 运维加固：Worker 通过临时文件安装用户 Crontab，不再残留无效 `/etc/cron.d/arxiv-daily`；共享 `arxiv-collector` 仅通过只读挂载读取 `.env` 并支持 IPv6 绑定与健康检查；原地重写 `.env` 时收紧 `0600` 权限；源码镜像构建统一应用文件和模板的读取权限，便于以映射后的非 root 用户执行任务。

### 🐳 镜像与升级

| 服务 | 镜像 |
| :--- | :--- |
| Worker | `ghcr.io/yzr278892/arxiv-daily-researcher:5.0` |
| WebUI | `ghcr.io/yzr278892/arxiv-daily-researcher-config-panel:5.0` |

Worker、WebUI 及可选采集器支持 Linux AMD64 和 ARM64。采集器复用 Worker 镜像。根目录 `docker-compose.yml` 引用固定标签，源码构建使用 `tests/docker-compose.yml`。本次发行提供服务端源码和镜像。

- WebUI 默认绑定 `127.0.0.1:8501`。此前通过 LAN 或 Tailscale 直连的部署需要检查监听地址或代理入口。
- 停止服务前等待任务结束。保留 `.env`、`runtime/`、`data/`、`configs/` 和已有的自定义模板，移除旧版代码补丁挂载。应用从 `runtime/config.json` 读取运行配置。
- 原管理员保留权限，其他旧版账户迁为访客。重新登录后可由管理员重新分配角色。配置 ZIP 下载需要当前密码。
- Zotero 未设置读取上限时每次读取最多 100 篇。升级后的首次同步可能重新提取这部分文献并产生模型用量。

[部署与回退步骤](https://github.com/yzr278892/arxiv-daily-researcher/blob/v5.0/docs/guides/deployment.md#upgrade) · [English deployment guide](https://github.com/yzr278892/arxiv-daily-researcher/blob/v5.0/docs/guides/deployment-en.md#upgrade)

### 📚 文档与验证

中英文 README 提供安装、日常操作和故障排查，截图使用隔离演示数据。部署指南列出升级、回退和恢复后的配置检查，MCP 指南说明按编号查询和重试任务。

Debian AMD64 的隔离验收覆盖首次安装、从正式版 v4.7 升级和恢复备份后回退。升级后核对了旧账户、配置、报告、收藏和待处理日期。Worker、WebUI 和共享采集器均通过启动检查。验收也覆盖了 WebDAV 配置恢复，以及 MCP 提交历史维护并由 Worker 修改样本报告。

发布工作流在原生 AMD64 与 ARM64 上验收候选镜像，再核对 GHCR 固定标签和 `latest`。发布中断后可用同一批已验证的镜像摘要重试。已有固定标签只在平台摘要一致时复用，两套镜像的固定标签均验证通过后再更新 `latest`。

[完整变更](https://github.com/yzr278892/arxiv-daily-researcher/blob/v5.0/CHANGELOG.md) · [中文 README](https://github.com/yzr278892/arxiv-daily-researcher/blob/v5.0/README.md) · [English README](https://github.com/yzr278892/arxiv-daily-researcher/blob/v5.0/README_EN.md)
