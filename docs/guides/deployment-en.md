# Deployment and upgrades

[中文](deployment.md) · [Project home](../../README_EN.md) · [Changelog](../../CHANGELOG.md)

<a id="installation"></a>

## Install and set up the panel

Use a Linux AMD64 or ARM64 host with Docker Compose. Choose a release with a published source archive and both matching GHCR images. Download and extract the archive from the releases page. Its root `docker-compose.yml` pulls pinned Worker and WebUI images. The Worker handles scheduled and on-demand tasks. The WebUI manages settings, tasks, and reports. [GitHub Releases](https://github.com/yzr278892/arxiv-daily-researcher/releases)

Prepare the following files and mount directories in the extracted directory. Run `id USERNAME` to find the deployment user's nonzero UID and GID, then set `PUID` and `PGID` in `.env`. The mapped user needs write access to `.env` and all four directories. Set `WEBUI_SETUP_TOKEN` to the random token generated below. The token must be at least 32 characters long.

```bash
install -m 600 .env.example .env
mkdir -p configs data logs runtime
python3 -c 'import secrets; print(secrets.token_urlsafe(32))'
```

After editing and saving `.env`, start the services.

```bash
docker compose config --quiet
docker compose pull
docker compose up -d
docker compose ps
```

Open `http://127.0.0.1:8501` in a browser on the Docker host. Enter the setup token and create the administrator. Use the same token when connecting through an SSH tunnel or reverse proxy. The local health endpoint is `/api/health`. Once signed in, follow the quick start to configure models, keywords, and sources. [First run](../../README_EN.md#quick-start)

| Mount path | Purpose |
| :--- | :--- |
| `.env` | Container settings, service credentials, and WebUI accounts |
| `runtime/` | Active `config.json`, sessions, and subscription authorization state |
| `configs/` | Example configuration, default templates, and legacy configuration for migration |
| `data/` | SQLite, reports, task queues, and arXiv cache and cooldown state |
| `logs/` | Worker and task logs |

Manage accounts under **Configuration → Accounts**. The administrator assigns roles and controls the MCP service. Advanced users can manage service credentials. The **User** role can run tasks and change research settings. Guests can browse reports, search, and view usage. Public guest registration defaults to off. To enable it on a trusted network, set `WEBUI_GUEST_REGISTRATION_ENABLED=true` and recreate the WebUI.

<a id="network"></a>

## Panel access, models, and proxies

- **Local browser or SSH tunnel.** The WebUI binds to `127.0.0.1:8501` on the Docker host by default. From a remote device, run `ssh -N -L 8501:127.0.0.1:8501 -l YOUR_USER YOUR_HOST` and open `http://127.0.0.1:8501` on that device.
- **Direct LAN or Tailscale access.** In `.env`, set `ADR_WEBUI_BIND_ADDRESS` to the host interface address for that network, then run `docker compose up -d config-panel`. Connect to that address on port 8501. Use `WEBUI_COOKIE_SECURE=false` when the browser connects over HTTP.
- **HTTPS reverse proxy.** A proxy on the Docker host can forward requests to the WebUI on loopback. If browsers always connect over HTTPS, set `WEBUI_COOKIE_SECURE=true` in `.env` and run `docker compose up -d config-panel`. Keep panel authentication enabled. For MCP through the proxy, clients use `/mcp` at the same HTTPS origin.

The Worker uses host networking and the WebUI uses a Docker bridge. A shared model or proxy address must be reachable from both. The Worker can connect to a host service on loopback, while the WebUI needs a listener reachable from the bridge. `host.docker.internal` is the WebUI's host gateway alias. Before using it as a shared address, verify that the Worker can resolve and reach it too. For a host interface reachable from both containers, restrict access to the clients that need it. After changing Compose settings such as UID, bind address, or secure cookies, recreate the affected services with the original Compose files and project name.

Choose proxy scopes under **Configuration → Advanced**. The LLM scope covers model discovery, connection tests, research requests, and subscription sign-in. The bypass list accepts domains, addresses, and CIDR ranges. ChatGPT subscription sign-in uses a separate authorization callback. **Test model** runs a short inference check and uses a small amount of model quota. For subscription models it checks the JSON response format used for scoring. Full paper scoring also validates the individual score fields. [Subscription sign-in and callbacks](subscription-providers.md)

<a id="upgrade"></a>

## Upgrade from a published release

1. Wait for research, Zotero sync, and maintenance tasks to finish. Create a SQLite backup in **System → Backup & Sync**. Run `docker compose stop` with your current project name, files, and profiles. Back up `.env`, `runtime/`, `data/`, `configs/`, and any custom mounts outside the deployment directory. Preserve ownership and permissions, keep the original Compose files and overrides, and record the fixed image tags in use. The SQLite backup restores the database. The complete backup lets you roll back the deployment.
2. Extract the target release's source archive to a separate directory. Take the Compose file, `.env.example`, default templates, and `scripts/check_upgrade_mounts.py` from it. Keep the project name, mount paths, `PUID`, and `PGID`. Merge any new variables into the existing `.env` so it retains accounts and credentials. Merge changes into templates you have customized.
3. Check the WebUI bind address and Compose overrides. Remove old patch mounts targeting `/app/sitecustomize.py`, `/app/src/utils/history_report_patch.py`, or `/usr/local/lib/python3.12/site-packages/sitecustomize.py`. Run the check below with the target Compose file and the overrides you kept. In custom deployments, use the same `-f` arguments and project name in each Compose command. [Panel access](#network)

```bash
(
  set -o pipefail
  docker compose --profile '*' config --format json \
    | python3 scripts/check_upgrade_mounts.py
)
```

Once the check passes, pull the target images and start the services. On a shared collector host, add `--profile arxiv-collector` to the pull, start, and status commands.

```bash
docker compose pull
docker compose up -d
docker compose ps
```

Confirm that the Worker and WebUI use the same fixed release tag and wait for the enabled services to become healthy. Sign in again and review accounts, reports, pending queues, and model settings. Check that the Worker loads its configuration before starting new tasks. [Worker configuration check](#verify-worker-config)

<a id="rollback"></a>

### Roll back to the previous deployment

1. Wait for tasks to finish and stop the services using the current Compose configuration. Set aside the upgraded mounts and `.env` to preserve data created since the upgrade.
2. Restore clean mount directories and `.env` from the complete pre-upgrade backup, preserving ownership and permissions. Restore the old Compose files and overrides and confirm that both images use the previous fixed version.
3. Run `docker compose up -d` with the original project name and profiles. Check service health, sign in, and verify your reports and settings.

<a id="verify-worker-config"></a>

### Check the Worker configuration

The container health check confirms that the Worker is running and can receive tasks. After an upgrade or a configuration restore, load the settings as the Worker user to check them without starting a research run or calling a model.

```bash
docker compose exec -T -u adr -e PYTHONPATH=/app/src arxiv-daily-researcher \
  python -c 'from config import settings; print("Worker configuration loaded")'
```

If the check fails, use the error to locate the settings in `runtime/config.json` or `.env`. Check again after fixing them and before starting research.

### Legacy configuration, accounts, and reports

- If `runtime/config.json` is missing at startup, the app attempts to copy the legacy `configs/config.json`, keeping the original. See `configs/config.example.json` for default settings.
- The original administrator keeps the existing credentials. Other legacy accounts sign in as guests. The administrator can set a password for a guest and assign the **User** or **Advanced user** role.
- Zotero reads up to 100 papers per sync when no limit is configured. The first sync after the upgrade may re-extract keywords for the selected papers and use model quota.
- The Daily Research HTML template setting applies to newly generated daily, topic, and keyword-trend reports. To convert archives, go to **System → History Maintenance**, select **Create a History Maintenance Task**, and check the HTML template conversion step. Click its title to choose the target template. Conversion replaces recognized reports that use a different template. Back up the report directory first if you need the originals.

<a id="data-backup"></a>

## Scheduling, backups, and restores

Set and save the run time in **Run → Daily Research**. The schedule uses the Worker's container time zone, which defaults to `Asia/Shanghai` in the release Compose file. Use **Restart** in the sidebar. The Worker waits for active tasks to finish before restarting. To restart from the terminal, wait for tasks to finish and run `docker compose restart arxiv-daily-researcher`. The source Compose Worker runs on demand by default.

In **System → History Maintenance**, select **Create a History Maintenance Task**. Check the steps you want and click a selected step's title to open its settings. The task records its steps, parameters, and run mode. The per-step paper limit applies to history repair, omission scanning, and legacy supplement reports. A value of 0 allows all papers. Tasks start when the Worker is idle. Time windows use the container time zone, and tasks can continue after their window ends. Expand the task record to view progress and retry remaining steps after a failure or partial completion.

Manage these files under **System → Backup & Sync**.

- **Local SQLite backups.** Use **Create backup** to take a snapshot or **Import backup** to check a file and add it to the list. The three-dot menu for each backup offers rename, export, restore, and delete. Restoring requires an idle Worker and keeps a rollback snapshot of any existing database. You can edit favorites and dislikes again after the restore completes.
- **WebDAV.** Select the configuration, history database, keyword data, or reports to sync. Administrators and advanced users can configure credentials and use the card to test the connection, upload, or download. The **Scheduled** option accepts a daily time and preserves existing custom Cron expressions for editing. Scheduled sync uses the release Worker's container time zone. Download reads the current backup. Use **Download legacy backup** for the older directory layout. Back up your current files before restoring. The panel stages the selected files and validates settings with the Worker's rules, then applies them while the Worker is idle. [Check the restored configuration](#verify-worker-config)
- **Configuration ZIP.** Confirm your current password to export. Administrators and advanced users can export `config.json` and `.env`. The **User** role can export `config.json`. Store the ZIP somewhere with restricted access because it may contain credentials.

If you customize `paths.data_dir`, the default database, reports, history, and PDF paths move with it. Explicit paths take precedence. Mount the directories in use and give both containers the same paths and permissions.

The Worker prunes expired task logs at startup and daily at 03:23. This covers manual runs and notifications. The container setting `LOG_KEEP_DAYS` defaults to 30 days. Cleanup uses a file's last modification time and skips logs still open inside the container.

<a id="arxiv-collector"></a>

## Share arXiv collection across hosts

An installation's daily, topic, and history tasks share a serial request queue. By default each upstream request starts at least six seconds after the preceding one completes. Successful pages and cooldown state persist in `arxiv/` under the data directory. After a rate limit, retries use the time given by `Retry-After` or local backoff.

You can set an optional contact email under **Configuration → Data Sources → arXiv**. It is saved as `sources.arxiv.contact_email` in `runtime/config.json` and sent only on requests made directly to the official arXiv query endpoint. When shared collection is enabled, the collector that queries arXiv supplies its own contact setting. The collector reads configuration at startup, so recreate it to apply a contact change. [Local collection settings](../../assets/webui_arxiv_local_en.png)

1. Set `ARXIV_COLLECTOR_TOKEN` in the collector host's `.env`. Use 32–512 letters, digits, or characters from `-._~+/=`. Leave `ARXIV_COLLECTOR_URL` empty on the collector host.
2. Bind `ADR_ARXIV_COLLECTOR_BIND_ADDRESS` to a trusted interface, or forward the loopback listener through an HTTPS proxy. The default port is 8731. Set `ADR_ARXIV_COLLECTOR_PORT` to change it. Start the collector.

   ```bash
   docker compose --profile arxiv-collector up -d arxiv-collector
   ```

3. On each client, sign in as an administrator or advanced user, then turn on **Shared arXiv Collector** under **Configuration → Data Sources**. Enter a URL reachable from the client and the matching token, then save. The settings apply to the next task. [Shared collection settings](../../assets/webui_arxiv_collector_en.png)

After changing the collector's configuration, add `--force-recreate` to the start command above. When rotating the token, also update it on each client.

An unavailable collector leaves unfinished work queued. For past daily reports, use **Resume pending queue** once the indicated retry time arrives. Turn off shared collection and save to switch to local collection while keeping the saved URL and token. A client configured through `.env` can set `ARXIV_COLLECTOR_ENABLED=false` to use local collection. Leaving this variable unset allows a configured `ARXIV_COLLECTOR_URL` to enable shared collection.

<a id="source-deployment"></a>

## Source builds and standalone runs

`tests/docker-compose.yml` builds images from source. For validation, use a separate checkout, dedicated `.env`, and empty runtime data directories. Use the installation steps to set the UID, GID, and setup token. [Install and set up the panel](#installation)

The source Compose file uses fixed container names and image tags. The override below gives the containers separate names, image tags, and a WebUI port so they can run alongside your existing source containers. Run these commands from the separate checkout.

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

Open `http://127.0.0.1:18501` to validate the WebUI. If you start the source collector, use the same Compose arguments and assign it a separate `ADR_ARXIV_COLLECTOR_PORT`. For a live pipeline test, set the per-run limit to five papers to control usage.

From a standalone Python environment, use `python main.py --retry-due` to run a due daily retry, or `python main.py --mode backfill_run --resume-pending` to resume the past-report queue.

<a id="github-actions"></a>

## Research with GitHub Actions

Use **ArXiv Daily Research** for daily reports and **ArXiv Trend Research** for topic reports. Store the keys, endpoints, and model names for both roles in the repository Secrets defined by the workflows. The app uses its defaults for omitted temperature and notification settings. [Daily workflow](../../.github/workflows/daily-run.yml) · [Trend workflow](../../.github/workflows/trend-research.yml)

Enter `keywords` when starting a daily run manually, or set the `DAILY_RESEARCH_KEYWORDS` repository variable. Topic runs require keywords and accept optional date and category filters. Separate terms with spaces and use quotes for multiword phrases, such as `"reduction map" entanglement`. Daily scheduling is off by default. After a successful manual run, enable `schedule` in the daily workflow file if desired.

Both workflows share SQLite data and arXiv cooldown and pagination state through the Actions cache within the repository. Reports and logs from each run remain available as workflow artifacts for 30 days. To use a shared collector, set the `ARXIV_COLLECTOR_URL` repository variable and `ARXIV_COLLECTOR_TOKEN` Secret, and confirm that the runner can reach the collector. The URL can also be stored as a Secret of the same name. The repository variable takes precedence.
