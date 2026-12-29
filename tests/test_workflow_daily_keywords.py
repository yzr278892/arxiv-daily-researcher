"""Validate the real Actions launcher with a network-free pipeline stub."""

import json
import os
from pathlib import Path
import re
import subprocess
import sys
from textwrap import dedent

import pytest


WORKFLOW = Path(__file__).resolve().parents[1] / ".github/workflows/daily-run.yml"


@pytest.fixture
def launch_pipeline(tmp_path):
    workflow = WORKFLOW.read_text(encoding="utf-8")
    step = workflow.split("      - name: Run research pipeline\n", 1)[1].split("      - name:", 1)[0]
    script = dedent(step.split("<<'PYEOF'\n", 1)[1].split("          PYEOF\n", 1)[0])
    expressions = re.findall(r"(?m)^          ([A-Z_]+): \$\{\{ (inputs|vars|secrets)\.([A-Za-z_]+) \}\}$", step)

    (tmp_path / "main.py").write_text(
        "import json, os\n"
        "print(json.dumps({name: os.environ.get(name) for name in (\n"
        "    'PRIMARY_KEYWORDS', 'CHEAP_LLM__API_KEY', 'CHEAP_LLM__TEMPERATURE',\n"
        "    'SMART_LLM__TEMPERATURE', 'ENABLE_NOTIFICATIONS', 'SMTP_PORT',\n"
        ")}))\n",
        encoding="utf-8",
    )

    def launch(manual="", repository="", secrets=None):
        contexts = {
            "inputs": {"keywords": manual},
            "vars": {"DAILY_RESEARCH_KEYWORDS": repository},
            "secrets": secrets or {},
        }
        env = os.environ.copy()
        env.pop("PRIMARY_KEYWORDS", None)
        env.update({key: contexts[context].get(name, "") for key, context, name in expressions})
        env["PYTHONIOENCODING"] = "utf-8"
        return subprocess.run(
            [sys.executable, "-c", script], cwd=tmp_path, env=env,
            capture_output=True, text=True, encoding="utf-8", timeout=10,
        )

    return launch


def test_manual_keyword_phrases_override_repository_defaults(launch_pipeline):
    completed = launch_pipeline('"reduction map" 量子纠缠', "repository-default")
    assert completed.returncode == 0, completed.stderr
    assert json.loads(json.loads(completed.stdout)["PRIMARY_KEYWORDS"]) == ["reduction map", "量子纠缠"]


def test_repository_keywords_and_optional_settings_on_clean_checkout(launch_pipeline):
    completed = launch_pipeline(
        " ", '"tensor network" entanglement',
        {"CHEAP_LLM_API_KEY": "synthetic-fixture", "SMART_LLM_TEMPERATURE": "0.2"},
    )
    assert completed.returncode == 0, completed.stderr
    output = json.loads(completed.stdout)
    assert json.loads(output.pop("PRIMARY_KEYWORDS")) == ["tensor network", "entanglement"]
    assert output == {
        "CHEAP_LLM__API_KEY": "synthetic-fixture",
        "CHEAP_LLM__TEMPERATURE": None,
        "SMART_LLM__TEMPERATURE": "0.2",
        "ENABLE_NOTIFICATIONS": None,
        "SMTP_PORT": None,
    }


@pytest.mark.parametrize("manual", ["", '"unclosed', '""', "quantum Quantum", '"line\nbreak"'])
def test_invalid_keywords_stop_before_pipeline(launch_pipeline, manual):
    completed = launch_pipeline(manual)
    assert completed.returncode == 1
    assert not completed.stdout
    assert "keywords" in completed.stderr or "日报关键词" in completed.stderr


def test_preserves_custom_runtime_config_as_keyword_source(launch_pipeline, tmp_path):
    config = tmp_path / "runtime" / "config.json"
    config.parent.mkdir()
    config.write_text("{}", encoding="utf-8")
    completed = launch_pipeline()
    assert completed.returncode == 0, completed.stderr
    assert json.loads(completed.stdout)["PRIMARY_KEYWORDS"] is None
