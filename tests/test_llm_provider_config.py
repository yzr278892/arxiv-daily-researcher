"""Provider configuration contracts using only synthetic files and credentials."""

from copy import deepcopy
import hashlib
import json
import os

import pytest

from config import ConfigurationLoadError, LLMConfig, Settings
from utils import config_io
from utils.llm_endpoint_capabilities import normalize_base_url
from utils.llm_model_identity import freeze_model_config, model_cache_identity
from utils.llm_providers import (
    is_provider_secret_key,
    migrate_legacy_workspace,
    normalize_llm_workspace,
    normalize_provider_base_url,
    provider_secret_key,
    resolve_workspace_roles,
)


@pytest.fixture(autouse=True)
def isolated_model_environment(monkeypatch):
    for key in list(os.environ):
        if key.startswith(("CHEAP_LLM", "SMART_LLM", "LLM_PROVIDER_")):
            monkeypatch.delenv(key)


def workspace():
    return {
        "version": 1,
        "api_providers": [
            {"id": "alpha", "name": "Provider A", "base_url": "https://provider.test/v1", "models": ["Exact-A", " alias/A "]},
            {"id": "beta", "name": "Provider B", "base_url": "http://localhost:9000/v1", "models": ["Exact-B"]},
        ],
        "subscription_models": {"synthetic_account": ["Subscription-A"]},
        "roles": {
            "cheap": {"auth_mode": "api_key", "provider_id": "alpha", "model": "Exact-A"},
            "smart": {"auth_mode": "api_key", "provider_id": "beta", "model": "Exact-B"},
        },
    }


def load_document(settings, tmp_path, document):
    path = tmp_path / "config.json"
    path.write_text(json.dumps(document, ensure_ascii=False), encoding="utf-8")
    return settings.load_from_search_config(path)


def test_flat_and_file_round_trip_preserves_aliases_without_credentials(tmp_path):
    raw = workspace()
    raw["api_providers"][0]["models"] += ["Exact-A", "exact-a", "模型:大小写/别名"]
    raw["roles"]["cheap"]["model"] = " alias/A "
    config = config_io.build_config_dict(llm_workspace=raw)
    path = tmp_path / "config.json"
    config_io.write_config_json(config, path)
    restored = config_io.read_config_json(path)
    flat = config_io.flatten_config_dict(restored)
    assert config_io.build_config_dict(**flat)["llm_workspace"] == restored["llm_workspace"]
    assert restored["llm_workspace"]["api_providers"][0]["models"] == [
        "Exact-A", " alias/A ", "exact-a", "模型:大小写/别名"
    ]
    assert flat["llm_workspace"]["roles"]["cheap"]["model"] == " alias/A "
    resolved = resolve_workspace_roles(flat["llm_workspace"], {provider_secret_key("alpha"): "synthetic-private"})
    assert resolved["cheap"]["api_key"] == "synthetic-private"
    serialized = path.read_text(encoding="utf-8")
    assert "synthetic-private" not in serialized and "API_KEY" not in serialized
    flat["llm_workspace"]["api_providers"][0]["models"].clear()
    assert restored["llm_workspace"]["api_providers"][0]["models"]


@pytest.mark.parametrize("document", [{}, {"llm_workspace": None}])
def test_missing_workspace_preserves_legacy_settings(tmp_path, document):
    model = LLMConfig(api_key="synthetic-legacy", model_name="legacy-exact", temperature=0.6)
    settings = Settings(_env_file=None, PROJECT_ROOT=tmp_path, CHEAP_LLM=model, SMART_LLM=model)
    before = settings.model_dump()
    load_document(settings, tmp_path, document)
    assert settings.model_dump() == before
    assert config_io.flatten_config_dict(document)["llm_workspace"] is None
    assert "llm_workspace" not in config_io.build_config_dict(llm_workspace=None)


def test_legacy_role_resolution_uses_runtime_defaults_and_explicit_empty_values():
    roles = resolve_workspace_roles(None, {"CHEAP_LLM__MODEL_NAME": "", "SMART_LLM__MODEL_NAME": "Exact-Old"})
    assert roles["cheap"]["model_name"] == ""
    assert roles["smart"]["model_name"] == "Exact-Old"
    defaults = resolve_workspace_roles(None, {})
    for role in defaults.values():
        assert role == {
            "auth_mode": "api_key", "provider_id": "", "model_name": "gpt-4o",
            "base_url": "https://api.openai.com/v1", "api_key": "sk-dummy",
        }


@pytest.mark.parametrize("env", [
    {},
    {"CHEAP_LLM__API_KEY": ""},
    {"CHEAP_LLM__API_KEY": "sk-dummy"},
    {"CHEAP_LLM__BASE_URL": "http://localhost:9000/v1"},
    {"CHEAP_LLM__API_KEY": "", "CHEAP_LLM__MODEL_NAME": ""},
])
def test_empty_legacy_setup_does_not_invent_provider(env):
    migrated, secrets = migrate_legacy_workspace(env)
    assert migrated == normalize_llm_workspace({})
    assert secrets == {}


def test_migration_shares_matching_provider_and_preserves_both_models():
    env = {
        "CHEAP_LLM__API_KEY": "synthetic-shared", "SMART_LLM__API_KEY": "synthetic-shared",
        "CHEAP_LLM__BASE_URL": "https://PROVIDER.test/v1/", "SMART_LLM__BASE_URL": "https://provider.test/v1",
        "CHEAP_LLM__MODEL_NAME": " Exact-cheap ", "SMART_LLM__MODEL_NAME": "Exact-smart",
    }
    before = deepcopy(env)
    migrated, secrets = migrate_legacy_workspace(env)
    assert env == before
    assert len(migrated["api_providers"]) == 1
    assert migrated["api_providers"][0]["models"] == [" Exact-cheap ", "Exact-smart"]
    assert migrated["roles"]["cheap"]["provider_id"] == migrated["roles"]["smart"]["provider_id"] == "legacy_cheap"
    assert secrets == {"LLM_PROVIDER_LEGACY_CHEAP__API_KEY": "synthetic-shared"}
    assert "synthetic-shared" not in json.dumps(migrated)


@pytest.mark.parametrize("changed", [
    {"SMART_LLM__API_KEY": "synthetic-other"},
    {"SMART_LLM__BASE_URL": "https://other.test/v1"},
])
def test_migration_keeps_different_accounts_or_endpoints_separate(changed):
    env = {"CHEAP_LLM__API_KEY": "synthetic-shared", "SMART_LLM__API_KEY": "synthetic-shared", **changed}
    migrated, secrets = migrate_legacy_workspace(env)
    assert [provider["id"] for provider in migrated["api_providers"]] == ["legacy_cheap", "legacy_smart"]
    assert len(secrets) == 2
    assert {role["model"] for role in migrated["roles"].values()} == {"gpt-4o"}
    assert migrated["api_providers"][0]["base_url"] == "https://api.openai.com/v1"


def test_migration_accepts_local_models_without_keys_and_unbound_saved_provider():
    migrated, secrets = migrate_legacy_workspace({
        "CHEAP_LLM__API_KEY": "", "CHEAP_LLM__MODEL_NAME": "local-exact",
        "CHEAP_LLM__BASE_URL": "http://[::1]:9000/v1",
        "SMART_LLM__API_KEY": "synthetic-saved", "SMART_LLM__MODEL_NAME": "",
    })
    assert secrets[provider_secret_key("legacy_cheap")] == ""
    assert migrated["roles"]["cheap"]["model"] == "local-exact"
    assert migrated["roles"]["smart"]["provider_id"] == "legacy_smart"
    assert migrated["api_providers"][1]["models"] == []
    resolved = resolve_workspace_roles(migrated, secrets)
    assert resolved["cheap"]["api_key"] == resolved["smart"]["api_key"] == ""


@pytest.mark.parametrize("client_id", ["", "synthetic_account"])
def test_subscription_migration_requires_explicit_account_for_favorites(client_id, monkeypatch):
    monkeypatch.setattr("utils.subscription_state.selected_account", lambda: pytest.fail("must not read account files"))
    migrated, secrets = migrate_legacy_workspace({
        "CHEAP_LLM__AUTH_MODE": "subscription", "CHEAP_LLM__MODEL_NAME": "Exact-subscription",
        "CHEAP_LLM__API_KEY": "synthetic-unused",
        "SMART_LLM__AUTH_MODE": "subscription", "SMART_LLM__MODEL_NAME": "Exact-subscription",
    }, subscription_client_id=client_id)
    expected = {client_id: ["Exact-subscription"]} if client_id else {}
    assert migrated["subscription_models"] == expected
    assert migrated["api_providers"] == [] and secrets == {}
    resolved = resolve_workspace_roles(migrated, {})
    assert all(role["model_name"] == "Exact-subscription" and role["api_key"] == "" for role in resolved.values())


@pytest.mark.parametrize("client_id", [None, [], 0, " padded ", "a" * 257, "line\naccount"])
def test_migration_rejects_invalid_subscription_identity_even_when_unused(client_id):
    with pytest.raises(ValueError):
        migrate_legacy_workspace({}, subscription_client_id=client_id)


def test_runtime_roles_use_current_file_secrets_and_preserve_parameters(tmp_path, monkeypatch):
    secret = provider_secret_key("alpha")
    monkeypatch.setenv(secret, "synthetic-stale")
    monkeypatch.setenv(provider_secret_key("beta"), "synthetic-environment-fallback")
    (tmp_path / ".env").write_text(f"{secret}=synthetic-current\n", encoding="utf-8")
    cheap = LLMConfig(api_key="synthetic-legacy", model_name="old-cheap", temperature=0.65, parameter_mode="reasoning", reasoning_effort="high")
    smart = LLMConfig(api_key="synthetic-legacy", model_name="old-smart", temperature=0.2, parameter_mode="temperature", reasoning_effort="low")
    settings = Settings(_env_file=None, PROJECT_ROOT=tmp_path, CHEAP_LLM=cheap, SMART_LLM=smart)
    load_document(settings, tmp_path, {"llm_workspace": workspace()})
    assert settings.CHEAP_LLM.api_key == "synthetic-current"
    assert settings.SMART_LLM.api_key == "synthetic-environment-fallback"
    assert settings.CHEAP_LLM.model_name == "Exact-A" and settings.CHEAP_LLM.provider_id == "alpha"
    assert settings.SMART_LLM.model_name == "Exact-B" and settings.SMART_LLM.provider_id == "beta"
    for current, original in ((settings.CHEAP_LLM, cheap), (settings.SMART_LLM, smart)):
        for field in ("temperature", "parameter_mode", "reasoning_effort"):
            assert getattr(current, field) == getattr(original, field)


@pytest.mark.parametrize("template", [None, "# LLM_PROVIDER_ALPHA__API_KEY=\n", "LLM_PROVIDER_ALPHA__API_KEY=old\n", "# synthetic template\n"])
def test_cleared_provider_secret_is_active_empty_assignment(tmp_path, monkeypatch, template):
    template_path = tmp_path / "template"
    if template is not None:
        template_path.write_text(template + "# CHEAP_LLM__API_KEY=\n", encoding="utf-8")
    monkeypatch.setattr(config_io, "ENV_EXAMPLE_PATH", template_path)
    key = provider_secret_key("alpha")
    monkeypatch.setenv(key, "synthetic-stale")
    env_path = tmp_path / ".env"
    env_path.write_text(f"{key}=synthetic-old\n", encoding="utf-8")
    config_io.write_env({key: "", "CHEAP_LLM__API_KEY": ""}, env_path)
    assert f"{key}=" in env_path.read_text(encoding="utf-8").splitlines()
    assert config_io.read_env(env_path) == {key: ""}
    settings = Settings(_env_file=None, PROJECT_ROOT=tmp_path)
    load_document(settings, tmp_path, {"llm_workspace": workspace()})
    assert settings.CHEAP_LLM.api_key == ""


def test_explicit_empty_workspace_clears_roles_instead_of_using_legacy(tmp_path):
    legacy = LLMConfig(api_key="synthetic-legacy", model_name="legacy-exact", temperature=0.65)
    settings = Settings(_env_file=None, PROJECT_ROOT=tmp_path, CHEAP_LLM=legacy, SMART_LLM=legacy)
    config = config_io.build_config_dict(llm_workspace={})
    load_document(settings, tmp_path, config)
    for model in (settings.CHEAP_LLM, settings.SMART_LLM):
        assert model.model_name == model.api_key == model.provider_id == model.base_url == ""
        assert model.temperature == 0.65


def test_subscription_role_does_not_resolve_an_api_provider_or_read_accounts(tmp_path, monkeypatch):
    monkeypatch.setattr("utils.subscription_state.selected_account", lambda: pytest.fail("must not read account files"))
    raw = workspace()
    raw["roles"]["smart"] = {"auth_mode": "subscription", "provider_id": "", "model": "Subscription-A"}
    settings = Settings(_env_file=None, PROJECT_ROOT=tmp_path)
    load_document(settings, tmp_path, {"llm_workspace": raw})
    assert settings.SMART_LLM.auth_mode == "subscription"
    assert settings.SMART_LLM.model_name == "Subscription-A"
    assert settings.SMART_LLM.base_url == settings.SMART_LLM.api_key == settings.SMART_LLM.provider_id == ""
    assert settings.CHEAP_LLM.provider_id == "alpha"


def test_invalid_later_setting_rolls_back_new_role_bindings(tmp_path):
    settings = Settings(_env_file=None, PROJECT_ROOT=tmp_path)
    before = settings.model_dump()
    with pytest.raises(ConfigurationLoadError):
        load_document(settings, tmp_path, {"llm_workspace": workspace(), "target_domains": {"domains": "invalid"}})
    assert settings.model_dump() == before


@pytest.mark.parametrize("url", [
    "https://provider.test/v1", "http://localhost:9000/v1", "http://127.0.0.1:8080",
    "http://[::1]:9000/v1", "HTTPS://PROVIDER.test:443/custom/api/", "http://service_name/v1",
])
def test_provider_urls_allow_custom_and_local_endpoints(url):
    assert normalize_provider_base_url(url) == url


@pytest.mark.parametrize("url", [
    "", "   ", None, {}, "ftp://provider.test/v1", "//provider.test/v1", "https://",
    "https://user:synthetic-secret@provider.test/v1", "https://provider.test/v1?key=synthetic-secret",
    "https://provider.test/v1#section", "http://provider.test:invalid/v1", "http://provider.test:0/v1",
    "http://provider.test:65536/v1", "http://[invalid]/v1", "https://provider.test/v1\n",
    "https://provider.test/a b", "https://provider.test\\@other.test/v1", "https://provider.test/" + "a" * 2048,
])
def test_provider_urls_reject_unsafe_or_malformed_values_without_echoing_them(url):
    with pytest.raises(ValueError) as error:
        normalize_provider_base_url(url)
    assert "synthetic-secret" not in str(error.value)


@pytest.mark.parametrize(("path", "invalid"), [
    (("version",), True), (("version",), "1"), (("version",), 2),
    (("api_providers",), {}), (("api_providers", 0), []),
    (("api_providers", 0, "id"), "1invalid"), (("api_providers", 0, "id"), "UPPER"),
    (("api_providers", 0, "id"), "hyphen-id"), (("api_providers", 0, "id"), "a" * 49),
    (("api_providers", 0, "id"), []), (("api_providers", 0, "name"), ""),
    (("api_providers", 0, "name"), "a" * 81), (("api_providers", 0, "name"), "line\nname"),
    (("api_providers", 0, "models"), "Exact-A"), (("api_providers", 0, "models"), [" "]),
    (("api_providers", 0, "models"), ["\x00model"]), (("api_providers", 0, "models"), ["\ud800"]),
    (("api_providers", 0, "models"), ["a" * 257]), (("api_providers", 0, "models"), [1]),
    (("api_providers", 0, "api_key"), "synthetic-forbidden"),
    (("api_providers", 0, "api_key_env"), "UNRELATED_SECRET"),
    (("roles",), []), (("roles", "cheap"), None), (("roles", "cheap", "auth_mode"), {}),
    (("roles", "cheap", "auth_mode"), "other"), (("roles", "cheap", "provider_id"), None),
    (("roles", "cheap", "provider_id"), "missing"), (("roles", "cheap", "provider_id"), ""),
    (("roles", "cheap", "model"), "missing"), (("roles", "cheap", "model"), " "),
    (("roles", "cheap", "model"), 12), (("roles", "cheap", "auth_mode"), "subscription"),
    (("subscription_models",), []), (("subscription_models",), {1: []}),
    (("subscription_models",), {"": []}), (("subscription_models",), {" padded ": []}),
    (("subscription_models",), {"a" * 257: []}),
    (("subscription_models",), {f"account_{i}": [] for i in range(33)}),
])
def test_invalid_workspace_values_fail_closed(path, invalid):
    raw = workspace()
    target = raw
    for part in path[:-1]:
        target = target[part]
    target[path[-1]] = invalid
    with pytest.raises(ValueError) as error:
        normalize_llm_workspace(raw)
    assert "synthetic-forbidden" not in str(error.value)
    with pytest.raises(ValueError):
        config_io.validate_config_document({"llm_workspace": raw})


@pytest.mark.parametrize("raw", [[], False, "workspace", {"secret": "synthetic-forbidden"}, {"roles": {"other": {}}}])
def test_workspace_document_shape_and_unknown_fields_are_rejected(raw):
    with pytest.raises(ValueError) as error:
        normalize_llm_workspace(raw)
    assert "synthetic-forbidden" not in str(error.value)


def test_workspace_limits_and_exact_deduplication():
    raw = normalize_llm_workspace({})
    for index in range(32):
        raw["api_providers"].append({"id": f"provider_{index}", "name": f"Provider {index}", "base_url": "https://provider.test/v1", "models": []})
        raw["subscription_models"][f"account_{index}"] = []
    assert normalize_llm_workspace(raw) == raw
    raw["api_providers"].append({**raw["api_providers"][0], "id": "overflow"})
    with pytest.raises(ValueError):
        normalize_llm_workspace(raw)
    raw = workspace()
    raw["api_providers"][0]["models"] = ["Exact-A"] * 150 + [f"model_{i}" for i in range(99)]
    assert len(normalize_llm_workspace(raw)["api_providers"][0]["models"]) == 100
    raw["api_providers"][0]["models"].append("overflow")
    with pytest.raises(ValueError):
        normalize_llm_workspace(raw)
    with pytest.raises(ValueError):
        normalize_llm_workspace({"subscription_models": {"account": [f"model_{i}" for i in range(101)]}})
    raw = workspace()
    raw["api_providers"].append(deepcopy(raw["api_providers"][0]))
    with pytest.raises(ValueError):
        normalize_llm_workspace(raw)


def test_provider_secret_names_are_derived_from_validated_ids():
    assert provider_secret_key("provider_a1") == "LLM_PROVIDER_PROVIDER_A1__API_KEY"
    assert is_provider_secret_key("LLM_PROVIDER_PROVIDER_A1__API_KEY")
    for value in ("LLM_PROVIDER_a__API_KEY", "LLM_PROVIDER_1__API_KEY", "OTHER__API_KEY", None, []):
        assert not is_provider_secret_key(value)
    with pytest.raises(ValueError):
        provider_secret_key("arbitrary-env-key")


def test_provider_id_changes_cache_identity_but_name_and_key_do_not():
    raw = workspace()
    model = LLMConfig(**resolve_workspace_roles(raw, {provider_secret_key("alpha"): "synthetic-secret"})["cheap"])
    frozen = freeze_model_config(model)
    first = model_cache_identity(frozen, 0.3)
    raw["api_providers"][0]["name"] = "Renamed provider"
    renamed = LLMConfig(**resolve_workspace_roles(raw, {provider_secret_key("alpha"): "synthetic-rotated"})["cheap"])
    assert first == model_cache_identity(renamed, 0.3)
    assert first != model_cache_identity(model.model_copy(update={"provider_id": "different_id"}), 0.3)
    assert first != model_cache_identity(model.model_copy(update={"base_url": "https://other.test/v1"}), 0.3)
    assert frozen.provider_id == "alpha"
    for value in (repr(model), repr(frozen), json.dumps(first)):
        assert "synthetic-secret" not in value and "provider.test" not in value
    assert "alpha" not in json.dumps(first)


def test_legacy_cache_fingerprint_is_unchanged_byte_for_byte():
    model = LLMConfig(api_key="synthetic-secret", base_url="https://PROVIDER.test/v1/", model_name="Exact-A")
    legacy_digest = hashlib.sha256(json.dumps(normalize_base_url(model.base_url), ensure_ascii=False).encode()).hexdigest()
    assert model_cache_identity(model, 0.3)["provider_fingerprint"] == legacy_digest
    frozen = freeze_model_config(LLMConfig(api_key="", auth_mode="subscription"), account_id="synthetic_account")
    expected = hashlib.sha256(json.dumps("synthetic_account", ensure_ascii=False).encode()).hexdigest()
    assert model_cache_identity(frozen)["subscription_registration_fingerprint"] == expected
