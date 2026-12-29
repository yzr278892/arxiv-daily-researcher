# Access research data and run tasks through MCP

[简体中文](mcp.md) · [README](../../README_EN.md#mcp-connection)

## Enable and connect

1. Sign in as an administrator and turn on the service under **System → MCP**.
2. Issue a token from the same page. Administrators, advanced users, and regular users can grant scopes available to their own role. The MCP page is hidden for guests. The form selects all available scopes by default. Click a scope to clear it. Tokens expire after 30 days by default and can be made permanent.
3. Copy the token from the card that opens after issuance. The card shows its value only once. You can expand it later to see status, issue time, expiry, or last use, or to revoke the token. After a role change, issue a token under the new role if needed.
4. Set `ARXIV_DAILY_MCP_TOKEN` in the environment that launches Codex. Replace the example URL with your WebUI's reachable HTTPS endpoint and keep `/mcp` at the end. If you use a reverse proxy, forward this path to the WebUI as well. [Set up WebUI access](deployment-en.md#network)

Use the CLI command or add the TOML section to Codex's `config.toml`. [Codex MCP guide](https://learn.chatgpt.com/docs/extend/mcp?surface=cli)

```bash
codex mcp add arxiv_daily_researcher --url https://example.org/mcp \
  --bearer-token-env-var ARXIV_DAILY_MCP_TOKEN
```

```toml
[mcp_servers.arxiv_daily_researcher]
url = "https://example.org/mcp"
bearer_token_env_var = "ARXIV_DAILY_MCP_TOKEN"
```

Other MCP clients that support Streamable HTTP can use the same URL and bearer token.

## Scopes and tools

| Scope | Actions |
| :--- | :--- |
| `config:read` | Use `get_config_schema` to find fields and see when changes take effect by WebUI page. Use `get_config` to read values and the configuration revision. Manage credentials, service endpoints, and file paths in the WebUI. Some fields are read-only. |
| `config:write` | Pass proposed changes and the current revision to `preview_config_changes`. Review the diff, then call `apply_config_changes` with that revision and a UUID request ID. Reuse the ID to retry the same edit. On a revision conflict, read the configuration again and review the new diff. With cron scheduling, restart the Worker after saving a new daily run time. Includes `config:read`. |
| `reports:read` | Browse with `list_reports` or use `search_reports` to combine title and body criteria, phrases, exclusions, dates, sources, and types. The body search index persists across restarts and refreshes as reports change. Use `read_report` to open visible text, Markdown, HTML source, or a paper manifest when the archive has one. |
| `papers:read` | Use `search_papers` to find papers and obtain the exact source and paper ID. Use `get_paper` for metadata, scores, or analysis. Use `list_datasets` and `query_dataset` for `papers` and `deliveries`. Delivery records support grouping by day and source. |
| `stats:read` | Use `list_datasets` and `query_dataset` to look up runs and model usage. Select `mode: "aggregate"` for summaries, such as token totals by `model`. |
| `papers:preference` | Read the current revision with `get_paper`, then use `set_paper_preference` to favorite a paper, dislike it, or clear the preference. Includes `papers:read`. |
| `data:write` | Administrators and advanced users can use `update_paper` to correct a title, abstract, authors, categories, journal, or publication date. Supply the current revision. Edits stay with that source version across later fetches. If a task is using the database, retry when it finishes. Includes `papers:read` and `papers:preference`. |
| `papers:rescore` | Pass the exact `source` and `paper_id` to `rescore_paper`, then use its returned `request_id` with `get_rescore_status`. The Worker saves the new score using the current settings. Existing report files retain their original scores. Includes `papers:read`. |
| `tasks:read` | Use `list_tasks` for recent Worker tasks or `get_task_status` with a `request_id` to see one task's state and result summary. |
| `tasks:run` | Start Worker tasks available in the WebUI. This also covers resuming past daily reports, retrying history maintenance, and stopping running research tasks. Includes `tasks:read`. |

## Run background tasks

Issue a new token with **Run tasks** under **System → MCP** and update your client. MCP sends jobs to the same Worker queue as the WebUI and returns a `request_id`. Use `get_task_status` for the queue state, timestamps, and result summary. When available, `get_task_status` and `list_tasks` expose the current phase, history steps, or date counts under `progress`.

Keep polling the original `request_id` when daily research pauses for a source cooldown. Its `continuation` shows the daily run's `run_id`, attempt number, and retry time while it waits. Scheduled retries use the same run ID, and the original request reflects their outcome. Past daily report ranges have their own date batches. After using **Resume pending queue** or `resume_past_daily`, check the original range request for its date counts and result. The batch result includes any dates still marked as failed from earlier attempts.

The six task submission tools (`run_*` and `resume_past_daily`) accept an optional UUID `idempotency_key`. After a timeout, resend the same tool, key, and arguments through the same account to recover a queued request or its retained receipt. Changing the arguments for the same key returns `IDEMPOTENCY_CONFLICT`. With a key, `created: false` indicates reuse. Submissions without a key queue separately, while Zotero continues to reuse a queued or running sync.

| WebUI task | MCP tool and arguments |
| :--- | :--- |
| Daily research | `run_daily_research` runs once with the saved settings. |
| Past daily reports | `run_past_daily` takes an inclusive `date_from` and `date_to`. Both dates must be earlier than today on the server. Use `resume_past_daily` to continue unfinished dates. |
| Trend research | `run_trend_research` takes `keywords`, a date range, and `max_results`, with optional categories, sort order, and analysis prompt. |
| History maintenance | `run_history_maintenance` takes selected `steps` and runs during idle time or in a time window. Imports, scans, supplemental reports, and template conversions use the same options as the WebUI. Use `retry_history_task` with the original request ID to retry a failed or partially completed task or recover a queued, running, or successful retry. If that attempt fails, use its latest request ID to try again. |
| Zotero keyword sync | `run_zotero_keyword_sync` uses the saved library settings and waits for the Worker to be idle. |

Use `stop_task` with the request ID to stop a running daily research, past daily report, or trend task. Browse generated reports using the report tools.

A source cooldown can leave a daily research or past-report request in `deferred`. Follow automatic daily retries under **Run → Daily Research** and remaining past dates under **Run → Past Daily Reports**.

By default, the Worker keeps the most recent 200 terminal receipts for up to 30 days. History maintenance also records step progress and results in SQLite. Keep the original request ID to look up a history maintenance result or retry a failed or partially completed task after its receipt expires. Resending a submission with an idempotency key still depends on the queue and retained receipts.

## Pagination and retries

- Use `next_cursor` as the next call's `cursor`. Keep the same filters, dataset, view, and page size. When using a cursor to page through `query_dataset` rows, omit `offset`. For grouped summaries, use `next_offset` as the next `offset`.
- When a settings read, preview, or paper detail response returns JSON text in chunks, join them in order. If a paper's `section_status` indicates a paged score or analysis, select `view: "score"` or `view: "analysis"`. If `truncated_fields` flags the abstract or another field, select `view: "metadata"` to read the complete metadata.
- If the server returns `STALE_CURSOR`, restart at the first page with the original filters.
- Supply an optional UUID `idempotency_key` when submitting a rescore. After a timeout, use the same account, key, and arguments to recover the original request. To retry an unsuccessful rescore, pass the original request ID in `retry_of` and use a new key. Scores are saved in SQLite. Unsuccessful receipts follow the job record retention period.
