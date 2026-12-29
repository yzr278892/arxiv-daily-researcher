#!/usr/bin/env bash
set -euo pipefail

# One-off image smoke: both services share disposable, empty mounts. The
# owner's running Compose volumes and credentials are never attached.
if [ "$#" -ne 2 ]; then
  echo "Usage: $0 WORKER_IMAGE WEBUI_IMAGE" >&2
  exit 2
fi
worker_name="adr-smoke-worker-$$"
webui_name="adr-smoke-webui-$$"
smoke_root="$(mktemp -d /tmp/adr-image-smoke-XXXXXX)"
smoke_uid="$(id -u)"
smoke_gid="$(id -g)"
mkdir -p "$smoke_root/data" "$smoke_root/logs" "$smoke_root/configs" "$smoke_root/runtime"
# A present empty config keeps first-install warnings out of the watcher's
# path-only selector output while leaving external services unconfigured.
printf '{}\n' > "$smoke_root/runtime/config.json"
cleanup() {
  docker rm -f "$worker_name" "$webui_name" >/dev/null 2>&1 || true
  rm -r "$smoke_root"
}
trap cleanup EXIT

touch -d '64 days ago' "$smoke_root/logs/manual_expired.log" "$smoke_root/logs/notifications_expired.log"
touch "$smoke_root/logs/notifications_recent.log"

mounts=(
  --mount "type=bind,src=$smoke_root/data,dst=/app/data"
  --mount "type=bind,src=$smoke_root/logs,dst=/app/logs"
  --mount "type=bind,src=$smoke_root/configs,dst=/app/configs"
  --mount "type=bind,src=$smoke_root/runtime,dst=/app/runtime"
)
start_worker() {
  docker run -d --network none --name "$worker_name" \
    -e PUID="$smoke_uid" -e PGID="$smoke_gid" -e MODE="$1" \
    -e RUN_ON_STARTUP=false -e SETUP_WIZARD=false "${mounts[@]}" "$2" >/dev/null
}

assert_log_retention_schedule() {
  docker exec --user adr "$worker_name" crontab -l \
    | grep -F '23 3 * * * /usr/local/bin/python /app/src/utils/task_log_retention.py /app/logs 30' >/dev/null
}

start_worker manual "$1"
docker run -d --network none --name "$webui_name" -e PUID="$smoke_uid" -e PGID="$smoke_gid" "${mounts[@]}" "$2" uvicorn src.modern_webui.app:app --host 0.0.0.0 --port 8501 >/dev/null

services_ready=false
for _attempt in $(seq 1 30); do
  if docker exec "$worker_name" python /app/src/utils/container_health.py worker >/dev/null 2>&1 \
    && docker exec "$webui_name" python /app/src/utils/container_health.py webui --url http://127.0.0.1:8501/api/health >/dev/null 2>&1; then
    services_ready=true
    break
  fi
  sleep 2
done

if [ "$services_ready" != true ]; then
  docker logs --tail=80 "$worker_name" >&2 || true
  docker logs --tail=80 "$webui_name" >&2 || true
  echo "Worker or WebUI did not become healthy." >&2
  exit 1
fi

# The watcher can be healthy even when its task modules are unreadable.
docker exec --user adr --env PYTHONPATH=/app/src "$worker_name" python -c \
  'from modes.history_maintenance import run_history_maintenance'

if ! docker exec --user adr "$worker_name" crontab -l \
    | grep -E '^\* \* \* \* \* .*python -m utils\.notification_dispatcher([[:blank:]]|$)' >/dev/null; then
  echo "Manual Worker crontab is missing the every-minute notification dispatcher." >&2
  exit 1
fi

assert_log_retention_schedule
test ! -e "$smoke_root/logs/manual_expired.log"
test ! -e "$smoke_root/logs/notifications_expired.log"
test -f "$smoke_root/logs/notifications_recent.log"

# Exercise the real watcher and its log redirection. An invalid request is
# rejected before research can start; all files belong to these empty mounts.
if ! docker exec --user adr -i "$worker_name" python - "$smoke_uid" "$smoke_gid" <<'PY'
import json
from pathlib import Path
import sys
import time

expected_owner = (int(sys.argv[1]), int(sys.argv[2]))
queue = Path('/app/data/run/webui_triggers')
request = queue / 'ownership-smoke.json'
temporary = request.with_suffix('.tmp')
temporary.write_text('{}', encoding='utf-8')
temporary.replace(request)
deadline = time.monotonic() + 30
while True:
    receipts = list((queue / 'status').glob('rejected_*.json'))
    logs = list(Path('/app/logs').glob('manual_*.log'))
    if receipts and logs and not request.exists() and not request.with_suffix('.running').exists():
        break
    if time.monotonic() >= deadline:
        raise SystemExit('Worker did not finish the isolated rejected request.')
    time.sleep(0.25)

assert len(receipts) == len(logs) == 1, 'Unexpected isolated task artifacts'
assert json.loads(receipts[0].read_text())['state'] == 'rejected'
assert '[webui-trigger] Request failed:' in logs[0].read_text()
for path in [*receipts, *logs]:
    details = path.stat()
    owner = (details.st_uid, details.st_gid)
    assert owner == expected_owner, f'Incorrect mapped ownership: {path.name}: {owner}, expected {expected_owner}'
print(f'Worker rejected-request logs and status use the mapped UID/GID: {expected_owner}.')
PY
then
  docker logs --tail=80 "$worker_name" >&2 || true
  exit 1
fi

docker exec "$worker_name" python /app/src/utils/container_health.py worker >/dev/null
test "$(docker inspect --format '{{.RestartCount}}' "$worker_name")" = 0
# Check the crontab installed in the mode used by the deployment Compose.
# Choose a time away from the current time so this check runs no research.
docker rm -f "$worker_name" >/dev/null
current_utc_hour="$(date -u +%H)"
scheduled_hour="$(( (10#$current_utc_hour + 12) % 24 ))"
printf -v scheduled_time "%02d:42" "$scheduled_hour"
cat > "$smoke_root/runtime/config.json" <<JSON5
{
  "daily_research": {
    "run_time": "$scheduled_time", // JSON5 configuration from an existing installation
  },
}
JSON5
start_worker cron "$1"

for _attempt in $(seq 1 30); do
  if docker exec "$worker_name" python /app/src/utils/container_health.py worker >/dev/null 2>&1; then
    break
  fi
  sleep 2
done

if ! docker exec "$worker_name" python /app/src/utils/container_health.py worker >/dev/null 2>&1 \
  || ! docker exec --user adr "$worker_name" crontab -l \
    | grep -F "42 $scheduled_hour * * * cd /app && ADR_WEBDAV_SCHEDULER=1 /usr/local/bin/python main.py" >/dev/null; then
  docker logs --tail=80 "$worker_name" >&2 || true
  echo "Cron Worker did not install the daily run time from JSON5." >&2
  exit 1
fi

assert_log_retention_schedule
echo "Worker, WebUI, task log retention and JSON5 cron entrypoint smoke passed."
