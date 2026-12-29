"""Setup main paths with synthetic files and no interactive or network calls."""

from copy import deepcopy
from io import StringIO
import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from rich.console import Console

from utils import config_io, setup_wizard
from utils.llm_providers import normalize_llm_workspace, provider_secret_key


DYNAMIC_SECRET = "dynamic-secret-must-stay-hidden"


def saved_workspace():
    return {
        "version": 1,
        "api_providers": [
            {"id": "alpha", "name": "Fixture provider", "base_url": "https://provider.example.test/v1", "models": ["Exact-A", "Exact-B"]},
        ],
        "subscription_models": {},
        "roles": {
            "cheap": {"auth_mode": "api_key", "provider_id": "alpha", "model": "Exact-A"},
            "smart": {"auth_mode": "api_key", "provider_id": "alpha", "model": "Exact-B"},
        },
    }


@pytest.fixture
def wizard_files(tmp_path, monkeypatch):
    config_path, env_path = tmp_path / "config.json", tmp_path / ".env"
    values = {
        provider_secret_key("alpha"): DYNAMIC_SECRET,
        provider_secret_key("cleared"): "",
        "CHEAP_LLM__API_KEY": "fixture-legacy-cheap",
        "CHEAP_LLM__BASE_URL": "https://provider.example.test/v1",
        "CHEAP_LLM__MODEL_NAME": "Exact-A",
        "CHEAP_LLM__TEMPERATURE": "0.65",
        "CHEAP_LLM__PARAMETER_MODE": "reasoning",
        "CHEAP_LLM__REASONING_EFFORT": "high",
        "CHEAP_LLM__AUTH_MODE": "api_key",
        "CHEAP_LLM__PROVIDER_ID": "alpha",
        "SMART_LLM__API_KEY": "fixture-legacy-smart",
        "SMART_LLM__BASE_URL": "https://provider.example.test/v1",
        "SMART_LLM__MODEL_NAME": "Exact-B",
        "SMART_LLM__TEMPERATURE": "0.25",
        "SMART_LLM__PARAMETER_MODE": "temperature",
        "SMART_LLM__REASONING_EFFORT": "low",
        "SMART_LLM__AUTH_MODE": "api_key",
        "SMART_LLM__PROVIDER_ID": "alpha",
    }
    env_path.write_text("".join(f"{key}={value}\n" for key, value in values.items()), encoding="utf-8")
    for module in (config_io, setup_wizard):
        monkeypatch.setattr(module, "DEFAULT_ENV_PATH", env_path)
        monkeypatch.setattr(module, "DEFAULT_CONFIG_PATH", config_path)
    monkeypatch.setattr(config_io, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(config_io, "ENV_EXAMPLE_PATH", tmp_path / "absent-template")
    monkeypatch.setattr(config_io, "DEFAULT_ENV_BACKUP_DIR", tmp_path / "backups")
    monkeypatch.setattr(config_io, "ensure_runtime_config_path", lambda *args: config_path)

    output = StringIO()
    monkeypatch.setattr(setup_wizard, "console", Console(file=output, force_terminal=False, color_system=None, width=160))
    llm = Mock(return_value={})
    sections = {
        "section_data_sources": Mock(return_value={"enabled_sources": ["arxiv"], "domains": ["hep-th"], "_env": {"OPENALEX_API_KEY": "fixture-source-key"}}),
        "section_keywords": Mock(return_value={
            "primary_keywords": ["synthetic research"], "primary_keyword_weight": 1.0,
            "primary_keyword_entries": [{"keyword": "synthetic research", "weight": 1.0}],
        }),
        "section_scoring": Mock(return_value={
            "score_strategy": "core_relevance_v2", "score_strategy_explicit": True,
            "core_relevance_threshold": 6.5,
        }),
        "section_notifications": Mock(return_value=({"SMTP_HOST": "smtp.example.test"}, {"notifications_enabled": True, "notify_email_enabled": True})),
        "section_advanced": Mock(return_value=({}, {"log_keep_days": 14, "pdf_parser_mode": "pymupdf"})),
    }
    monkeypatch.setattr(setup_wizard, "section_llm", llm)
    for name, section in sections.items():
        monkeypatch.setattr(setup_wizard, name, section)

    def confirm(prompt, **kwargs):
        assert prompt == "Write configuration files?"
        return SimpleNamespace(ask=lambda: True)

    monkeypatch.setattr(setup_wizard.questionary, "confirm", confirm)
    monkeypatch.setattr(setup_wizard, "validate_llm_connection", Mock(side_effect=AssertionError("network probe was not expected")))
    yield SimpleNamespace(
        config_path=config_path, env_path=env_path, values=values,
        output=output, llm=llm, sections=sections,
    )


@pytest.mark.parametrize("workspace", [saved_workspace(), normalize_llm_workspace({})], ids=["configured", "empty"])
def test_workspace_main_skips_old_llm_prompts_preserves_keys_and_saves_other_sections(wizard_files, workspace):
    original_workspace = deepcopy(workspace)
    wizard_files.config_path.write_text(json.dumps({
        "llm_workspace": workspace, "daily_research": {"max_papers_per_run": 5},
    }), encoding="utf-8")

    setup_wizard.main()

    wizard_files.llm.assert_not_called()
    stored_env = config_io.read_env(wizard_files.env_path)
    for key, value in wizard_files.values.items():
        assert stored_env[key] == value
    stored = config_io.read_config_json(wizard_files.config_path)
    assert stored["llm_workspace"] == original_workspace
    flat = config_io.flatten_config_dict(stored)
    assert flat["domains"] == ["hep-th"]
    assert flat["primary_keywords"] == ["synthetic research"]
    assert flat["core_relevance_threshold"] == 6.5
    assert flat["notifications_enabled"] is True and flat["notify_email_enabled"] is True
    assert flat["log_keep_days"] == 14 and flat["pdf_parser_mode"] == "pymupdf"
    assert flat["daily_max_papers_per_run"] == 5
    assert stored_env["OPENALEX_API_KEY"] == "fixture-source-key"
    assert stored_env["SMTP_HOST"] == "smtp.example.test"
    for section in wizard_files.sections.values():
        section.assert_called_once()
    output = wizard_files.output.getvalue()
    assert "Configuration → API" in output and "model parameters" in output
    assert DYNAMIC_SECRET not in output and DYNAMIC_SECRET[:8] not in output
    assert provider_secret_key("alpha") not in output
    assert "Configuration complete!" in output


@pytest.mark.parametrize("explicit_none", [False, True], ids=["missing", "none"])
def test_legacy_main_keeps_existing_llm_editing_flow(wizard_files, explicit_none):
    document = {"daily_research": {"max_papers_per_run": 5}}
    if explicit_none:
        document["llm_workspace"] = None
    wizard_files.config_path.write_text(json.dumps(document), encoding="utf-8")
    wizard_files.llm.return_value = {"CHEAP_LLM__MODEL_NAME": "new-legacy-model", "CHEAP_LLM__API_KEY": "fixture-new-legacy-key"}

    setup_wizard.main()

    wizard_files.llm.assert_called_once_with(wizard_files.values)
    stored_env = config_io.read_env(wizard_files.env_path)
    assert stored_env["CHEAP_LLM__MODEL_NAME"] == "new-legacy-model"
    assert stored_env["CHEAP_LLM__API_KEY"] == "fixture-new-legacy-key"
    assert stored_env[provider_secret_key("alpha")] == DYNAMIC_SECRET
    assert config_io.read_config_json(wizard_files.config_path).get("llm_workspace") is None
    assert "Configuration → API" not in wizard_files.output.getvalue()
    assert DYNAMIC_SECRET not in wizard_files.output.getvalue()
    for section in wizard_files.sections.values():
        section.assert_called_once()


def test_summary_omits_dynamic_provider_credentials(wizard_files):
    setup_wizard.show_summary({
        provider_secret_key("alpha"): DYNAMIC_SECRET,
        provider_secret_key("cleared"): "",
        "SMTP_HOST": "smtp.example.test",
    }, {})
    output = wizard_files.output.getvalue()
    assert DYNAMIC_SECRET not in output and DYNAMIC_SECRET[:8] not in output
    assert provider_secret_key("alpha") not in output
    assert provider_secret_key("cleared") not in output
    assert "smtp.example.test" in output
