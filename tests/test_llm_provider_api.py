"""Offline HTTP contracts for provider settings, probes and model catalogs.

All files, account registrations, keys and HTTP responses are synthetic.
"""

from copy import deepcopy
import json
from types import SimpleNamespace
from unittest.mock import Mock

import httpx
import openai
import pytest
from starlette.testclient import TestClient

from modern_webui import app as webapp, auth, backend
from utils import config_io, llm_model_catalog, subscription_siwc
from utils.llm_parameters import clear_parameter_cache
from utils.llm_providers import provider_secret_key


KEY_A = "fixture-provider-token-alpha"
KEY_B = "fixture-provider-token-beta"
LEGACY_KEY = "fixture-legacy-role-token"
ACCOUNT_A = "fixture_registration_a"
ACCOUNT_B = "fixture_registration_b"
PASSWORD = "fixture-password-for-api-tests"


def api_workspace():
    return {
        "version": 1,
        "api_providers": [
            {"id": "alpha", "name": "Provider A", "base_url": "https://provider-a.test/gateway/v1", "models": ["Exact-A", " A/alias "]},
            {"id": "beta", "name": "Provider B", "base_url": "https://provider-b.test/custom/v1", "models": ["Exact-B"]},
        ],
        "subscription_models": {},
        "roles": {
            "cheap": {"auth_mode": "api_key", "provider_id": "alpha", "model": "Exact-A"},
            "smart": {"auth_mode": "api_key", "provider_id": "beta", "model": "Exact-B"},
        },
    }


def subscription_workspace(*, bind_role=True):
    workspace = api_workspace()
    workspace["subscription_models"] = {ACCOUNT_A: ["Subscription-A"], ACCOUNT_B: ["Subscription-B"]}
    if bind_role:
        workspace["roles"]["smart"] = {"auth_mode": "subscription", "provider_id": "", "model": "Subscription-A"}
    return workspace


@pytest.fixture(scope="module")
def account_registry():
    password_hash = auth.hash_password(PASSWORD)
    return auth.serialize_accounts((
        auth.Account("fixture_owner", password_hash, is_owner=True),
        auth.Account("fixture_delegate", password_hash, role="user"),
        auth.Account("fixture_advanced", password_hash, role="advanced"),
    ))


@pytest.fixture
def api_files(tmp_path, monkeypatch):
    config_path, env_path = tmp_path / "config.json", tmp_path / ".env"

    def write_document(document):
        config_path.write_text(json.dumps(document, ensure_ascii=False), encoding="utf-8")
        backend._invalidate_runtime_caches()

    def write_workspace(workspace):
        write_document({"daily_research": {"max_papers_per_run": 5}, "llm_workspace": workspace})

    def write_environment(values):
        env_path.write_text("".join(f"{key}={value}\n" for key, value in values.items()), encoding="utf-8")

    def update_environment(updates):
        write_environment({**config_io.read_env(env_path), **updates})

    def file_bytes():
        return config_path.read_bytes(), env_path.read_bytes()

    def disk_snapshot():
        return {str(path.relative_to(tmp_path)): (path.read_bytes(), path.stat().st_mtime_ns)
                for path in tmp_path.rglob("*") if path.is_file()}

    for module in (config_io, backend, webapp):
        for name, value in (("DEFAULT_CONFIG_PATH", config_path), ("DEFAULT_ENV_PATH", env_path)):
            if hasattr(module, name):
                monkeypatch.setattr(module, name, value)
    monkeypatch.setattr(config_io, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(config_io, "ENV_EXAMPLE_PATH", tmp_path / "absent-template")
    monkeypatch.setattr(config_io, "DEFAULT_ENV_BACKUP_DIR", tmp_path / "backups")
    monkeypatch.setattr(config_io, "ensure_runtime_config_path", lambda *args: config_path)
    monkeypatch.setattr(backend, "ensure_runtime_config_path", lambda: config_path)
    monkeypatch.setattr(backend, "DEFAULT_DATA_DIR", tmp_path / "data")
    monkeypatch.setattr(backend, "persistence_info", lambda *args: {"exists": False, "size_bytes": 0})
    monkeypatch.setattr(backend.updater, "_get_local_version", lambda: "fixture")
    monkeypatch.setattr(webapp, "read_env", lambda: config_io.read_env(env_path))
    registrations = {
        "active": {"client_id": ACCOUNT_A, "connected": True, "authorized": True},
        "accounts": [
            {"client_id": ACCOUNT_A, "connected": True, "authorized": True},
            {"client_id": ACCOUNT_B, "connected": True, "authorized": True},
        ],
    }
    monkeypatch.setattr(backend, "subscription_public_status", lambda: deepcopy(registrations))
    monkeypatch.setattr("utils.subscription_state.selected_account", lambda *args: pytest.fail("unexpected account file access"))
    write_workspace(api_workspace())
    write_environment({
        "WEBUI_AUTH_ENABLED": "false",
        provider_secret_key("alpha"): KEY_A,
        provider_secret_key("beta"): KEY_B,
        "CHEAP_LLM__API_KEY": LEGACY_KEY,
        "SMART_LLM__API_KEY": LEGACY_KEY,
        "CHEAP_LLM__MODEL_NAME": "legacy-cheap",
        "SMART_LLM__MODEL_NAME": "legacy-smart",
        "CHEAP_LLM__BASE_URL": "https://legacy.test/v1",
        "SMART_LLM__BASE_URL": "https://legacy.test/v1",
        "MINERU_API_KEY": "fixture-unrelated-secret",
    })
    # Initialize the empty coordination file before checking for settings writes.
    with config_io.settings_snapshot_lock(config_path, env_path=env_path):
        pass
    backend._invalidate_runtime_caches()
    clear_parameter_cache()
    yield SimpleNamespace(
        root=tmp_path, config_path=config_path, env_path=env_path,
        write_document=write_document, write_workspace=write_workspace,
        write_environment=write_environment, update_environment=update_environment,
        file_bytes=file_bytes, disk_snapshot=disk_snapshot, registrations=registrations,
    )
    backend._invalidate_runtime_caches()
    clear_parameter_cache()


@pytest.fixture
def client(api_files):
    with TestClient(webapp.app) as client:
        yield client


def sign_in(client, api_files, account_registry, actor="owner"):
    api_files.update_environment({"WEBUI_AUTH_ENABLED": "true", "WEBUI_ACCOUNTS": account_registry})
    if actor == "anonymous":
        return
    response = client.post("/api/auth/login", json={"username": f"fixture_{actor}", "password": PASSWORD})
    assert response.status_code == 200, response.text


def mock_catalog(monkeypatch, *, status=200, body=None):
    requests, options = [], []
    original_client = httpx.Client

    def respond(request):
        requests.append(request)
        return httpx.Response(status, json=body if body is not None else {"data": [{"id": "catalog/Exact-alias"}]})

    def factory(**kwargs):
        options.append(dict(kwargs))
        # Check proxy choice without letting it bypass the local transport.
        kwargs.pop("proxy", None)
        return original_client(**kwargs, transport=httpx.MockTransport(respond))

    monkeypatch.setattr(llm_model_catalog.httpx, "Client", factory)
    return requests, options


def mock_inference(monkeypatch, *, status=200, failure=""):
    requests, clients = [], []
    original_openai = openai.OpenAI

    def respond(request):
        requests.append(request)
        if status != 200:
            return httpx.Response(status, json={"error": {"message": failure, "code": "invalid_api_key"}})
        return httpx.Response(200, json={"id": "fixture-response", "model": "Exact-A", "choices": [
            {"message": {"role": "assistant", "content": "OK"}}
        ]})

    def factory(**kwargs):
        created = original_openai(**kwargs, http_client=httpx.Client(transport=httpx.MockTransport(respond), trust_env=False))
        clients.append(created)
        return created

    monkeypatch.setattr(openai, "OpenAI", factory)
    return requests, clients


def test_public_settings_migrates_legacy_in_memory_without_credentials_or_writes(api_files, client):
    api_files.write_document({"daily_research": {"max_papers_per_run": 5}})
    before = api_files.disk_snapshot()
    response = client.get("/api/settings")
    assert response.status_code == 200
    payload = response.json()
    workspace = payload["config"]["llm_workspace"]
    assert [provider["id"] for provider in workspace["api_providers"]] == ["legacy_cheap"]
    assert workspace["api_providers"][0]["models"] == ["legacy-cheap", "legacy-smart"]
    assert payload["secrets"][provider_secret_key("legacy_cheap")] is True
    assert "CHEAP_LLM__API_KEY" not in payload["env"]
    assert all(secret not in response.text for secret in (KEY_A, KEY_B, LEGACY_KEY, "fixture-unrelated-secret"))
    assert all(isinstance(value, bool) for value in payload["secrets"].values())
    assert backend.flat_config()["llm_workspace"] is None
    assert client.get("/api/settings").json() == payload
    assert api_files.disk_snapshot() == before


def test_legacy_subscription_migration_preserves_alias_in_active_account_favorites(api_files, client):
    api_files.write_document({})
    api_files.update_environment({"CHEAP_LLM__AUTH_MODE": "subscription", "CHEAP_LLM__MODEL_NAME": '" Exact-subscription "'})
    before = api_files.disk_snapshot()
    workspace = client.get("/api/settings").json()["config"]["llm_workspace"]
    assert workspace["subscription_models"] == {ACCOUNT_A: [" Exact-subscription "]}
    assert workspace["roles"]["cheap"] == {"auth_mode": "subscription", "provider_id": "", "model": " Exact-subscription "}
    assert api_files.disk_snapshot() == before


def test_saving_migrated_provider_materializes_its_key_and_exact_models(api_files, client):
    api_files.write_document({})
    workspace = client.get("/api/settings").json()["config"]["llm_workspace"]
    response = client.put("/api/settings", json={"config": {"llm_workspace": workspace}})
    assert response.status_code == 200, response.text
    stored = config_io.read_env(api_files.env_path)
    assert stored[provider_secret_key("legacy_cheap")] == LEGACY_KEY
    assert stored["CHEAP_LLM__API_KEY"] == stored["SMART_LLM__API_KEY"] == LEGACY_KEY
    assert config_io.read_config_json(api_files.config_path)["llm_workspace"] == workspace
    assert LEGACY_KEY not in response.text and LEGACY_KEY not in api_files.config_path.read_text()


def test_switching_roles_reuses_correct_provider_secrets_and_survives_partial_save(api_files, client):
    workspace = api_workspace()
    workspace["roles"]["cheap"], workspace["roles"]["smart"] = workspace["roles"]["smart"], workspace["roles"]["cheap"]
    response = client.put("/api/settings", json={
        "config": {"llm_workspace": workspace},
        "env": {provider_secret_key("alpha"): "", provider_secret_key("beta"): ""},
    })
    assert response.status_code == 200, response.text
    stored = config_io.read_env(api_files.env_path)
    assert stored["CHEAP_LLM__API_KEY"] == KEY_B and stored["SMART_LLM__API_KEY"] == KEY_A
    assert stored["CHEAP_LLM__BASE_URL"] == workspace["api_providers"][1]["base_url"]
    assert stored["CHEAP_LLM__MODEL_NAME"] == "Exact-B" and stored["SMART_LLM__MODEL_NAME"] == "Exact-A"
    assert KEY_A not in response.text and KEY_B not in response.text
    assert client.put("/api/settings", json={"config": {"daily_max_papers_per_run": 4}}).status_code == 200
    assert backend.flat_config()["llm_workspace"] == workspace
    assert config_io.read_env(api_files.env_path)[provider_secret_key("alpha")] == KEY_A


@pytest.mark.parametrize("key_name", [
    "CHEAP_LLM__API_KEY", "SMART_LLM__API_KEY", "MINERU_API_KEY",
    "OPENALEX_API_KEY", "SEMANTIC_SCHOLAR_API_KEY", "ZOTERO_API_KEY",
    provider_secret_key("alpha"), provider_secret_key("beta"),
])
@pytest.mark.parametrize(("submitted", "expected"), [
    (" \t\r\nfixture internal token\r\n\u3000", "fixture internal token"),
    (" \t\r\n\u3000", KEY_A),
])
def test_saving_api_keys_trims_edges_and_blank_input_keeps_saved_key(api_files, client, key_name, submitted, expected):
    if key_name in {"CHEAP_LLM__API_KEY", "SMART_LLM__API_KEY"}:
        api_files.write_document({})
    api_files.update_environment({key_name: KEY_A})
    response = client.put("/api/settings", json={"env": {key_name: submitted}})
    assert response.status_code == 200, response.text
    stored = config_io.read_env(api_files.env_path)
    assert stored[key_name] == expected
    if key_name == provider_secret_key("alpha"):
        assert stored["CHEAP_LLM__API_KEY"] == expected
    if key_name == provider_secret_key("beta"):
        assert stored["SMART_LLM__API_KEY"] == expected
    assert expected not in response.text


@pytest.mark.parametrize("key_name", ["SMTP_PASSWORD", "WEBDAV_PASSWORD"])
@pytest.mark.parametrize("password", [" \tfixture password\t ", " \t "])
def test_saving_passwords_does_not_apply_api_key_whitespace_normalization(api_files, client, key_name, password):
    response = client.put("/api/settings", json={"env": {key_name: password}})
    assert response.status_code == 200, response.text
    assert config_io.read_env(api_files.env_path)[key_name] == password


def test_explicit_secret_clear_and_provider_delete_do_not_resurrect_keys(api_files, client, monkeypatch):
    key_name = provider_secret_key("alpha")
    monkeypatch.setenv(key_name, "fixture-stale-process-key")
    response = client.put("/api/settings", json={"env": {key_name: " \t\n"}, "clear_env": [key_name]})
    assert response.status_code == 200, response.text
    assert config_io.read_env(api_files.env_path)[key_name] == ""
    assert response.json()["secrets"][key_name] is False
    assert response.json()["secrets"]["CHEAP_LLM__API_KEY"] is False
    probe = Mock(return_value=(False, "fixture missing key"))
    monkeypatch.setattr(backend, "validate_llm_connection", probe)
    client.post("/api/connections/cheap_llm", json={"provider_id": "alpha", "model": "Exact-A"})
    assert probe.call_args.args[0] == ""

    workspace = api_workspace()
    workspace["api_providers"] = workspace["api_providers"][:1]
    workspace["roles"]["smart"] = {"auth_mode": "api_key", "provider_id": "", "model": ""}
    response = client.put("/api/settings", json={"config": {"llm_workspace": workspace}})
    assert response.status_code == 200, response.text
    stored = config_io.read_env(api_files.env_path)
    assert stored[provider_secret_key("beta")] == ""
    assert not stored.get("SMART_LLM__API_KEY") and not stored.get("SMART_LLM__MODEL_NAME")
    assert provider_secret_key("beta") not in response.json()["secrets"]


@pytest.mark.parametrize("payload", [
    {"env": {"LLM_PROVIDER_UNDECLARED__API_KEY": "fixture-forbidden"}},
    {"env": {"LLM_PROVIDER_ALPHA__OTHER": "fixture-forbidden"}},
    {"env": {"WEBUI_ACCOUNTS": "fixture-forbidden"}},
    {"env": {"LLM_PROVIDER_ALPHA__API_KEY": "fixture-forbidden\nOTHER=value"}},
    {"env": {"LLM_PROVIDER_ALPHA__API_KEY": "fixture-forbidden\x00"}},
    {"env": {"LLM_PROVIDER_ALPHA__API_KEY": []}},
    {"clear_env": ["LLM_PROVIDER_UNDECLARED__API_KEY"]},
    {"clear_env": "LLM_PROVIDER_ALPHA__API_KEY"},
])
def test_invalid_secret_updates_never_write_partial_settings(api_files, client, payload):
    before = api_files.file_bytes()
    response = client.put("/api/settings", json={"config": {"daily_max_papers_per_run": 4}, **payload})
    assert response.status_code == 400, response.text
    assert "fixture-forbidden" not in response.text
    assert api_files.file_bytes() == before


@pytest.mark.parametrize("invalid", [
    {"auth_mode": "api_key", "provider_id": "missing", "model": "Exact-A"},
    {"auth_mode": "api_key", "provider_id": "alpha", "model": "Exact-B"},
    {"auth_mode": "api_key", "provider_id": "", "model": "Exact-A"},
])
def test_invalid_role_binding_cannot_change_config_or_keys(api_files, client, invalid):
    workspace = api_workspace()
    workspace["roles"]["cheap"] = invalid
    before = api_files.file_bytes()
    response = client.put("/api/settings", json={
        "config": {"llm_workspace": workspace}, "env": {provider_secret_key("alpha"): "fixture-new-key"},
    })
    assert response.status_code == 400, response.text
    assert api_files.file_bytes() == before


@pytest.mark.parametrize("failed_writer", ["write_env", "write_config_json"])
def test_provider_save_rolls_back_both_files_after_writer_failure(api_files, client, monkeypatch, failed_writer):
    before = api_files.file_bytes()
    original = getattr(backend, failed_writer)

    def fail_after_write(values):
        original(values)
        raise OSError("fixture error containing " + KEY_B)

    monkeypatch.setattr(backend, failed_writer, fail_after_write)
    workspace = api_workspace()
    workspace["api_providers"][0]["name"] = "Changed name"
    response = client.put("/api/settings", json={
        "config": {"llm_workspace": workspace}, "env": {provider_secret_key("alpha"): "fixture-new-key"},
    })
    assert response.status_code == 400, response.text
    assert KEY_B not in response.text
    assert api_files.file_bytes() == before
    assert client.get("/api/settings").json()["config"]["llm_workspace"] == api_workspace()


@pytest.mark.parametrize("favorites", [{}, {ACCOUNT_B: ["Subscription-A"]}, {ACCOUNT_A: ["different-model"]}])
def test_subscription_roles_require_current_account_favorites(api_files, client, account_registry, favorites):
    sign_in(client, api_files, account_registry)
    workspace = subscription_workspace()
    workspace["subscription_models"] = favorites
    before = api_files.file_bytes()
    response = client.put("/api/settings", json={"config": {"llm_workspace": workspace}})
    assert response.status_code == 400, response.text
    assert api_files.file_bytes() == before


def test_long_registration_id_saves_and_disconnected_configuration_is_retained(api_files, client, account_registry):
    sign_in(client, api_files, account_registry)
    client_id = "registration_" + "a" * 200
    api_files.registrations["active"]["client_id"] = client_id
    workspace = subscription_workspace()
    workspace["subscription_models"] = {client_id: ["Subscription-A"]}
    response = client.put("/api/settings", json={"config": {"llm_workspace": workspace}})
    assert response.status_code == 200, response.text
    assert response.json()["config"]["llm_workspace"] == workspace
    api_files.registrations["active"] = None
    response = client.put("/api/settings", json={"config": {"daily_max_papers_per_run": 4}})
    assert response.status_code == 200, response.text
    assert response.json()["config"]["llm_workspace"] == workspace


@pytest.mark.parametrize("change", ["new_favorites", "bind_subscription", "clear_favorites", "null_workspace", "empty_workspace", "switch_back_to_api"])
def test_delegate_cannot_change_subscription_choices_through_settings(api_files, client, account_registry, change):
    current = subscription_workspace(bind_role=change == "switch_back_to_api")
    if change in {"new_favorites", "bind_subscription"}:
        current = api_workspace()
    api_files.write_workspace(current)
    proposed = deepcopy(current)
    if change == "new_favorites":
        proposed["subscription_models"] = {ACCOUNT_A: ["Subscription-A"]}
    elif change == "bind_subscription":
        proposed = subscription_workspace()
    elif change == "clear_favorites":
        proposed["subscription_models"] = {}
    elif change == "null_workspace":
        proposed = None
    elif change == "empty_workspace":
        proposed = {}
    else:
        proposed = api_workspace()
    sign_in(client, api_files, account_registry, "delegate")
    before = api_files.file_bytes()
    response = client.put("/api/settings", json={"config": {"llm_workspace": proposed}})
    assert response.status_code == 403, response.text
    assert api_files.file_bytes() == before


def test_advanced_user_can_edit_api_provider_without_changing_subscription_favorites(api_files, client, account_registry):
    workspace = subscription_workspace(bind_role=False)
    api_files.write_workspace(workspace)
    sign_in(client, api_files, account_registry, "advanced")
    workspace["api_providers"][0]["name"] = "Renamed API provider"
    response = client.put("/api/settings", json={"config": {"llm_workspace": workspace}})
    assert response.status_code == 200, response.text
    assert client.get("/api/settings").status_code == 200
    assert response.json()["config"]["llm_workspace"]["subscription_models"] == workspace["subscription_models"]


@pytest.mark.parametrize(("kind", "provider_id", "model", "key", "expected_url"), [
    ("cheap_llm", "beta", "Exact-B", KEY_B, "https://provider-b.test/custom/v1/chat/completions"),
    ("smart_llm", "alpha", " A/alias ", KEY_A, "https://provider-a.test/gateway/v1/chat/completions"),
])
def test_model_probe_uses_chosen_provider_and_exact_alias_without_saving(api_files, client, monkeypatch, kind, provider_id, model, key, expected_url):
    requests, clients = mock_inference(monkeypatch)
    before = api_files.disk_snapshot()
    response = client.post(f"/api/connections/{kind}", json={
        "auth_mode": "api_key", "provider_id": provider_id, "model": model,
        "parameter_mode": "temperature", "temperature": 0.65,
    })
    assert response.status_code == 200 and response.json()["ok"], response.text
    assert len(requests) == 1 and str(requests[0].url) == expected_url
    assert requests[0].headers["Authorization"] == "Bearer " + key
    body = json.loads(requests[0].content)
    assert body["model"] == model and body["temperature"] == 0.65
    assert clients and all(created.is_closed() for created in clients)
    assert key not in response.text and LEGACY_KEY not in response.text
    assert api_files.disk_snapshot() == before


@pytest.mark.parametrize("endpoint", [
    "/api/llm/providers/models", "/api/connections/cheap_llm", "/api/connections/smart_llm",
])
@pytest.mark.parametrize("provider_id", ["beta", "draft"])
@pytest.mark.parametrize("submitted", [" \t\r\nfixture internal token\r\n\u3000", " \t\r\n\u3000"])
def test_provider_requests_normalize_keys_before_reusing_saved_credentials(api_files, client, monkeypatch, endpoint, provider_id, submitted):
    requests, clients = mock_catalog(monkeypatch) if endpoint.endswith("/models") else mock_inference(monkeypatch)
    payload = {"provider_id": provider_id, "api_key": submitted, "model": "Exact-B"}
    if provider_id == "draft":
        payload["base_url"] = "https://draft.test/v1"
    before = api_files.disk_snapshot()
    response = client.post(endpoint, json=payload)
    assert response.status_code == 200, response.text
    expected = submitted.strip() or (KEY_B if provider_id == "beta" else "")
    if not endpoint.endswith("/models"):
        assert response.json()["ok"], response.text
        assert clients[0].api_key == expected
    assert len(requests) == 1
    if expected:
        assert requests[0].headers["Authorization"] == "Bearer " + expected
        assert expected not in response.text
    elif endpoint.endswith("/models"):
        assert "Authorization" not in requests[0].headers
    assert api_files.disk_snapshot() == before


@pytest.mark.parametrize("kind", ["cheap_llm", "smart_llm"])
@pytest.mark.parametrize("submitted", [" \t\r\nfixture internal token\r\n\u3000", " \t\r\n\u3000"])
def test_legacy_role_probe_trims_api_key_and_keeps_saved_key_for_blank_input(api_files, client, monkeypatch, kind, submitted):
    requests, _ = mock_inference(monkeypatch)
    before = api_files.disk_snapshot()
    response = client.post(f"/api/connections/{kind}", json={"api_key": submitted, "model": "Exact-legacy"})
    assert response.status_code == 200 and response.json()["ok"], response.text
    expected = submitted.strip() or LEGACY_KEY
    assert len(requests) == 1
    assert requests[0].headers["Authorization"] == "Bearer " + expected
    assert expected not in response.text
    assert api_files.disk_snapshot() == before


def test_probe_scrubs_exact_gateway_secret_from_upstream_error(api_files, client, monkeypatch):
    requests, _ = mock_inference(monkeypatch, status=401, failure="Unknown credential " + KEY_B)
    response = client.post("/api/connections/cheap_llm", json={"auth_mode": "api_key", "provider_id": "beta", "model": "Exact-B"})
    assert response.status_code == 200 and not response.json()["ok"]
    assert len(requests) == 1 and KEY_B not in response.text


@pytest.mark.parametrize("model", ["", "   ", None, {}, "bad\nmodel"])
def test_explicit_invalid_probe_model_does_not_fall_back_to_saved_role(api_files, client, monkeypatch, model):
    probe = Mock(return_value=(True, "unexpected call"))
    monkeypatch.setattr(backend, "validate_llm_connection", probe)
    response = client.post("/api/connections/cheap_llm", json={"provider_id": "beta", "model": model})
    assert response.status_code == 400
    probe.assert_not_called()


@pytest.mark.parametrize("api_key", ["invalid\nkey", "invalid\rkey", "invalid\x00key", "a" * 12001, []])
def test_invalid_draft_keys_are_rejected_before_any_request(api_files, client, monkeypatch, api_key):
    catalog = Mock()
    probe = Mock(return_value=(True, "unexpected call"))
    monkeypatch.setattr(llm_model_catalog, "fetch_model_catalog", catalog)
    monkeypatch.setattr(backend, "validate_llm_connection", probe)
    payload = {"provider_id": "draft", "base_url": "https://draft.test/v1", "api_key": api_key, "model": "Exact-draft"}
    before = api_files.disk_snapshot()
    assert client.post("/api/llm/providers/models", json=payload).status_code == 400
    assert client.post("/api/connections/cheap_llm", json=payload).status_code == 400
    catalog.assert_not_called()
    probe.assert_not_called()
    assert api_files.disk_snapshot() == before


@pytest.mark.parametrize("account_id", [None, ACCOUNT_B])
def test_subscription_probe_pins_chosen_registration_and_closes_client(api_files, client, account_registry, monkeypatch, account_id):
    sign_in(client, api_files, account_registry)
    adapter = Mock()
    adapter.return_value.subscription_provider = "openai_siwc"
    adapter.return_value.generate_chat.return_value = SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content='{"ok":true}'))]
    )
    monkeypatch.setattr(subscription_siwc, "SIWCClient", adapter)
    before = api_files.disk_snapshot()
    payload = {"auth_mode": "subscription", "model": " Subscription/Exact ", "reasoning_effort": "low"}
    if account_id:
        payload["subscription_account_id"] = account_id
    response = client.post("/api/connections/smart_llm", json=payload)
    assert response.status_code == 200 and response.json()["ok"], response.text
    assert adapter.call_args.kwargs["account_id"] == (account_id or ACCOUNT_A)
    assert adapter.return_value.generate_chat.call_args.kwargs["model"] == " Subscription/Exact "
    adapter.return_value.close.assert_called_once_with()
    assert api_files.disk_snapshot() == before


def test_unknown_subscription_account_never_falls_back_to_active_account(api_files, client, account_registry, monkeypatch):
    sign_in(client, api_files, account_registry)
    adapter = Mock()
    monkeypatch.setattr(subscription_siwc, "SIWCClient", adapter)
    response = client.post("/api/connections/smart_llm", json={
        "auth_mode": "subscription", "model": "Subscription-A", "subscription_account_id": "unknown-registration",
    })
    assert response.status_code == 200 and not response.json()["ok"]
    adapter.assert_not_called()


@pytest.mark.parametrize(("actor", "expected"), [("anonymous", 401), ("delegate", 403), ("disabled", 403)])
def test_subscription_catalog_and_probe_require_authenticated_owner(api_files, client, account_registry, monkeypatch, actor, expected):
    if actor != "disabled":
        sign_in(client, api_files, account_registry, actor)
    listing = Mock(return_value=[])
    adapter = Mock()
    monkeypatch.setattr(subscription_siwc, "list_models", listing)
    monkeypatch.setattr(subscription_siwc, "SIWCClient", adapter)
    assert client.get("/api/subscriptions/models", params={"client_id": ACCOUNT_B}).status_code == expected
    assert client.post("/api/connections/cheap_llm", json={"auth_mode": "subscription", "model": "Subscription-A"}).status_code == expected
    listing.assert_not_called()
    adapter.assert_not_called()


def test_subscription_catalog_reads_requested_registration_without_selecting_or_saving(api_files, client, account_registry, monkeypatch):
    sign_in(client, api_files, account_registry)
    listing = Mock(return_value=[{"id": "Exact/subscription-model"}])
    selecting = Mock()
    monkeypatch.setattr(subscription_siwc, "list_models", listing)
    monkeypatch.setattr(subscription_siwc, "select_account", selecting)
    before = api_files.disk_snapshot()
    response = client.get("/api/subscriptions/models", params={"client_id": ACCOUNT_B})
    assert response.status_code == 200
    assert response.json() == {"models": [{"id": "Exact/subscription-model"}], "client_id": ACCOUNT_B}
    listing.assert_called_once_with(ACCOUNT_B)
    selecting.assert_not_called()
    assert api_files.disk_snapshot() == before


@pytest.mark.parametrize(("actor", "expected"), [("anonymous", 401), ("delegate", 403), ("advanced", 200), ("owner", 200)])
def test_api_catalog_requires_session_but_keeps_api_admin_permissions(api_files, client, account_registry, monkeypatch, actor, expected):
    sign_in(client, api_files, account_registry, actor)
    requests, _ = mock_catalog(monkeypatch)
    before = api_files.disk_snapshot()
    response = client.post("/api/llm/providers/models", json={"provider_id": "beta"})
    assert response.status_code == expected, response.text
    assert len(requests) == int(expected == 200)
    if requests:
        request = requests[0]
        assert request.method == "GET" and str(request.url) == "https://provider-b.test/custom/v1/models"
        assert request.headers["Authorization"] == "Bearer " + KEY_B
        assert request.content == b""
    assert KEY_B not in response.text
    assert api_files.disk_snapshot() == before


@pytest.mark.parametrize("api_key", ["fixture-draft-token", ""])
def test_unsaved_catalog_uses_only_draft_credentials_and_does_not_add_provider(api_files, client, monkeypatch, api_key):
    requests, _ = mock_catalog(monkeypatch)
    before = api_files.disk_snapshot()
    response = client.post("/api/llm/providers/models", json={
        "provider_id": "draft", "base_url": "http://localhost:9000/v1", "api_key": api_key,
        "api_key_env": "MINERU_API_KEY",
    })
    assert response.status_code == 200, response.text
    assert len(requests) == 1 and str(requests[0].url) == "http://localhost:9000/v1/models"
    assert requests[0].headers.get("Authorization", "") == ("Bearer " + api_key if api_key else "")
    assert backend.flat_config()["llm_workspace"] == api_workspace()
    assert api_files.disk_snapshot() == before


@pytest.mark.parametrize("llm_scope", [False, True])
def test_catalog_uses_only_enabled_llm_proxy_scope(api_files, client, monkeypatch, llm_scope):
    api_files.write_document({"llm_workspace": api_workspace(), "proxy": {
        "enabled": True, "url": "http://proxy.test:8080", "scope": {"llm_api": llm_scope},
    }})
    _, options = mock_catalog(monkeypatch)
    assert client.post("/api/llm/providers/models", json={"provider_id": "alpha"}).status_code == 200
    assert options[0]["proxy"] == ("http://proxy.test:8080" if llm_scope else None)
    assert options[0]["trust_env"] is True and options[0]["follow_redirects"] is False


def test_catalog_failure_does_not_save_draft_or_echo_upstream_secrets(api_files, client, monkeypatch):
    requests, _ = mock_catalog(monkeypatch, status=401, body={"error": KEY_A + "; fixture private details"})
    before = api_files.disk_snapshot()
    response = client.post("/api/llm/providers/models", json={"provider_id": "alpha"})
    assert response.status_code == 400 and len(requests) == 1
    assert KEY_A not in response.text and "fixture private details" not in response.text
    assert api_files.disk_snapshot() == before
