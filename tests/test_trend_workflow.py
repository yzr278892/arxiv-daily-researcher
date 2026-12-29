"""Run the Actions launcher against a pipeline stub with no network access."""

import json
import os
from pathlib import Path
import re
import subprocess
import sys
from textwrap import dedent

import pytest


WORKFLOW = Path(__file__).resolve().parents[1] / ".github/workflows/trend-research.yml"


@pytest.mark.parametrize("notifications_enabled", [False, True])
def test_trend_workflow_preserves_defaults_and_configured_secrets(tmp_path, notifications_enabled):
    workflow = WORKFLOW.read_text(encoding="utf-8")
    run_blocks = re.findall(r"(?m)^        run: \|\n((?:          [^\n]*\n|\n)+)", workflow)
    assert all("${{ secrets." not in block for block in run_blocks)
    step = workflow.split("      - name: Run trend research\n", 1)[1].split("      - name:", 1)[0]
    script = dedent(step.split("<< 'PYEOF'\n", 1)[1].split("          PYEOF\n", 1)[0])
    expressions = re.findall(r"(?m)^          ([A-Z_]+): \$\{\{ (inputs|secrets)\.([A-Za-z_]+) \}\}$", step)
    secrets = {
        "CHEAP_LLM_API_KEY": "example-model-key",
        "SMART_LLM_API_KEY": "fixture's # literal value",
        "SMART_LLM_BASE_URL": "https://model.example/v1",
        "SMART_LLM_MODEL_NAME": "example-model",
        "SMART_LLM_TEMPERATURE": "0.2",
    }
    if notifications_enabled:
        secrets.update(ENABLE_NOTIFICATIONS="true", SMTP_PORT="2525")
    contexts = {
        "inputs": {
            "keywords": '"tensor network" 量子纠缠',
            "date_from": "2026-01-01",
            "date_to": "2026-01-02",
            "categories": "quant-ph cs.AI",
            "sort_order": "descending",
            "max_results": "5",
        },
        "secrets": secrets,
    }
    names = (
        "CHEAP_LLM__API_KEY", "CHEAP_LLM__BASE_URL", "CHEAP_LLM__MODEL_NAME",
        "CHEAP_LLM__TEMPERATURE", "SMART_LLM__API_KEY", "SMART_LLM__BASE_URL",
        "SMART_LLM__MODEL_NAME", "SMART_LLM__TEMPERATURE", "ENABLE_NOTIFICATIONS", "SMTP_PORT",
    )
    (tmp_path / "main.py").write_text(
        "import json, os, sys\n"
        "from pathlib import Path\n"
        f"values = {{name: os.environ.get(name) for name in {names!r}}}\n"
        "print(json.dumps((sys.argv[1:], values, Path('.env').exists())))\n",
        encoding="utf-8",
    )
    env = os.environ.copy()
    env.update({key: contexts[context].get(name, "") for key, context, name in expressions})
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUNBUFFERED"] = "1"
    completed = subprocess.run(
        [sys.executable, "-c", script], cwd=tmp_path, env=env, capture_output=True,
        text=True, encoding="utf-8", timeout=10,
    )

    assert completed.returncode == 0, completed.stderr
    arguments, values, has_dotenv = json.loads(completed.stdout.splitlines()[-1])
    assert arguments == [
        "--mode", "trend_research", "--keywords", "tensor network", "量子纠缠",
        "--date-from", "2026-01-01", "--date-to", "2026-01-02", "--categories",
        "quant-ph", "cs.AI", "--sort-order", "descending", "--max-results", "5",
    ]
    assert values == {
        "CHEAP_LLM__API_KEY": secrets["CHEAP_LLM_API_KEY"],
        "CHEAP_LLM__BASE_URL": None,
        "CHEAP_LLM__MODEL_NAME": None,
        "CHEAP_LLM__TEMPERATURE": None,
        "SMART_LLM__API_KEY": secrets["SMART_LLM_API_KEY"],
        "SMART_LLM__BASE_URL": secrets["SMART_LLM_BASE_URL"],
        "SMART_LLM__MODEL_NAME": secrets["SMART_LLM_MODEL_NAME"],
        "SMART_LLM__TEMPERATURE": secrets["SMART_LLM_TEMPERATURE"],
        "ENABLE_NOTIFICATIONS": secrets.get("ENABLE_NOTIFICATIONS"),
        "SMTP_PORT": secrets.get("SMTP_PORT"),
    }
    assert not has_dotenv
