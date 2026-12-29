# 通过 MCP 查询数据和运行任务

[English](mcp-en.md) · [README](../../README.md#mcp-connection)

## 启用和连接

1. 管理员登录 WebUI，在「系统 → MCP」打开服务开关。
2. 在同一页面签发令牌。管理员、高级用户和普通用户只能签发自己权限范围内的令牌，访客没有 MCP 入口。「签发令牌」会默认选中可用权限。点击权限胶囊可取消不需要的权限。有效期默认 30 天，也可设为永久有效。
3. 签发后，在自动展开的令牌卡片中复制仅显示一次的明文令牌。之后仍可展开卡片查看状态、签发时间、到期时间和最近使用时间，或撤销令牌。角色变化后按当前权限重新签发。
4. 在启动 Codex 的环境中设置 `ARXIV_DAILY_MCP_TOKEN`。将示例地址换成客户端可访问的 WebUI HTTPS 入口，并保留 `/mcp`。有反向代理时，将此路径一同转发给 WebUI。[设置 WebUI 访问](deployment.md#network)

可以运行 CLI 命令，也可以直接填写 Codex 的 `config.toml`。[Codex MCP 指南](https://learn.chatgpt.com/docs/extend/mcp?surface=cli)

```bash
codex mcp add arxiv_daily_researcher --url https://example.org/mcp \
  --bearer-token-env-var ARXIV_DAILY_MCP_TOKEN
```

```toml
[mcp_servers.arxiv_daily_researcher]
url = "https://example.org/mcp"
bearer_token_env_var = "ARXIV_DAILY_MCP_TOKEN"
```

其他支持 Streamable HTTP 的 MCP 客户端可使用同一地址和 Bearer 令牌。

## 权限与工具

| 权限 | 操作 |
| :--- | :--- |
| `config:read` | 用 `get_config_schema` 按 WebUI 页面了解可用字段和生效时机，再用 `get_config` 读取当前值和配置版本。部分字段只读，凭据、服务地址和文件路径在 WebUI 管理。 |
| `config:write` | 把拟修改的字段和当前版本交给 `preview_config_changes`。核对差异后，附上该版本和 UUID 请求编号调用 `apply_config_changes`。相同修改重试时沿用该编号。版本冲突时重新读取并核对差异。使用 cron 时，保存新的每日运行时间后需要重启 Worker。包含 `config:read`。 |
| `reports:read` | 用 `list_reports` 浏览归档，或用 `search_reports` 组合标题、正文、词组、排除词、日期、来源与类型。正文搜索可在重启后复用索引，并在报告变动时更新。用 `read_report` 查看可见文本、Markdown、HTML 源文，或在归档包含论文清单时读取清单。 |
| `papers:read` | 用 `search_papers` 查找论文并取得准确的来源和论文 ID。用 `get_paper` 读取题录、评分或分析。通过 `list_datasets`、`query_dataset` 查询 `papers` 和 `deliveries`，交付记录可按日期和来源汇总。 |
| `stats:read` | 用 `list_datasets` 和 `query_dataset` 查询任务运行和模型用量。汇总时选择 `mode: "aggregate"`，例如按 `model` 汇总 Token 用量。 |
| `papers:preference` | 用 `get_paper` 读取当前修订号，再用 `set_paper_preference` 收藏、标记不喜欢或清除偏好。包含 `papers:read`。 |
| `data:write` | 管理员和高级用户可用 `update_paper` 更正标题、摘要、作者、分类、期刊或发布日期。提交时提供当前修订号。更正随来源版本保存，后续采集会保留。若有任务占用数据库，等任务结束后重试。包含 `papers:read` 和 `papers:preference`。 |
| `papers:rescore` | 用 `rescore_paper` 为指定的 `source` 和 `paper_id` 排队重评。用返回的 `request_id` 调用 `get_rescore_status`。Worker 按当前配置保存新分数，已生成的报告保留当时的评分。包含 `papers:read`。 |
| `tasks:read` | 用 `list_tasks` 查看 Worker 的近期任务，或用 `get_task_status` 按 `request_id` 查询单项任务的状态和结果摘要。 |
| `tasks:run` | 启动 WebUI 支持的 Worker 任务。可续跑过去日报、重试历史维护，以及停止正在运行的研究任务。包含 `tasks:read`。 |

## 运行后台任务

在「系统 → MCP」签发包含「运行任务」的新令牌，并更新客户端使用的令牌。任务与 WebUI 共用 Worker 队列，提交成功会返回 `request_id`。用 `get_task_status` 查看队列状态、时间和结果摘要。有可用进度时，`get_task_status` 和 `list_tasks` 的 `progress` 会返回当前阶段、历史维护步骤或日期计数。

日报遇到来源冷却时，仍用原 `request_id` 查询。回执的 `continuation` 会显示实际日报的 `run_id`、尝试次数以及等待时的预计重试时间。计划重试沿用日报的运行编号，原请求会反映重试结果。过去日报按日期范围建立批次。使用「继续待处理队列」或 `resume_past_daily` 后，可查询原范围请求的日期计数和最终结果。批次结果也计入之前尝试中仍然失败的日期。

五个 `run_*` 工具和 `resume_past_daily` 都支持可选的 UUID `idempotency_key`。提交超时后，使用同一账户、工具、请求键和参数重发，可找回还在队列中或回执仍在保留期内的请求。使用同一键更改参数会收到 `IDEMPOTENCY_CONFLICT`。带键的响应中，`created: false` 表示复用了已有请求。省略键时，每次提交都会独立排队，Zotero 同步仍会合并到同一个等待中或运行中的同步任务。

| WebUI 任务 | MCP 工具和参数 |
| :--- | :--- |
| 每日研究 | `run_daily_research` 按已保存的配置运行一次。 |
| 过去日报 | `run_past_daily` 接收 `date_from` 和 `date_to`，包含起止两天。两个日期均须早于服务端今天。用 `resume_past_daily` 继续未完成的日期。 |
| 趋势任务 | `run_trend_research` 接收 `keywords`、起止日期和 `max_results`，可选分类、排序和综合分析提示词。 |
| 历史维护 | `run_history_maintenance` 接收所选 `steps`，支持闲时或指定时间段运行。导入、扫描、补充报告及模板转换使用与 WebUI 相同的参数。用 `retry_history_task` 按原编号重试失败或部分完成的请求，或找回仍在排队、运行中或已成功的重试。重试再次失败时，使用最新一次失败的请求编号继续。 |
| Zotero 关键词同步 | `run_zotero_keyword_sync` 使用已保存的词库配置，等待 Worker 空闲时同步。 |

可用 `stop_task` 和对应的请求编号停止正在运行的每日研究、过去日报或趋势任务。生成的报告可通过报告工具查询。

每日研究或过去日报遇到来源冷却时，当前回执会显示 `deferred`。在「运行 → 每日研究」可查看自动续跑，在「运行 → 过去日报」可查看剩余日期。

Worker 的终态回执默认最多保留最近 200 条，最长 30 天。历史维护还会把步骤进度和结果写入 SQLite。回执轮换后，可用保存的请求编号查询历史维护结果，并可按原编号继续重试失败或部分完成的步骤。提交阶段的幂等重发仍以队列和保留的回执为准。

## 分页与重试

- 用 `next_cursor` 作为下一次调用的 `cursor`，保留原有筛选条件、数据集、视图和页大小。对 `query_dataset` 的明细分页，使用游标时省略 `offset`。查询汇总结果时把 `next_offset` 传给 `offset`。
- 配置读取、配置差异和论文详情如返回分段 JSON 文本，按顺序拼接。若 `get_paper` 的 `section_status` 提示评分或分析已分页，选 `view: "score"` 或 `view: "analysis"`。若 `truncated_fields` 指出摘要等字段被缩短，选 `view: "metadata"` 读取完整元数据。
- 如果收到 `STALE_CURSOR`，用相同条件从第一页重新读取。
- 提交重评时可提供 UUID `idempotency_key`。提交超时后，使用原账户、原键和相同参数重发以找回已提交的请求。重试失败的重评任务时，将原请求编号传给 `retry_of`，并使用新键。成功评分保存在 SQLite，失败等终态回执按任务记录保留期限保存。
