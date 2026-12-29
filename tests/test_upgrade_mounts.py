"""Guard against carrying legacy code mounts into a 5.0 deployment."""

import json
from pathlib import Path
import subprocess
import sys


SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "check_upgrade_mounts.py"


def check(services):
    return subprocess.run(
        [sys.executable, str(SCRIPT)],
        input=json.dumps({"services": services}),
        capture_output=True,
        text=True,
        timeout=10,
    )


def test_keeps_configuration_and_data_mounts():
    result = check({
        "arxiv-daily-researcher": {
            "volumes": [{"target": path} for path in ("/app/data", "/app/logs", "/app/runtime", "/app/.env")],
        },
        "proxy": {"volumes": [{"target": "/app"}]},
    })
    assert result.returncode == 0, result.stderr


def test_finds_legacy_worker_and_collector_mounts_without_echoing_sources():
    source = "private-synthetic-filename"
    result = check({
        "arxiv-daily-researcher": {
            "volumes": [
                {"target": "/app/src/utils/history_report_patch.py", "source": source},
                {"target": "/app/sitecustomize.py", "source": source},
            ],
        },
        "config-panel": {"volumes": [{"target": "/app/src/utils"}]},
        "renamed-collector": {
            "image": "ghcr.io/example/arxiv-daily-researcher:5.0",
            "volumes": [{"target": "/usr/local/lib/python3.12/site-packages/sitecustomize.py"}],
        },
    })
    assert result.returncode == 1
    assert result.stderr.count("Remove the legacy code mount") == 4
    assert source not in result.stdout + result.stderr


def test_requires_resolved_compose_services():
    assert check({}).returncode == 2
