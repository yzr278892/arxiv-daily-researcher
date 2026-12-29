"""Real keyword prompts through the wizard save path, using isolated files."""

from copy import deepcopy
from io import StringIO
import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from rich.console import Console

from utils import config_io, setup_wizard


WEIGHTED = {
    "weight": 1.0,
    "keywords": ["Preserved", "Removed"],
    "entries": [{"keyword": "Preserved", "weight": 2.5}, {"keyword": "Removed", "weight": 0.25}],
}


@pytest.fixture
def keyword_wizard(tmp_path, monkeypatch):
    config_path, env_path = tmp_path / "config.json", tmp_path / ".env"
    env_path.write_text("MINERU_API_KEY=fixture-unused-parser-key\n", encoding="utf-8")
    for module in (config_io, setup_wizard):
        monkeypatch.setattr(module, "DEFAULT_ENV_PATH", env_path)
        monkeypatch.setattr(module, "DEFAULT_CONFIG_PATH", config_path)
    monkeypatch.setattr(config_io, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(config_io, "ENV_EXAMPLE_PATH", tmp_path / "absent-template")
    monkeypatch.setattr(config_io, "ensure_runtime_config_path", lambda *args: config_path)
    monkeypatch.setattr(config_io, "DEFAULT_ENV_BACKUP_DIR", tmp_path / "backups")
    output = StringIO()
    monkeypatch.setattr(setup_wizard, "console", Console(file=output, force_terminal=False, color_system=None, width=160))

    for name in ("section_llm", "section_data_sources", "section_scoring"):
        monkeypatch.setattr(setup_wizard, name, Mock(return_value={}))
    for name in ("section_notifications", "section_advanced"):
        monkeypatch.setattr(setup_wizard, name, Mock(return_value=({}, {})))
    monkeypatch.setattr(setup_wizard, "validate_llm_connection", Mock(side_effect=AssertionError("network was not expected")))

    responses = {}
    observed = []
    original_section = setup_wizard.section_keywords

    def section(config):
        result = original_section(config)
        observed.append(deepcopy(result))
        return result

    def text(prompt, **kwargs):
        return SimpleNamespace(ask=lambda: responses.get(prompt, kwargs.get("default", "")))

    def confirm(prompt, **kwargs):
        assert prompt in {"Enable keyword extraction from reference PDFs?", "Write configuration files?"}
        return SimpleNamespace(ask=lambda: kwargs.get("default", True))

    monkeypatch.setattr(setup_wizard, "section_keywords", section)
    monkeypatch.setattr(setup_wizard.questionary, "text", text)
    monkeypatch.setattr(setup_wizard.questionary, "confirm", confirm)

    def seed(primary):
        config = {
            "daily_research": {"max_papers_per_run": 5},
            "target_domains": {"domains": ["hep-th"]},
            "keywords": {
                "primary_keywords": deepcopy(primary),
                "negative_keywords": {"entries": [{"keyword": "unrelated", "weight": 0.4}]},
                "research_context": "fixture research context",
                "enable_reference_extraction": True,
            },
        }
        config_path.write_text(json.dumps(config), encoding="utf-8")

    return SimpleNamespace(
        config_path=config_path, env_path=env_path, seed=seed,
        responses=responses, observed=observed, output=output,
    )


@pytest.mark.parametrize(("primary", "keywords", "weight", "expected"), [
    (WEIGHTED, "Preserved, Removed", "1.0",
     [{"keyword": "Preserved", "weight": 2.5}, {"keyword": "Removed", "weight": 0.25}]),
    (WEIGHTED, "preserved, Added", "1.0",
     [{"keyword": "preserved", "weight": 2.5}, {"keyword": "Added", "weight": 1.0}]),
    (WEIGHTED, "Preserved, Added", "0.5",
     [{"keyword": "Preserved", "weight": 0.5}, {"keyword": "Added", "weight": 0.5}]),
    (WEIGHTED, "Preserved, Added", "0",
     [{"keyword": "Preserved", "weight": 0.0}, {"keyword": "Added", "weight": 0.0}]),
    ({"weight": 2.0, "keywords": ["Legacy", "Dropped"]}, "Legacy, New", "2.0",
     [{"keyword": "Legacy", "weight": 2.0}, {"keyword": "New", "weight": 2.0}]),
    ({}, "First", "1.0", [{"keyword": "First", "weight": 1.0}]),
    (WEIGHTED, "", "1.0", []),
    (WEIGHTED, " , , ", "1.0", []),
    ({"weight": 1.0, "keywords": ["stale legacy name"], "entries": []}, "", "1.0", []),
], ids=[
    "keep-individual-weights", "add-remove-and-case-change", "change-global-weight",
    "explicit-zero-weight", "legacy-without-entries", "new-keywords", "clear-keywords",
    "only-separators", "empty-entries-remain-authoritative",
])
def test_real_keyword_section_saves_authoritative_entries(keyword_wizard, primary, keywords, weight, expected):
    keyword_wizard.seed(primary)
    keyword_wizard.responses.update({
        "Primary keywords (comma-separated):": keywords,
        "Primary keyword weight:": weight,
    })

    setup_wizard.main()

    assert len(keyword_wizard.observed) == 1
    assert keyword_wizard.observed[0]["primary_keyword_entries"] == expected
    stored = config_io.read_config_json(keyword_wizard.config_path)
    assert stored["keywords"]["primary_keywords"] == {
        "weight": float(weight), "keywords": [row["keyword"] for row in expected], "entries": expected,
    }
    flat = config_io.flatten_config_dict(stored)
    assert flat["primary_keyword_entries"] == expected
    assert flat["primary_keywords"] == [row["keyword"] for row in expected]
    assert flat["negative_keyword_entries"] == [{"keyword": "unrelated", "weight": 0.4}]
    assert flat["research_context"] == "fixture research context"
    assert flat["enable_reference_extraction"] is True
    assert flat["daily_max_papers_per_run"] == 5
    assert flat["domains"] == ["hep-th"]
    assert config_io.read_env(keyword_wizard.env_path) == {"MINERU_API_KEY": "fixture-unused-parser-key"}
    assert "Configuration complete!" in keyword_wizard.output.getvalue()


def test_cancelled_keyword_prompt_keeps_both_files_unchanged(keyword_wizard):
    keyword_wizard.seed(WEIGHTED)
    keyword_wizard.responses["Primary keywords (comma-separated):"] = None
    before = keyword_wizard.config_path.read_bytes(), keyword_wizard.env_path.read_bytes()
    with pytest.raises(SystemExit) as stopped:
        setup_wizard.main()
    assert stopped.value.code == 1
    assert (keyword_wizard.config_path.read_bytes(), keyword_wizard.env_path.read_bytes()) == before
    assert keyword_wizard.observed == []
