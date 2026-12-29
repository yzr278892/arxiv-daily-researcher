"""Collector routing is a credentials setting, exercised through real ASGI."""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from starlette.testclient import TestClient

import config as config_module
from config import Settings
from modern_webui import app as webapp, auth, backend
from utils import arxiv_client, arxiv_collector, config_io
from test_account_transactions import account_files, original_hash, sign_in


TOKEN = "fixture-collector-token-0123456789abcdef"


def test_webui_roundtrips_and_validates_arxiv_contact_for_worker(account_files):
    contact = "synthetic+arxiv@example.invalid"
    with TestClient(webapp.app) as client:
        sign_in(client)
        assert client.get("/api/settings").json()["config"]["arxiv_contact_email"] == ""

        saved = client.put("/api/settings", json={"config": {"arxiv_contact_email": f" {contact} "}})
        assert saved.status_code == 200
        assert saved.json()["config"]["arxiv_contact_email"] == contact
        assert config_io.read_config_json(backend.DEFAULT_CONFIG_PATH)["data_sources"]["arxiv"]["contact_email"] == contact
        runtime = Settings(_env_file=None)
        runtime.load_from_search_config(backend.DEFAULT_CONFIG_PATH)
        assert runtime.ARXIV_CONTACT_EMAIL == contact

        before = backend.DEFAULT_CONFIG_PATH.read_bytes()
        invalid = client.put("/api/settings", json={"config": {"arxiv_contact_email": f"{contact}\r\nextra"}})
        assert invalid.status_code == 400
        assert contact not in invalid.text
        assert backend.DEFAULT_CONFIG_PATH.read_bytes() == before

        assert client.put("/api/settings", json={"config": {"arxiv_contact_email": ""}}).status_code == 200
        assert client.get("/api/settings").json()["config"]["arxiv_contact_email"] == ""


def test_settings_validate_remote_route_and_require_its_token():
    with pytest.raises(ValueError):
        Settings(_env_file=None, ARXIV_COLLECTOR_URL="https://collector.example.com", ARXIV_COLLECTOR_TOKEN="")
    with pytest.raises(ValueError):
        Settings(_env_file=None, ARXIV_COLLECTOR_URL="http://public.example.com", ARXIV_COLLECTOR_TOKEN=TOKEN)
    settings = Settings(_env_file=None, ARXIV_COLLECTOR_URL="https://collector.example.com/", ARXIV_COLLECTOR_TOKEN=TOKEN)
    assert settings.ARXIV_COLLECTOR_URL.rstrip("/") == "https://collector.example.com"


def test_collector_settings_roundtrip_redacts_and_preserves_token(account_files):
    with TestClient(webapp.app) as client:
        sign_in(client)
        response = client.put("/api/settings", json={"env": {
            "ARXIV_COLLECTOR_URL": "https://collector.example.com", "ARXIV_COLLECTOR_TOKEN": TOKEN,
        }})
        assert response.status_code == 200, response.text
        assert TOKEN not in response.text
        assert response.json()["secrets"]["ARXIV_COLLECTOR_TOKEN"] is True
        assert response.json()["env"]["ARXIV_COLLECTOR_URL"] == "https://collector.example.com"
        response = client.put("/api/settings", json={"env": {"ARXIV_COLLECTOR_TOKEN": ""}})
        assert response.status_code == 200
    assert config_io.read_env(account_files.env_path)["ARXIV_COLLECTOR_TOKEN"] == TOKEN


def test_invalid_collector_save_rolls_back_both_files(account_files):
    before_env = account_files.env_path.read_bytes()
    before_config = backend.DEFAULT_CONFIG_PATH.read_bytes()
    with TestClient(webapp.app) as client:
        sign_in(client)
        response = client.put("/api/settings", json={"env": {
            "ARXIV_COLLECTOR_URL": "https://collector.example.com", "ARXIV_COLLECTOR_TOKEN": "short",
        }, "config": {"daily_max_papers_per_run": 3}})
        assert response.status_code == 400, response.text
    assert account_files.env_path.read_bytes() == before_env
    assert backend.DEFAULT_CONFIG_PATH.read_bytes() == before_config


def test_collector_switch_retains_credentials_and_overrides_startup_environment(account_files, monkeypatch):
    monkeypatch.setenv("ARXIV_COLLECTOR_ENABLED", "true")
    collector_url = "https://collector.example.com"
    with TestClient(webapp.app) as client:
        sign_in(client)
        response = client.put("/api/settings", json={"env": {
            "ARXIV_COLLECTOR_ENABLED": True, "ARXIV_COLLECTOR_URL": collector_url, "ARXIV_COLLECTOR_TOKEN": TOKEN,
        }})
        assert response.status_code == 200, response.text
        assert backend.public_settings()["env"]["ARXIV_COLLECTOR_ENABLED"] == "true"

        response = client.put("/api/settings", json={"env": {"ARXIV_COLLECTOR_ENABLED": False}})
        assert response.status_code == 200, response.text
        snapshot = response.json()
        assert snapshot["env"]["ARXIV_COLLECTOR_ENABLED"] == "false"
        assert snapshot["env"]["ARXIV_COLLECTOR_URL"] == collector_url
        assert snapshot["secrets"]["ARXIV_COLLECTOR_TOKEN"] is True
        assert TOKEN not in response.text
        disabled = Settings(_env_file=account_files.env_path)
        assert disabled.ARXIV_COLLECTOR_ENABLED is False
        assert (disabled.ARXIV_COLLECTOR_URL, disabled.ARXIV_COLLECTOR_TOKEN) == (collector_url, TOKEN)

        response = client.put("/api/settings", json={"env": {"ARXIV_COLLECTOR_ENABLED": True}})
        assert response.status_code == 200, response.text

    enabled = Settings(_env_file=account_files.env_path)
    assert enabled.ARXIV_COLLECTOR_ENABLED is True
    assert (enabled.ARXIV_COLLECTOR_URL, enabled.ARXIV_COLLECTOR_TOKEN) == (collector_url, TOKEN)


def test_collector_cannot_enable_an_incomplete_connection(account_files):
    # A stale address without a token must not block switching to local collection.
    collector_url = "https://collector.example.com"
    with TestClient(webapp.app) as client:
        sign_in(client)
        response = client.put("/api/settings", json={"env": {"ARXIV_COLLECTOR_ENABLED": True}})
        assert response.status_code == 400
        response = client.put("/api/settings", json={"env": {
            "ARXIV_COLLECTOR_ENABLED": False, "ARXIV_COLLECTOR_URL": collector_url,
        }})
        assert response.status_code == 200, response.text
        before_env = account_files.env_path.read_bytes()
        response = client.put("/api/settings", json={"env": {"ARXIV_COLLECTOR_ENABLED": True}})
        assert response.status_code == 400
        assert account_files.env_path.read_bytes() == before_env

    disabled = Settings(_env_file=account_files.env_path)
    assert disabled.ARXIV_COLLECTOR_ENABLED is False
    assert disabled.ARXIV_COLLECTOR_URL == collector_url


def test_webui_keeps_process_only_collector_credentials_out_of_dotenv(account_files, monkeypatch):
    monkeypatch.setenv("ARXIV_COLLECTOR_ENABLED", "true")
    monkeypatch.setenv("ARXIV_COLLECTOR_URL", "https://collector.example.com")
    monkeypatch.setenv("ARXIV_COLLECTOR_TOKEN", TOKEN)
    with TestClient(webapp.app) as client:
        sign_in(client)
        response = client.get("/api/settings")
        assert response.json()["env"]["ARXIV_COLLECTOR_ENABLED"] == "true"
        assert response.json()["env"]["ARXIV_COLLECTOR_URL"] == "https://collector.example.com"
        assert response.json()["secrets"]["ARXIV_COLLECTOR_TOKEN"] is True
        assert TOKEN not in response.text
        response = client.put("/api/settings", json={"env": {"ARXIV_COLLECTOR_ENABLED": False}})
        assert response.status_code == 200, response.text
    saved = config_io.read_env(account_files.env_path)
    assert saved["ARXIV_COLLECTOR_ENABLED"] == "false"
    assert "ARXIV_COLLECTOR_URL" not in saved
    assert "ARXIV_COLLECTOR_TOKEN" not in saved


@pytest.mark.parametrize("collector_url", ["", "https://collector.example.com"])
@pytest.mark.parametrize("token", [
    '"' + "synthetic-invalid-" * 3,
    "${COLLECTOR_TEST_EXPANSION}" + "synthetic-invalid-" * 3,
    "synthetic-invalid-" * 3 + "#",
    "synthetic-invalid-" * 3 + "\\",
])
def test_dotenv_sensitive_tokens_are_rejected_before_either_file_changes(
    account_files, monkeypatch, collector_url, token,
):
    monkeypatch.setenv("COLLECTOR_TEST_EXPANSION", "expanded")
    before_env = account_files.env_path.read_bytes()
    before_config = backend.DEFAULT_CONFIG_PATH.read_bytes()
    with TestClient(webapp.app) as client:
        sign_in(client)
        response = client.put("/api/settings", json={"env": {
            "ARXIV_COLLECTOR_URL": collector_url, "ARXIV_COLLECTOR_TOKEN": token,
        }, "config": {"daily_max_papers_per_run": 3}})
    assert response.status_code == 400, response.text
    assert token not in response.text
    assert account_files.env_path.read_bytes() == before_env
    assert backend.DEFAULT_CONFIG_PATH.read_bytes() == before_config


def test_accepted_bearer_token_alphabet_roundtrips_through_dotenv(account_files):
    token = "Aa0-synthetic-collector-0123456789._~+/="
    with TestClient(webapp.app) as client:
        sign_in(client)
        response = client.put("/api/settings", json={"env": {
            "ARXIV_COLLECTOR_URL": "https://collector.example.com", "ARXIV_COLLECTOR_TOKEN": token,
        }})
    assert response.status_code == 200, response.text
    assert config_io.read_env(account_files.env_path)["ARXIV_COLLECTOR_TOKEN"] == token
    assert Settings(_env_file=account_files.env_path).ARXIV_COLLECTOR_TOKEN == token


def test_invalid_local_server_token_fails_without_printing_credentials():
    token = '"' + "synthetic-private-token-" * 3
    with pytest.raises(ValueError) as caught:
        Settings(_env_file=None, ARXIV_COLLECTOR_URL="", ARXIV_COLLECTOR_TOKEN=token)
    assert token not in str(caught.value)
    assert "synthetic-private-token" not in str(caught.value)


def test_regular_config_user_cannot_redirect_a_saved_collector_token(account_files, original_hash):
    user = auth.Account("fixture_user", original_hash, role="user")
    account_files.set_accounts((account_files.owner, user))
    values = config_io.read_env(account_files.env_path)
    values.update(ARXIV_COLLECTOR_URL="https://collector.example.com", ARXIV_COLLECTOR_TOKEN=TOKEN)
    config_io.write_env(values, account_files.env_path)
    backend._invalidate_runtime_caches()
    with TestClient(webapp.app) as client:
        sign_in(client, username="fixture_user")
        response = client.put("/api/settings", json={"env": {"ARXIV_COLLECTOR_URL": "https://other.example.com"}})
        assert response.status_code == 403
        response = client.put("/api/settings", json={"env": {"ARXIV_COLLECTOR_ENABLED": False}})
        assert response.status_code == 403
    assert config_io.read_env(account_files.env_path)["ARXIV_COLLECTOR_URL"] == "https://collector.example.com"


STALE_TOKEN = "fixture-old-collector-token-0123456789abcdef"
STALE_URL = "https://old-collector.example.com"


@pytest.mark.parametrize("saved", [
    {"ARXIV_COLLECTOR_URL": "https://saved-collector.example.com", "ARXIV_COLLECTOR_TOKEN": TOKEN},
    {"ARXIV_COLLECTOR_URL": "https://saved-collector.example.com"},
    {"ARXIV_COLLECTOR_TOKEN": TOKEN},
    {"ARXIV_COLLECTOR_URL": "", "ARXIV_COLLECTOR_TOKEN": ""},
])
def test_saved_collector_fields_override_stale_environment_only_when_present(tmp_path, monkeypatch, saved):
    """Docker's startup snapshot must not hide a later mounted-file save."""
    monkeypatch.setenv("ARXIV_COLLECTOR_URL", STALE_URL)
    monkeypatch.setenv("ARXIV_COLLECTOR_TOKEN", STALE_TOKEN)
    monkeypatch.setenv("DAILY_SCAN_WINDOW_DAYS", "19")
    monkeypatch.chdir(tmp_path)
    dotenv = tmp_path / ".env"
    dotenv.write_text("DAILY_SCAN_WINDOW_DAYS=7\n" + "".join(
        f"{key}={value}\n" for key, value in saved.items()
    ), encoding="utf-8")

    settings = Settings()

    assert settings.ARXIV_COLLECTOR_URL == saved.get("ARXIV_COLLECTOR_URL", STALE_URL)
    assert settings.ARXIV_COLLECTOR_TOKEN == saved.get("ARXIV_COLLECTOR_TOKEN", STALE_TOKEN)
    assert settings.DAILY_SCAN_WINDOW_DAYS == 19, "other fields must retain environment precedence"


@pytest.mark.parametrize("override_url", ["https://constructor-collector.example.com", ""])
def test_collector_constructor_options_stay_above_dotenv(tmp_path, monkeypatch, override_url):
    monkeypatch.setenv("ARXIV_COLLECTOR_URL", STALE_URL)
    monkeypatch.setenv("ARXIV_COLLECTOR_TOKEN", STALE_TOKEN)
    dotenv = tmp_path / "mounted.env"
    dotenv.write_text(f"ARXIV_COLLECTOR_URL=https://saved-collector.example.com\nARXIV_COLLECTOR_TOKEN={TOKEN}\n", encoding="utf-8")

    settings = Settings(
        _env_file=dotenv,
        ARXIV_COLLECTOR_URL=override_url,
        ARXIV_COLLECTOR_TOKEN=TOKEN if override_url else "",
    )

    assert settings.ARXIV_COLLECTOR_URL == override_url
    assert settings.ARXIV_COLLECTOR_TOKEN == (TOKEN if override_url else "")


def test_disabling_dotenv_keeps_collector_environment_values(tmp_path, monkeypatch):
    monkeypatch.setenv("ARXIV_COLLECTOR_URL", STALE_URL)
    monkeypatch.setenv("ARXIV_COLLECTOR_TOKEN", STALE_TOKEN)
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".env").write_text("ARXIV_COLLECTOR_URL=\nARXIV_COLLECTOR_TOKEN=\n", encoding="utf-8")

    settings = Settings(_env_file=None)

    assert settings.ARXIV_COLLECTOR_URL == STALE_URL
    assert settings.ARXIV_COLLECTOR_TOKEN == STALE_TOKEN


def test_empty_mounted_switch_restores_url_inference(tmp_path, monkeypatch):
    monkeypatch.setenv("ARXIV_COLLECTOR_ENABLED", "false")
    dotenv = tmp_path / "mounted.env"
    config_io.write_env({
        "ARXIV_COLLECTOR_ENABLED": "",
        "ARXIV_COLLECTOR_URL": "https://collector.example.com",
        "ARXIV_COLLECTOR_TOKEN": TOKEN,
    }, dotenv)
    assert config_io.read_env(dotenv)["ARXIV_COLLECTOR_ENABLED"] == ""
    settings = Settings(_env_file=dotenv)
    assert settings.ARXIV_COLLECTOR_ENABLED is None
    assert settings.ARXIV_COLLECTOR_URL == "https://collector.example.com"


@pytest.mark.parametrize("template_text", [
    None,
    "# ARXIV_COLLECTOR_URL=\n# ARXIV_COLLECTOR_TOKEN=\n# UNRELATED_EMPTY=\n",
    "ARXIV_COLLECTOR_URL=\nARXIV_COLLECTOR_TOKEN=\nUNRELATED_EMPTY=\n",
    "# Unrelated template\n",
])
def test_write_env_keeps_explicit_collector_clears(tmp_path, monkeypatch, template_text):
    template, dotenv = tmp_path / "template", tmp_path / ".env"
    if template_text is not None:
        template.write_text(template_text, encoding="utf-8")
    monkeypatch.setattr(config_io, "ENV_EXAMPLE_PATH", template)

    config_io.write_env({
        "ARXIV_COLLECTOR_URL": "", "ARXIV_COLLECTOR_TOKEN": "", "UNRELATED_EMPTY": "",
    }, dotenv)

    assert config_io.read_env(dotenv) == {"ARXIV_COLLECTOR_URL": "", "ARXIV_COLLECTOR_TOKEN": ""}
    assert "ARXIV_COLLECTOR_URL=" in dotenv.read_text().splitlines()
    assert "ARXIV_COLLECTOR_TOKEN=" in dotenv.read_text().splitlines()


@pytest.mark.parametrize("initial_url", ["", STALE_URL])
def test_webui_save_and_clear_change_the_next_task_despite_startup_environment(
    account_files, monkeypatch, initial_url,
):
    monkeypatch.setenv("ARXIV_COLLECTOR_URL", initial_url)
    monkeypatch.setenv("ARXIV_COLLECTOR_TOKEN", STALE_TOKEN)
    with TestClient(webapp.app) as client:
        sign_in(client)
        response = client.put("/api/settings", json={"env": {
            "ARXIV_COLLECTOR_URL": "https://saved-collector.example.com", "ARXIV_COLLECTOR_TOKEN": TOKEN,
        }})
        assert response.status_code == 200, response.text
        next_task = Settings(_env_file=account_files.env_path)
        assert next_task.ARXIV_COLLECTOR_URL == "https://saved-collector.example.com"
        assert next_task.ARXIV_COLLECTOR_TOKEN == TOKEN

        response = client.put("/api/settings", json={
            "env": {"ARXIV_COLLECTOR_URL": ""}, "clear_env": ["ARXIV_COLLECTOR_TOKEN"],
        })
        assert response.status_code == 200, response.text

    saved = config_io.read_env(account_files.env_path)
    assert saved["ARXIV_COLLECTOR_URL"] == saved["ARXIV_COLLECTOR_TOKEN"] == ""
    next_task = Settings(_env_file=account_files.env_path)
    assert next_task.ARXIV_COLLECTOR_URL == next_task.ARXIV_COLLECTOR_TOKEN == ""


@pytest.mark.parametrize("saved_token", [TOKEN, ""])
def test_collector_server_uses_resolved_settings_token(monkeypatch, saved_token):
    monkeypatch.setenv("ARXIV_COLLECTOR_TOKEN", STALE_TOKEN)
    resolved = Settings(_env_file=None, ARXIV_COLLECTOR_URL="", ARXIV_COLLECTOR_TOKEN=saved_token)
    monkeypatch.setattr(config_module, "settings", resolved)
    transport = SimpleNamespace(get=Mock(), close=Mock())
    server = SimpleNamespace(serve_forever=Mock(side_effect=KeyboardInterrupt), server_close=Mock())
    transport_factory, server_factory = Mock(return_value=transport), Mock(return_value=server)
    monkeypatch.setattr(arxiv_client, "create_local_transport", transport_factory)
    monkeypatch.setattr(arxiv_collector, "make_collector_server", server_factory)

    result = arxiv_collector.main([])

    if saved_token:
        assert result == 0
        assert server_factory.call_args.args[1] == saved_token
        server.server_close.assert_called_once()
        transport.close.assert_called_once()
    else:
        assert result == 2, "a cleared server token must not fall back to the startup environment"
        transport_factory.assert_not_called()
        server_factory.assert_not_called()
