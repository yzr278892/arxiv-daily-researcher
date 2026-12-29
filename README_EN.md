<div align="center">

<img src="assets/icon.svg" alt="" width="80" />

# ArXiv Daily Researcher

**Track papers by research topic and generate daily or thematic reports**

<p>
  <a href="https://github.com/yzr278892/arxiv-daily-researcher/releases"><img alt="Release" src="https://img.shields.io/github/v/release/yzr278892/arxiv-daily-researcher?label=release" /></a>
  <a href="LICENSE"><img alt="AGPL-3.0" src="https://img.shields.io/badge/License-AGPL%20v3-blue.svg" /></a>
  <a href="#deployment"><img alt="Docker Compose" src="https://img.shields.io/badge/Docker-Compose-2496ED?logo=docker&amp;logoColor=white" /></a>
  <a href="README.md"><img alt="简体中文" src="https://img.shields.io/badge/README-简体中文-blue.svg" /></a>
</p>

[Quick start](#quick-start) · [WebUI preview](#webui-preview) · [MCP connection](#mcp-connection) · [Deployment and upgrades](#deployment)

</div>

ArXiv Daily Researcher is a self-hosted paper tracker and analysis pipeline. Once you set your topics, keyword libraries, and models, the Worker collects new papers and revisions, screens them with configurable scoring rules, and runs full-text analysis on papers that pass. The modern ASGI WebUI (port `8501`) lets you read Chinese-language reports, backfill past dates, search your archive, manage role-based accounts, and configure notifications. SQLite holds paper metadata, durable queues, and delivery state; reports are written as HTML, Markdown, and an optional machine-readable `manifest.json`.

## Features

<table>
<tr>
<td colspan="2" align="center"><sub>— Collection &amp; Screening —</sub></td>
</tr>
<tr>
<td width="50%" valign="top">
<h3>Sources and keyword libraries</h3>
Track arXiv categories alongside optional OpenAlex journals (such as PRL, JCAP, Nature Astronomy, and Science Bulletin), Hugging Face Papers, and Semantic Scholar TL;DR. Build libraries from manual terms, reference PDFs, or Zotero collections.
</td>
<td width="50%" valign="top">
<h3>Multi-model scoring and full-text analysis</h3>
Assign separate models to screening and deep analysis across multiple OpenAI-compatible providers (including keyless endpoints) or optional ChatGPT subscription authorization. Score with Core Relevance V2 or weighted/penalty rules, author bonuses, and reading preferences; extract PDF text via PyMuPDF or MinerU.
</td>
</tr>
<tr>
<td colspan="2" align="center"><sub>— Reports &amp; Archive —</sub></td>
</tr>
<tr>
<td width="50%" valign="top">
<h3>Daily reports, backfill, and topic trends</h3>
Run daily reports on a schedule or on demand, backfill past date ranges with a resumable queue across cooldowns or interruptions, and generate topic trend or keyword trend reports across your archive.
</td>
<td width="50%" valign="top">
<h3>Sandboxed preview and paper management</h3>
Preview archived reports with KaTeX equations and theme sync inside a sandboxed frame, or open standalone HTML. Search history by source, date, or score, record likes/dislikes, save favorites, or stream paper metadata and PDFs to Zotero.
</td>
</tr>
<tr>
<td colspan="2" align="center"><sub>— Operations &amp; Integration —</sub></td>
</tr>
<tr>
<td width="50%" valign="top">
<h3>Diagnostics, usage, and notifications</h3>
Inspect task stages, failure summaries, searchable full logs, and token usage broken down into input, cached input, and output tokens. Deliver notifications via Email (TLS), WeCom, DingTalk, Telegram, Slack, or generic webhook with per-channel retry.
</td>
<td width="50%" valign="top">
<h3>Roles, backups, maintenance, and MCP</h3>
Manage four account roles, local SQLite and WebDAV backup/restore, multi-step history maintenance, an optional shared arXiv collector, and a role-scoped MCP server.
</td>
</tr>
</table>

## Contents

| Section |
| :--- |
| [Quick start](#quick-start) |
| [WebUI preview](#webui-preview) |
| [Daily use](#usage) |
| [Account roles and access boundaries](#accounts-and-security) |
| [MCP connection](#mcp-connection) |
| [Deployment and upgrades](#deployment) |
| [Troubleshooting](#troubleshooting) |
| [License and feedback](#license) |

<a id="quick-start"></a>

## Quick start

Prepare a Linux AMD64 or ARM64 host with Docker Compose and a model endpoint reachable from both the Worker and WebUI. Use the source checkout and container images from the same release by downloading the release archive or cloning the tag below. [GitHub Releases](https://github.com/yzr278892/arxiv-daily-researcher/releases)

### 1. Prepare the deployment directory

```bash
git clone --branch v5.0 --depth 1 https://github.com/yzr278892/arxiv-daily-researcher.git
cd arxiv-daily-researcher
install -m 600 .env.example .env
mkdir -p configs data logs runtime
id -u
id -g
python3 -c 'import secrets; print(secrets.token_urlsafe(32))'
```

Edit `.env` (keeping mode `0600`), fill in nonzero `PUID` and `PGID` for the host user that owns the deployment, and set `WEBUI_SETUP_TOKEN` to the generated random token (at least 32 characters). That user must have write access to `.env`, `configs/`, `data/`, `logs/`, and `runtime/`. For existing installations, follow the upgrade steps to preserve settings and data. [Installation and setup](docs/guides/deployment-en.md#installation) · [Upgrade steps](docs/guides/deployment-en.md#upgrade)

### 2. Start the services and create an administrator

```bash
docker compose config --quiet
docker compose pull
docker compose up -d
docker compose ps
```

After both services report healthy, open `http://127.0.0.1:8501` on the Docker host and create the administrator account using the setup token. The WebUI binds to `127.0.0.1:8501` by default; for remote access, use an SSH tunnel or configure an HTTPS reverse proxy with `WEBUI_COOKIE_SECURE=true`. [WebUI access](docs/guides/deployment-en.md#network)

### 3. Generate your first daily report

1. Open **Configuration → API**, add a model provider, select a low-cost scoring model and a high-cost analysis model, and run **Test model** on each.
2. Under **Configuration → Keywords**, fill in your research background and primary keywords. Enable **Manual keyword library** under **Configuration → Scoring → Keyword library sources**, and confirm your arXiv categories under **Configuration → Data Sources**.
3. Open **Run → Daily Research**, set the per-run paper limit to `5`, click **Save All Changes**, and click **Start Daily Research**.
4. When the run completes, open **Content → Reports** to inspect the output and scores before increasing the daily limit or enabling schedules and notifications.

<a id="webui-preview"></a>

## WebUI preview

Click any screenshot to enlarge it. Use the sidebar to switch language, color theme, light/dark mode, and glass effects.

<table>
<tr>
<td width="50%" align="center" valign="top"><a href="assets/webui_daily_push_v4_en.png"><img src="assets/webui_daily_push_v4_en.png" alt="Daily research stages, processing progress, and settings" width="100%" /></a><br /><b>Daily research</b></td>
<td width="50%" align="center" valign="top"><a href="assets/webui_model_options_en.png"><img src="assets/webui_model_options_en.png" alt="Model and parameter selection for scoring and full-text analysis" width="100%" /></a><br /><b>Model settings</b></td>
</tr>
<tr>
<td width="50%" align="center" valign="top"><a href="assets/webui_report_directory_en.png"><img src="assets/webui_report_directory_en.png" alt="Reports organized by type and source" width="100%" /></a><br /><b>Report archive</b></td>
<td width="50%" align="center" valign="top"><a href="assets/webui_report_actions_en.png"><img src="assets/webui_report_actions_en.png" alt="Favorites and reading preferences on report paper cards" width="100%" /></a><br /><b>Report reading</b></td>
</tr>
<tr>
<td width="50%" align="center" valign="top"><a href="assets/webui_history_import_v4_en.png"><img src="assets/webui_history_import_v4_en.png" alt="History maintenance step results, task parameters, and Retry button" width="100%" /></a><br /><b>History maintenance</b></td>
<td width="50%" align="center" valign="top"><a href="assets/webui_local_backups_en.png"><img src="assets/webui_local_backups_en.png" alt="Controls to create, import, and manage SQLite backups" width="100%" /></a><br /><b>Local backups</b></td>
</tr>
<tr>
<td width="50%" align="center" valign="top"><a href="assets/webui_analytics_v4_en.png"><img src="assets/webui_analytics_v4_en.png" alt="Model usage split into input, cached input, and output tokens" width="100%" /></a><br /><b>Usage statistics</b></td>
<td width="50%" align="center" valign="top"><a href="assets/webui_mcp_en.png"><img src="assets/webui_mcp_en.png" alt="MCP service settings, tokens, and available tools" width="100%" /></a><br /><b>MCP tools</b></td>
</tr>
</table>

<a id="usage"></a>

## Daily use

### Configure scoring, models, and collection

- **Scoring and keyword libraries**: Pick a strategy under **Configuration → Scoring**. **Core Relevance V2** requires a weighted primary-keyword score plus at least one strong match to qualify, then ranks eligible papers using reference terms and author bonuses; weighted scoring with negative penalty terms is also available. Combine manual terms, reference PDFs, and Zotero as needed.
- **Model providers and subscriptions**: Configure endpoints, credentials, and model lists per provider under **Configuration → API** (including services that require no API key). Administrators and advanced users can authorize experimental ChatGPT subscriptions; when signing in from a remote browser whose callback cannot reach loopback, paste the full callback URL back into the panel that started authorization. [Subscription authorization and troubleshooting](docs/guides/subscription-providers.md)
- **Shared arXiv collector**: Multiple deployments can share one `arxiv-collector` instance to coordinate rate limits and page caching. Any optional contact email is sent by the instance querying the official arXiv API directly. [Shared collector setup](docs/guides/deployment-en.md#arxiv-collector)

### Run tasks and read archives

| Goal | WebUI action |
| :--- | :--- |
| Schedule daily reports | Set the run time under **Run → Daily Research**, save, and click **Restart**. The Worker applies the new schedule after its current task finishes. |
| Backfill past dates | Submit a date range under **Run → Past Daily Reports**. Use **Resume pending queue** after an interruption or source cooldown. |
| Topic and keyword trends | Set keywords, dates, categories, and a synthesis prompt under **Run → Trend Tasks**. Use **Keyword Trend Tracking** to measure term frequency across your archive. |
| Read and organize papers | Preview a report under **Content → Reports** or open standalone HTML. Like or dislike papers, and use the star to toggle favorites or save citations and PDFs to Zotero. Use **Content → Search** to filter by title, source, score, or date. |
| Receive run results | Enable Email or chat channels under **Configuration → Notifications** and send a test notification. |

### Diagnostics, logs, and maintenance

| Page | Purpose |
| :--- | :--- |
| System → Run Diagnostics | Check run stages, failure summaries, source health, and model health records. |
| System → Usage Statistics | Review input, cached input, and output tokens grouped by time range and model. |
| System → Logs | Expand **Run Logs** or **Other Logs** for preset filters; search open logs by keyword and severity. |
| System → History Maintenance | Combine legacy import, data repair, omission scanning, link repair, or HTML template conversion into one task. Progress persists in SQLite so unfinished steps can be retried. |
| System → Backup & Sync | Create, import, export, or restore SQLite backups, or sync data and reports over WebDAV on a daily time or custom cron schedule. [Schedule example](assets/webui_webdav_restore_en.png) · [Backup and restore guide](docs/guides/deployment-en.md#data-backup) |

<a id="accounts-and-security"></a>

## Account roles and access boundaries

When WebUI authentication is enabled, four account roles control access. Login attempts, password changes, and configuration exports are rate-limited. Downloading a configuration ZIP verifies the signed-in user's current password, and `.env` credentials are included only for roles with environment-management privileges.

| Role | Capabilities |
| :--- | :--- |
| Administrator | Manage all accounts and role assignments, create accounts of any role, reset or delete non-administrator accounts, enable or disable MCP, edit credentials and subscription accounts, and export configuration including `.env`. |
| Advanced User | Edit research settings, credentials, ChatGPT subscription accounts, and backup/sync settings; manage Regular User and Guest accounts (cannot change roles or reset/delete the Administrator, self, or peer Advanced Users); export configuration including `.env`. |
| Regular User | Edit research settings, run tasks, create Guest accounts, change own password, and export research configuration without `.env`. |
| Guest | Read-only access to reports, paper search, favorites, usage statistics, and personal display preferences. |

<a id="mcp-connection"></a>

## MCP connection

An administrator enables the MCP endpoint under **System → MCP**. Authorized users issue role-scoped tokens and copy the one-time plaintext secret from the expanded card. Tokens can query reports, papers, usage, and task status; issuing a token with **Run tasks** allows clients to submit research, history maintenance, or Zotero sync jobs and track progress via the returned `request_id`.

Set `ARXIV_DAILY_MCP_TOKEN` in the environment that launches Codex, and replace the example URL with the HTTPS endpoint your client can reach while keeping `/mcp`:

```bash
codex mcp add arxiv_daily_researcher --url https://example.org/mcp   --bearer-token-env-var ARXIV_DAILY_MCP_TOKEN
```

[Token scopes, tool reference, and task parameters](docs/guides/mcp-en.md)

<a id="deployment"></a>

## Deployment and upgrades

The root `docker-compose.yml` is for production deployment and pins matching GHCR images for Linux AMD64 and ARM64. The optional shared `arxiv-collector` profile reuses the Worker image and reads `.env` via a read-only file mount rather than injecting unrelated secrets into its process environment.

| Service | Image |
| :--- | :--- |
| Worker | `ghcr.io/yzr278892/arxiv-daily-researcher:5.0` |
| WebUI | `ghcr.io/yzr278892/arxiv-daily-researcher-config-panel:5.0` |

### Runtime files and directories

- `runtime/config.json`: active runtime settings (`configs/config.example.json` is the template; `configs/config.json` is read only once during first-time legacy migration).
- `.env`: API keys, notification and WebDAV credentials, account registry, and container controls (keep at mode `0600`).
- `data/` and `logs/`: SQLite databases, generated reports, local backups, task queues, and logs, written as the non-root `PUID` / `PGID` user.

### Upgrades and source builds

- **Upgrades and rollback**: Wait for active tasks to finish, retain your previous Compose file and image tags, and back up `.env`, `runtime/`, `data/`, `configs/`, and custom templates before upgrading. [Upgrade and rollback steps](docs/guides/deployment-en.md#upgrade)
- **Source builds and verification**: Local source builds and development validation must use `tests/docker-compose.yml` with isolated data directories rather than modifying the root deployment Compose file. Manual daily and trend runs are also supported via GitHub Actions. [Source build guide](docs/guides/deployment-en.md#source-deployment) · [GitHub Actions](docs/guides/deployment-en.md#github-actions)

<a id="troubleshooting"></a>

## Troubleshooting

| Symptom | Check |
| :--- | :--- |
| Another device cannot open the WebUI | Run `docker compose ps` to confirm both services are healthy. The default binding is `127.0.0.1:8501`; use an SSH tunnel or configure a controlled reverse proxy. [Network settings](docs/guides/deployment-en.md#network) |
| The setup token is rejected | Verify `WEBUI_SETUP_TOKEN` is at least 32 characters in `.env` and readable by the mapped user, then run `docker compose up -d config-panel` to reload it. |
| Model test passes but daily scoring fails | Inspect the failed stage, model, and authorization source under **System → Run Diagnostics**. Connection tests use a short prompt, whereas daily scoring validates a score for every configured keyword. [Model troubleshooting](docs/guides/subscription-providers.md#quota-errors-and-troubleshooting) |
| Daily run reports no usable keywords | Verify enabled sources under **Configuration → Scoring → Keyword library sources**: manual libraries need primary keywords, and reference PDF or Zotero libraries require a completed extraction. |
| arXiv enters a cooldown | Check the retry timestamp shown in the panel. The Docker Worker automatically runs due daily retries; for past daily reports, click **Resume pending queue** once the cooldown ends. |
| Subscription OAuth callback fails or is denied | Confirm the signed-in account is an Administrator or Advanced User. When authorizing remotely, copy the full callback URL from the browser address bar back into the initiating panel. |
| Task tools are missing in the MCP client | Issue a new token with **Run tasks** from an account permitted to run tasks, and update the client's token. |

<a id="license"></a>

## License and feedback

This project is licensed under [AGPL-3.0](LICENSE). When opening an issue, include your deployment method, release tag, reproduction steps, and a redacted error summary without keys, passwords, emails, or internal addresses. [Changelog](CHANGELOG.md) · [GitHub Issues](https://github.com/yzr278892/arxiv-daily-researcher/issues)
