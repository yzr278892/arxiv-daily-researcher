#!/usr/bin/env bash
set -euo pipefail

# Exercise the optional collector's real entrypoint without the operator's
# Compose services, mounted data, credentials, or any upstream network access.
if [ "$#" -ne 1 ]; then
  echo "Usage: $0 WORKER_IMAGE" >&2
  exit 2
fi
smoke_uid="$(id -u)"
smoke_gid="$(id -g)"
if [ "$smoke_uid" -eq 0 ] || [ "$smoke_gid" -eq 0 ]; then
  echo "Run collector smoke as the non-root owner of the disposable mounts." >&2
  exit 2
fi
smoke_root="$(mktemp -d /tmp/adr-collector-smoke-XXXXXX)"
collector_name="adr-smoke-collector-${smoke_root##*-}"
cleanup() {
  docker rm -f "$collector_name" >/dev/null 2>&1 || true
  # The only recursive removal is the exact directory returned by mktemp.
  case "$smoke_root" in
    /tmp/adr-collector-smoke-??????) rm -r -- "$smoke_root" ;;
    *) echo "Refusing unexpected collector smoke cleanup path." >&2 ;;
  esac
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

mkdir -p "$smoke_root/data" "$smoke_root/configs/templates/reports" "$smoke_root/runtime"
printf '{}\n' > "$smoke_root/runtime/config.json"
smoke_token='synthetic-collector-smoke-0123456789abcdef'
printf '%s\n' \
  'ARXIV_COLLECTOR_URL=' \
  "ARXIV_COLLECTOR_TOKEN=$smoke_token" \
  'UNRELATED_LLM_SECRET=must-not-enter-collector-environ' > "$smoke_root/.env"
chmod 0600 "$smoke_root/.env"

# Read-only config/runtime/env match the actual Compose collector profile.
# The image's Worker healthcheck is replaced with the collector's health URL.
docker run -d --network none --name "$collector_name" \
  -e PUID="$smoke_uid" -e PGID="$smoke_gid" \
  --mount "type=bind,src=$smoke_root/data,dst=/app/data" \
  --mount "type=bind,src=$smoke_root/configs,dst=/app/configs,readonly" \
  --mount "type=bind,src=$smoke_root/runtime,dst=/app/runtime,readonly" \
  --mount "type=bind,src=$smoke_root/.env,dst=/app/.env,readonly" \
  --health-cmd "python -c \"import urllib.request; assert urllib.request.urlopen('http://127.0.0.1:8731/health',timeout=5).status == 200\"" \
  --health-interval 1s --health-timeout 5s --health-retries 3 --health-start-period 1s \
  --entrypoint /arxiv-collector-entrypoint.sh "$1" \
  --host 127.0.0.1 --port 8731 >/dev/null

ready=false
for _attempt in $(seq 1 30); do
  if [ "$(docker inspect --format '{{.State.Health.Status}}' "$collector_name")" = healthy ]; then
    ready=true
    break
  fi
  if [ "$(docker inspect --format '{{.State.Running}}' "$collector_name")" != true ]; then
    break
  fi
  sleep 1
done
if [ "$ready" != true ]; then
  docker logs --tail=80 "$collector_name" >&2 || true
  echo "Collector entrypoint did not become healthy." >&2
  exit 1
fi

docker exec --user adr -i "$collector_name" python - "$smoke_uid" "$smoke_gid" "$smoke_token" <<'PY'
import json
import os
from pathlib import Path
import sys
import urllib.error
import urllib.request

owner = (int(sys.argv[1]), int(sys.argv[2]))
token = sys.argv[3]
assert 'UNRELATED_LLM_SECRET' not in os.environ, 'Collector container leaked .env into process environ'
assert 'ARXIV_COLLECTOR_TOKEN' not in os.environ, 'Collector token should be read from mounted .env, not process environ'
base = 'http://127.0.0.1:8731'
with urllib.request.urlopen(base + '/health', timeout=5) as response:
    assert response.status == 200

def rejected(payload, headers, expected_status):
    request = urllib.request.Request(
        base + '/v1/arxiv/query', data=json.dumps(payload).encode(),
        headers={'Content-Type': 'application/json', **headers}, method='POST',
    )
    try:
        urllib.request.urlopen(request, timeout=5)
    except urllib.error.HTTPError as exc:
        assert exc.code == expected_status, (exc.code, expected_status)
    else:
        raise AssertionError('Invalid collector request was accepted')

# Both requests are rejected before any upstream budget/cache access. The
# second proves valid authentication can reach the bounded query validator.
rejected({'url': 'https://export.arxiv.org/api/query?search_query=cat%3Aquant-ph'}, {}, 401)
rejected({'url': 'https://example.invalid/query'},
         {'Authorization': 'Bearer ' + token}, 400)
for name in ['request_state.sqlite3', 'query_cache.sqlite']:
    assert not (Path('/app/data/arxiv') / name).exists(), 'Unexpected upstream state'
assert not Path('/app/data/run/.arxiv_request.gate').exists()

process = Path('/proc/1/status').read_text()
for field, expected in [('Uid:', owner[0]), ('Gid:', owner[1])]:
    ids = next(line for line in process.splitlines() if line.startswith(field)).split()[1:]
    assert ids == [str(expected)] * 4, 'Collector process uses the wrong runtime identity'
assert b'utils.arxiv_collector' in Path('/proc/1/cmdline').read_bytes()
for path in [Path('/app/data'), *Path('/app/data').rglob('*')]:
    details = path.stat()
    assert (details.st_uid, details.st_gid) == owner, 'Collector wrote data with the wrong owner'
print('Collector health, authentication, query rejection, zero upstream state and mapped ownership passed.')
PY

test "$(docker inspect --format '{{.RestartCount}}' "$collector_name")" = 0
test "$(docker inspect --format '{{.HostConfig.NetworkMode}}' "$collector_name")" = none
echo "Collector image entrypoint smoke passed."
