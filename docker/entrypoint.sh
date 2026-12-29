#!/bin/bash
set -e

source /usr/local/bin/adr-runtime-user.sh

echo "================================================"
echo "  ArXiv Daily Researcher - Docker Container"
echo "  $(date '+%Y-%m-%d %H:%M:%S')"
echo "================================================"

adr_configure_runtime_user

# Create and verify all host-mounted application paths as the mapped NAS user.
# Root only touches container-internal cron/account files below, so new reports,
# SQLite files, logs and configuration backups never become root-owned.
for APP_DIRECTORY in \
    /app/data \
    /app/data/daily_research \
    /app/data/keywords \
    /app/data/reports/daily_research/markdown \
    /app/data/reports/daily_research/html \
    /app/data/reports/trend_research/markdown \
    /app/data/reports/trend_research/html \
    /app/data/reports/keyword_trend/markdown \
    /app/data/reports/keyword_trend/html \
    /app/data/reports/other_reports/supplement/markdown \
    /app/data/reports/other_reports/supplement/html \
    /app/data/history \
    /app/data/reference_pdfs \
    /app/data/downloaded_pdfs \
    /app/logs \
    /app/configs \
    /app/runtime; do
    adr_prepare_writable_directory "$APP_DIRECTORY"
done
adr_require_writable_file_if_present /app/.env

# Upgrade v4.1 deployments before cron reads the schedule. The helper only
# copies configs/config.json when runtime/config.json is still absent and
# leaves the source untouched for a safe rollback.
adr_run_as_user bash -c \
    'cd /app && PYTHONPATH=/app/src exec /usr/local/bin/python -c "from utils.config_io import ensure_runtime_config_path; ensure_runtime_config_path()"'

RUN_ON_STARTUP="${RUN_ON_STARTUP:-false}"
MODE="${MODE:-cron}"

echo "Mode: $MODE"
echo "Timezone: $TZ"
echo "Run on Startup: $RUN_ON_STARTUP"

# Apply retention now and daily, using the mapped user for the log volume.
LOG_KEEP_DAYS="${LOG_KEEP_DAYS:-30}"
LOG_RETENTION_CRON_LINE=""
if [[ "$LOG_KEEP_DAYS" =~ ^[0-9]+$ ]]; then
    LOG_RETENTION_CMD=(/usr/local/bin/python /app/src/utils/task_log_retention.py /app/logs "$LOG_KEEP_DAYS")
    adr_run_as_user "${LOG_RETENTION_CMD[@]}" || echo "WARNING: Task log retention will retry at the next scheduled check."
    LOG_RETENTION_CRON_LINE="23 3 * * * ${LOG_RETENTION_CMD[*]} >> /app/logs/system.log 2>&1"
else
    echo "WARNING: LOG_KEEP_DAYS must be a nonnegative integer. Task log retention is paused."
fi

# ==================== Interactive Setup Wizard ====================
# Run setup wizard on first deployment (no .env file) or when SETUP_WIZARD=true
SETUP_WIZARD="${SETUP_WIZARD:-auto}"
if [ "$SETUP_WIZARD" = "true" ]; then
    echo ""
    echo "Running interactive setup wizard..."
    adr_run_as_user bash -c 'cd /app && exec python src/utils/setup_wizard.py'
    echo "Setup wizard complete."
    echo ""
elif [ "$SETUP_WIZARD" = "auto" ] && [ ! -f /app/.env ]; then
    echo ""
    echo "No .env file detected — first deployment."
    echo "Running interactive setup wizard..."
    adr_run_as_user bash -c 'cd /app && exec python src/utils/setup_wizard.py'
    echo "Setup wizard complete."
    echo ""
fi

# Recover before any startup run, cron task or watcher can claim work.
webui_trigger() {
    adr_run_as_user env PYTHONPATH=/app/src /usr/local/bin/python -m utils.webui_trigger "$@"
}
webui_trigger --recover-worker-state --wait-for-activity --data-dir /app/data

# ==================== Release Update Availability ====================
# A container must not replace its own image.  Check GitHub Releases after a
# normal worker start, then the dedicated cron task below checks daily even if
# daily research is not run.  The Python entry point observes the WebUI toggle
# and sends a notification only when a newer release is available.
if [ "$MODE" = "cron" ] && [ "$RUN_ON_STARTUP" != "true" ]; then
    UPDATE_CHECK_LOG="/app/logs/update_$(date +%Y%m%d).log"
    echo "Checking published release availability in background..."
    adr_run_as_user bash -c \
        'cd /app && PYTHONPATH=/app/src exec /usr/local/bin/python -m utils.updater >> "$1" 2>&1' \
        _ "$UPDATE_CHECK_LOG" &
fi

# ==================== Single Execution Mode ====================
if [ "$MODE" = "run-once" ]; then
    LOG_FILE="/app/logs/cron_$(date +%Y%m%d_%H%M%S).log"
    echo "Running in single-execution mode..."
    echo "Log: $LOG_FILE"
    RESULT=0
    adr_run_as_user bash -c \
        'set -o pipefail; cd /app && python main.py 2>&1 | tee "$1"' \
        _ "$LOG_FILE" || RESULT=$?
    exit "$RESULT"
fi

# Long-running containers use an independent WebDAV tick.
export ADR_WEBDAV_SCHEDULER=1

# cron does not inherit the container's environment by default. The worker
# loads application settings from the mounted /app/.env, so never copy the
# whole process environment here: that would persist credentials on disk.
{
    printf 'PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin\n'
    printf 'PYTHONUNBUFFERED=1\n'
    printf 'PYTHONDONTWRITEBYTECODE=1\n'
    if [ -n "${TZ:-}" ]; then
        printf 'TZ=%s\n' "$TZ"
    fi
} > /etc/environment
chmod 0644 /etc/environment

ZOTERO_CRON_LOG="/app/logs/zotero_\$(date +\%Y\%m\%d).log"
ZOTERO_CRON_CMD="cd /app && PYTHONPATH=/app/src /usr/local/bin/python -m modes.zotero_keyword_sync --scheduled >> $ZOTERO_CRON_LOG 2>&1"

DAILY_RETRY_LOG="/app/logs/daily_retry_\$(date +\%Y\%m\%d).log"
DAILY_RETRY_CMD="cd /app && ADR_WEBDAV_SCHEDULER=1 PYTHONPATH=/app/src /usr/local/bin/python -m utils.daily_retry >> $DAILY_RETRY_LOG 2>&1"

WEBDAV_CRON_LOG="/app/logs/webdav_\$(date +\%Y\%m\%d).log"
WEBDAV_CRON_CMD="cd /app && PYTHONPATH=/app/src /usr/local/bin/python -m utils.webdav_scheduler"

NOTIFICATION_CRON_LOG="/app/logs/notifications_\$(date +\%Y\%m\%d).log"
NOTIFICATION_CRON_CMD="cd /app && PYTHONPATH=/app/src /usr/local/bin/python -m utils.notification_dispatcher >> $NOTIFICATION_CRON_LOG 2>&1"

rm -f /etc/cron.d/arxiv-daily

install_user_crontab() {
    local cron_tmp
    cron_tmp="$(mktemp /tmp/arxiv-daily-cron.XXXXXX)"
    cat > "$cron_tmp"
    chmod 0644 "$cron_tmp"
    crontab -u "$ADR_APP_USER" "$cron_tmp"
    rm -f "$cron_tmp"
}

if [ "$MODE" = "manual" ]; then
    # Manual workers still retry tasks, deliver WebDAV uploads, and dispatch notifications.
    # Weekly Zotero sync checks the saved opt-in before queuing any work.
    {
        echo "* * * * * $DAILY_RETRY_CMD"
        echo "* * * * * $NOTIFICATION_CRON_CMD"
        echo "* * * * * $WEBDAV_CRON_CMD --after-report-only >> $WEBDAV_CRON_LOG 2>&1"
        printf '%s\n' "$LOG_RETENTION_CRON_LINE"
        echo "0 1 * * 1 $ZOTERO_CRON_CMD"
    } | install_user_crontab
    echo "Manual mode: daily scheduling disabled; optional weekly Zotero sync available."
else
    # ==================== Cron Mode ====================

    # Read the same JSON5 configuration as the WebUI, as the mapped user.
    # Use the default only if the daily run time has not been set.
    CRON_SCHEDULE=$(adr_run_as_user env PYTHONPATH=/app/src /usr/local/bin/python - <<'PYEOF'
from contextlib import redirect_stdout
import re
import sys

# Configuration imports may emit diagnostics on a fresh installation. Keep
# stdout reserved for the cron expression captured by the entrypoint.
with redirect_stdout(sys.stderr):
    from utils.config_io import ConfigMigrationError, read_config_json

    try:
        config = read_config_json()
    except (ConfigMigrationError, OSError, ValueError):
        raise SystemExit("ERROR: Cannot read runtime/config.json. Check the file and restart the Worker.") from None

daily = config.get("daily_research") or {}
value = daily.get("run_time", "12:00")
if not isinstance(value, str) or not re.fullmatch(r"\d{1,2}:\d{2}", value.strip()):
    raise SystemExit("ERROR: daily_research.run_time must use HH:MM.")
hour, minute = (int(part) for part in value.strip().split(":"))
if not (0 <= hour <= 23 and 0 <= minute <= 59):
    raise SystemExit("ERROR: daily_research.run_time must be between 00:00 and 23:59.")
print(f"{minute} {hour} * * *")
PYEOF
    )

    # Create the cron job
    CRON_LOG="/app/logs/cron_\$(date +\%Y\%m\%d_\%H\%M\%S).log"
    CRON_CMD="cd /app && ADR_WEBDAV_SCHEDULER=1 /usr/local/bin/python main.py >> $CRON_LOG 2>&1"
    # 关键词标准化/趋势报告：每天 0 点静默执行，与日报主流程解耦。
    KEYWORD_CRON_LOG="/app/logs/keyword_\$(date +\%Y\%m\%d).log"
    KEYWORD_CRON_CMD="cd /app && PYTHONPATH=/app/src /usr/local/bin/python -m modes.keyword_maintenance >> $KEYWORD_CRON_LOG 2>&1"
    UPDATE_CRON_LOG="/app/logs/update_\$(date +\%Y\%m\%d).log"
    UPDATE_CRON_CMD="cd /app && PYTHONPATH=/app/src /usr/local/bin/python -m utils.updater >> $UPDATE_CRON_LOG 2>&1"
    {
        echo "$CRON_SCHEDULE $CRON_CMD"
        echo "* * * * * $DAILY_RETRY_CMD"
        # Deliver scheduled uploads and the after-report queue independently of daily research.
        echo "* * * * * $WEBDAV_CRON_CMD >> $WEBDAV_CRON_LOG 2>&1"
        echo "* * * * * $NOTIFICATION_CRON_CMD"
        printf '%s\n' "$LOG_RETENTION_CRON_LINE"
        echo "0 0 * * * $KEYWORD_CRON_CMD"
        echo "0 1 * * 1 $ZOTERO_CRON_CMD"
        # Independent from daily research: update availability remains observable
        # when the research task is disabled, queued, or otherwise not run.
        echo "17 9 * * * $UPDATE_CRON_CMD"
    } | install_user_crontab

    echo "Cron job installed:"
    crontab -u "$ADR_APP_USER" -l
fi

run_startup_research() {
    local result=0
    local startup_log="/app/logs/startup_$(date +%Y%m%d_%H%M%S).log"
    echo "Running initial execution..."
    adr_run_as_user bash -c \
        'set -o pipefail; cd /app && python main.py 2>&1 | tee "$1"' \
        _ "$startup_log" || result=$?
    case "$result" in
        0) echo "Initial execution complete." ;;
        69) echo "Initial execution deferred. The Worker will check for a scheduled retry." ;;
        *) echo "Initial execution failed (exit=$result). The Worker remains available." ;;
    esac
}

# ==================== WebUI Trigger File Watcher ====================
# The WebUI (in a separate, thin container) puts validated
# JSON requests in this shared queue.  Do not delete requests on startup: they
# are durable user actions and must survive a worker restart.
TRIGGER_DIR="/app/data/run/webui_triggers"
PID_FILE="/app/data/run/webui_triggered.pid"
adr_run_as_user mkdir -p "$TRIGGER_DIR/status"
WATCHER_HEARTBEAT="$TRIGGER_DIR/.watcher-heartbeat"
WORKER_RESTART_GATE="/app/data/run/.worker-restart.gate"
adr_run_as_user touch "$WATCHER_HEARTBEAT" "$WORKER_RESTART_GATE"

has_queued_trigger() {
    local request_path
    # Leave malformed requests visible to the Python selector so it can
    # record a durable rejected status instead of silently ignoring them.
    for request_path in "$TRIGGER_DIR"/*.json; do
        [ -f "$request_path" ] && return 0
    done
    return 1
}

# Status receipts and archived restart markers are bounded operational audit
# data. Run a startup pass so stale files are cleaned even when no new WebUI
# request is submitted for a while.
webui_trigger \
    --maintain-trigger-files --data-dir /app/data \
    || echo "[trigger-watcher] Trigger-file maintenance failed; will retry on the next startup/request"

# The matching shared flock is held throughout each active task and database
# restore. Keep the exclusive descriptor open until PID 1 exits, so new work
# cannot start between checking the gate and shutting down the container.
restart_worker_if_idle() (
    local marker="$1" archive suffix
    [ -f "$WORKER_RESTART_GATE" ] || return 1
    exec 9<>"$WORKER_RESTART_GATE" || return 1
    flock --exclusive --nonblock --conflict-exit-code 75 9 || return "$?"

    archive="$marker.done-$(date +%Y%m%dT%H%M%S%N)"
    suffix=2
    while [ -e "$archive" ]; do
        archive="$marker.done-$(date +%Y%m%dT%H%M%S%N)-$suffix"
        suffix=$((suffix + 1))
    done
    adr_run_as_user mv "$marker" "$archive" 2>/dev/null || return 1
    webui_trigger --maintain-trigger-files --data-dir /app/data \
        || echo "[trigger-watcher] Trigger-file maintenance failed after restart request"
    echo "[trigger-watcher] WebUI restart request: restarting container..."
    kill -TERM 1 || return 1
    while true; do sleep 1; done
)

trigger_watcher() {
    echo "[trigger-watcher] Started. Polling $TRIGGER_DIR every 5s..."
    local restart_marker="$TRIGGER_DIR/restart_worker.request"
    local restart_status restart_waiting=false
    local heartbeat_failed=false
    while true; do
        if ! adr_run_as_user touch "$WATCHER_HEARTBEAT" 2>/dev/null; then
            if [ "$heartbeat_failed" = false ]; then
                echo "[trigger-watcher] Could not write the queue heartbeat. Retrying in 5s."
                heartbeat_failed=true
            fi
            sleep 5
            continue
        fi
        if [ "$heartbeat_failed" = true ]; then
            echo "[trigger-watcher] Queue heartbeat restored. Resuming task dispatch."
            heartbeat_failed=false
        fi
        if [ -e "$restart_marker" ]; then
            restart_status=0
            restart_worker_if_idle "$restart_marker" || restart_status=$?
            if [ "$restart_status" -eq 75 ]; then
                if [ "$restart_waiting" = false ]; then
                    echo "[trigger-watcher] Worker restart queued until active tasks finish."
                    restart_waiting=true
                fi
            else
                echo "[trigger-watcher] Worker restart could not start; will retry the queued request."
            fi
            sleep 5
            continue
        fi
        restart_waiting=false
        # Starting the Python selector has a meaningful import cost. A shell
        # glob avoids it while the queue is empty, preserving the existing
        # five-second maximum dispatch latency without changing selection or
        # history-maintenance scheduling semantics.
        if has_queued_trigger; then
            # Normal research requests may pass queued history maintenance. The
            # selector also applies the saved idle/time-window policy before a
            # history request is claimed, so it never blocks this watcher merely
            # by being the lexicographically first JSON file.
            REQUEST_FILE=""
            REQUEST_FILE=$(webui_trigger \
                --next-eligible-request --data-dir /app/data) || \
                echo "[trigger-watcher] Eligible-request selection failed; will retry"
            if [ -n "$REQUEST_FILE" ]; then
                CLAIMED_FILE="${REQUEST_FILE%.json}.running"
                # Atomic claim prevents a future watcher implementation or a manual
                # operator invocation from executing the same request twice.
                if adr_run_as_user mv "$REQUEST_FILE" "$CLAIMED_FILE" 2>/dev/null; then
                    LOG_FILE="/app/logs/manual_$(date +%Y%m%d_%H%M%S).log"
                    echo "[trigger-watcher] Claimed request: $CLAIMED_FILE"
                    # Run synchronously to preserve FIFO ordering and avoid two
                    # resource-heavy WebUI requests competing in one worker.
                    # ``set -e`` applies to this shell too.  Keep a rejected or
                    # failed manual request from terminating the watcher loop (and
                    # therefore the otherwise healthy cron container).
                    RESULT=0
                    # Open the log after dropping privileges, otherwise the
                    # outer root shell creates a root-owned file on the mount.
                    adr_run_as_user bash -c \
                        'PYTHONPATH=/app/src exec /usr/local/bin/python -m utils.webui_trigger "$1" --pid-file "$2" >> "$3" 2>&1' \
                        _ "$CLAIMED_FILE" "$PID_FILE" "$LOG_FILE" || RESULT=$?
                    echo "[trigger-watcher] Request finished with exit=$RESULT"
                fi
            fi
        fi
        sleep 5
    done
}

# Both worker modes process pending uploads. Cron mode also installs the daily,
# maintenance, scheduled WebDAV, and update jobs.
if [ "$MODE" = "cron" ] || [ "$MODE" = "manual" ]; then
    echo "Starting cron daemon..."
    cron
fi

# Keep container alive
echo "Container is running. Waiting for worker requests..."
if [ "$MODE" = "cron" ]; then
    echo "Schedule: $CRON_SCHEDULE"
fi
echo ""

# Keep the container alive by tailing the system log.
# The tail runs as a child (not exec'd): as PID 1, bash in its own PID
# namespace drops every signal it has no handler for — including SIGKILL —
# so the restart path works by installing a TERM handler that terminates
# the tail and lets this script (PID 1) exit normally. The same handler
# also gives `docker stop` a clean, fast shutdown.
adr_run_as_user touch /app/logs/system.log
tail -f /app/logs/system.log &
TAIL_PID=$!
trap 'kill -TERM "$TAIL_PID" 2>/dev/null' TERM INT
# A queued marker may be handled immediately, so install the signal handler
# before starting the watcher.
if [ "$RUN_ON_STARTUP" = "true" ]; then
    run_startup_research &
fi
trigger_watcher &
wait "$TAIL_PID" || true
