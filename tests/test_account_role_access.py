"""Exercise role boundaries through real HTTP sessions and synthetic files."""

import base64
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import hashlib
import io
import json
from threading import Event, Lock
import time
from unittest.mock import Mock
import zipfile

from itsdangerous import TimestampSigner
import pytest
from starlette.testclient import TestClient

from modern_webui import app as webapp, auth, backend, mcp_control
from utils import config_io
from test_account_transactions import (
    account_files,
    original_hash,
    sign_in,
    PASSWORD,
    NEW_PASSWORD,
)


ROLES = ("owner", "advanced", "user", "guest")
CAPABILITIES = {
    "owner": (True, True, True, True, True, True),
    "advanced": (True, True, False, True, True, True),
    "user": (True, False, False, False, True, True),
    "guest": (False, False, False, False, False, False),
}
CAPABILITY_NAMES = (
    "configure", "manage_env", "manage_roles", "manage_accounts",
    "create_accounts", "download_config",
)


@pytest.fixture
def role_files(account_files, original_hash):
    account_files.set_accounts((
        account_files.owner,
        auth.Account("fixture_advanced", original_hash, role="advanced"),
        auth.Account("fixture_user", original_hash, role="user"),
        auth.Account("fixture_guest", "", role="guest"),
    ))
    for role in ROLES:
        auth._clear_attempts("fixture_" + role)
        auth._clear_attempts("configuration-export:fixture_" + role)
    return account_files


def sign_in_role(client, role):
    payload = {"username": "fixture_" + role}
    if role != "guest":
        payload["password"] = PASSWORD
    response = client.post("/api/auth/login", json=payload)
    assert response.status_code == 200, response.text


def set_role(client, username, role, **extra):
    return client.post("/api/accounts/role", json={
        "username": username, "role": role, **extra,
    })


def test_restoring_role_keeps_previous_session_and_mcp_token_revoked(role_files, monkeypatch, tmp_path):
    monkeypatch.setattr(mcp_control, "CONTROL_PATH", tmp_path / "mcp.sqlite")
    username = "fixture_advanced"
    with TestClient(webapp.app) as owner, TestClient(webapp.app) as actor:
        sign_in_role(owner, "owner")
        sign_in_role(actor, "advanced")
        assert owner.post("/api/mcp/settings", json={"enabled": True}).status_code == 200
        issued = actor.post("/api/mcp/tokens", json={"label": "Fixture", "scopes": ["data:write"]})
        assert issued.status_code == 200
        headers = {
            "Authorization": "Bearer " + issued.json()["token"],
            "Accept": "application/json, text/event-stream",
        }
        call = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
        assert owner.post("/mcp", json=call, headers=headers).status_code == 200

        original = auth.find_account(role_files.config(), username)
        assert set_role(owner, username, "user").status_code == 200
        assert actor.get("/api/accounts").status_code == 401
        assert set_role(owner, username, "advanced").status_code == 200
        restored = auth.find_account(role_files.config(), username)
        assert restored.password_hash == original.password_hash
        assert restored.authorization_version != original.authorization_version
        assert actor.get("/api/accounts").status_code == 401
        assert owner.post("/mcp", json=call, headers=headers).status_code == 401
        sign_in_role(actor, "advanced")
        assert actor.get("/api/accounts").json()["role"] == "advanced"


def test_logout_revokes_inflight_session_without_affecting_another_login(role_files, monkeypatch):
    started, finish = Event(), Event()

    def slow_version():
        started.set()
        assert finish.wait(10)
        return {"version": "fixture"}

    monkeypatch.setattr(backend, "version_status", slow_version)
    with TestClient(webapp.app) as actor, TestClient(webapp.app) as other, TestClient(webapp.app) as replay:
        sign_in_role(actor, "owner")
        sign_in_role(other, "owner")
        old_cookie = actor.cookies["adr_modern_session"]
        with ThreadPoolExecutor(max_workers=1) as pool:
            pending = pool.submit(actor.get, "/api/version")
            try:
                assert started.wait(10)
                assert actor.post("/api/auth/logout").status_code == 204
                sign_in_role(actor, "owner")
                new_cookie = actor.cookies["adr_modern_session"]
            finally:
                finish.set()
            response = pending.result(timeout=10)
        assert response.status_code == 200
        assert "set-cookie" not in response.headers
        assert actor.cookies["adr_modern_session"] == new_cookie
        assert other.get("/api/auth/status").json()["authenticated"] is True
        replay.cookies.set("adr_modern_session", old_cookie)
        assert replay.get("/api/auth/status").json()["authenticated"] is False


@pytest.mark.parametrize("role", ROLES)
def test_status_and_accounts_expose_the_same_role_capabilities(role_files, role):
    with TestClient(webapp.app) as client:
        sign_in_role(client, role)
        status = client.get("/api/auth/status")
        accounts = client.get("/api/accounts")
    expected = dict(zip(CAPABILITY_NAMES, CAPABILITIES[role]))
    assert status.status_code == accounts.status_code == 200
    assert status.json()["authenticated"] is True
    for response in (status, accounts):
        assert response.json()["role"] == role
        assert response.json()["capabilities"] == expected
        assert "password_hash" not in response.text
        assert PASSWORD not in response.text
        assert role_files.owner.password_hash not in response.text
    assert accounts.json()["actor"] == "fixture_" + role
    assert accounts.json()["is_owner"] is (role == "owner")
    items = accounts.json()["items"]
    visible_roles = {"owner": ROLES, "advanced": ("advanced", "user", "guest"), "user": (), "guest": ()}
    assert [item["username"] for item in items] == ["fixture_" + item for item in visible_roles[role]]
    if role in ("owner", "advanced"):
        current = [item for item in items if item["current"]]
        assert len(current) == 1
        assert current[0]["role_code"] == role
        assert current[0]["is_owner"] is (role == "owner")


@pytest.mark.parametrize("previous_role,new_role", [
    ("advanced", "user"), ("advanced", "guest"),
    ("user", "advanced"), ("user", "guest"),
    ("guest", "advanced"), ("guest", "user"),
])
def test_account_list_reflects_role_changes_after_reauthentication(role_files, previous_role, new_role):
    username = "fixture_" + previous_role
    with TestClient(webapp.app) as owner, TestClient(webapp.app) as actor:
        sign_in_role(owner, "owner")
        sign_in_role(actor, previous_role)
        before = actor.get("/api/accounts")
        assert before.status_code == 200
        assert bool(before.json()["items"]) is (previous_role == "advanced")
        response = set_role(owner, username, new_role, new_password=NEW_PASSWORD,
                            password_confirmation=NEW_PASSWORD)
        assert response.status_code == 200, response.text
        expired = actor.get("/api/accounts")
        assert expired.status_code == 401
        assert "set-cookie" not in expired.headers
        sign_in(actor, username, "" if new_role == "guest" else NEW_PASSWORD)
        response = actor.get("/api/accounts")
        assert response.status_code == 200, response.text
        result = response.json()
        assert result["actor"] == username
        assert result["role"] == new_role
        assert result["is_owner"] is False
        assert result["capabilities"] == dict(zip(CAPABILITY_NAMES, CAPABILITIES[new_role]))
        if new_role == "advanced":
            assert [item["username"] for item in result["items"]] == [
                "fixture_advanced", "fixture_user", "fixture_guest",
            ]
            current = [item for item in result["items"] if item["current"]]
            assert len(current) == 1
            assert current[0]["username"] == username
            assert current[0]["role_code"] == "advanced"
        else:
            assert result["items"] == []


def test_guest_registration_and_login_need_only_a_username(role_files):
    with TestClient(webapp.app) as client:
        response = client.post("/api/auth/register", json={"username": "fixture_new_guest"})
        assert response.status_code == 200, response.text
        assert client.get("/api/auth/status").json()["role"] == "guest"
        account = auth.find_account(role_files.config(), "fixture_new_guest")
        assert account.password_hash == ""
        assert not account.is_owner
        assert client.post("/api/auth/logout").status_code == 204
        assert client.get("/api/accounts").status_code == 401
        assert client.post("/api/auth/login", json={
            "username": "fixture_new_guest",
        }).status_code == 200
        assert client.get("/api/auth/status").json()["role"] == "guest"
        assert client.post("/api/auth/register", json={
            "username": "fixture_new_guest",
        }).status_code == 409


@pytest.mark.parametrize("extra", [
    {"role": "user"}, {"role": "advanced"}, {"role": "owner"}, {"is_owner": True},
])
def test_registration_cannot_request_more_than_guest(role_files, extra):
    before = role_files.env_path.read_bytes()
    with TestClient(webapp.app) as client:
        response = client.post("/api/auth/register", json={
            "username": "fixture_self_promoted", "password": PASSWORD, **extra,
        })
        assert response.status_code == 403, response.text
        assert client.get("/api/auth/status").json()["authenticated"] is False
    assert role_files.env_path.read_bytes() == before


def test_first_setup_creates_the_only_owner_before_registration(account_files):
    account_files.set_accounts(())
    with TestClient(webapp.app, client=("127.0.0.1", 50000)) as client:
        assert client.post("/api/auth/register", json={
            "username": "fixture_before_owner",
        }).status_code == 403
        response = client.post("/api/auth/setup", json={
            "username": "fixture_first_owner", "password": PASSWORD,
            "password_confirmation": PASSWORD,
        })
        assert response.status_code == 200, response.text
        assert client.get("/api/auth/status").json()["role"] == "owner"
        assert client.post("/api/auth/setup", json={
            "username": "fixture_second_owner", "password": PASSWORD,
            "password_confirmation": PASSWORD,
        }).status_code == 409
    owners = [item.username for item in account_files.config().accounts if item.is_owner]
    assert owners == ["fixture_first_owner"]


@pytest.mark.parametrize("role", ["user", "advanced"])
def test_owner_promotion_requires_a_new_password_and_revokes_guest_sessions(role_files, role):
    with TestClient(webapp.app) as owner, TestClient(webapp.app) as guest:
        sign_in_role(owner, "owner")
        sign_in_role(guest, "guest")
        assert set_role(owner, "fixture_guest", role).status_code == 400
        assert set_role(owner, "fixture_guest", role, new_password=NEW_PASSWORD,
                        password_confirmation="different-password").status_code == 400
        assert guest.get("/api/accounts").json()["role"] == "guest"
        response = set_role(owner, "fixture_guest", role, new_password=NEW_PASSWORD,
                            password_confirmation=NEW_PASSWORD)
        assert response.status_code == 200, response.text
        assert guest.get("/api/accounts").status_code == 401
        assert guest.post("/api/auth/login", json={"username": "fixture_guest"}).status_code == 401
        sign_in(guest, "fixture_guest", NEW_PASSWORD)
        assert guest.get("/api/auth/status").json()["role"] == role
    current = auth.find_account(role_files.config(), "fixture_guest")
    assert auth.verify_password_hash(current.password_hash, NEW_PASSWORD)
    assert not current.is_owner


@pytest.mark.parametrize("role", ["advanced", "user"])
def test_demotion_revokes_all_existing_sessions_and_restores_passwordless_guest(role_files, role):
    with TestClient(webapp.app) as owner, TestClient(webapp.app) as first, TestClient(webapp.app) as second:
        sign_in_role(owner, "owner")
        sign_in_role(first, role)
        sign_in_role(second, role)
        response = set_role(owner, "fixture_" + role, "guest")
        assert response.status_code == 200, response.text
        assert first.get("/api/accounts").status_code == 401
        assert second.get("/api/accounts").status_code == 401
        assert first.post("/api/auth/login", json={"username": "fixture_" + role}).status_code == 200
        assert first.get("/api/auth/status").json()["role"] == "guest"
    assert auth.find_account(role_files.config(), "fixture_" + role).password_hash == ""


@pytest.mark.parametrize("creator", ["owner", "advanced", "user"])
def test_account_creation_defaults_to_passwordless_guest(role_files, creator):
    with TestClient(webapp.app) as client:
        sign_in_role(client, creator)
        response = client.post("/api/accounts/add", json={"username": "fixture_created"})
        assert response.status_code == 200, response.text
    created = auth.find_account(role_files.config(), "fixture_created")
    assert auth.account_role(created) == "guest"
    assert created.password_hash == ""


@pytest.mark.parametrize("creator", ["advanced", "user"])
@pytest.mark.parametrize("role", ["user", "advanced"])
def test_non_owner_cannot_create_privileged_accounts(role_files, creator, role):
    before = role_files.env_path.read_bytes()
    with TestClient(webapp.app) as client:
        sign_in_role(client, creator)
        response = client.post("/api/accounts/add", json={
            "username": "fixture_created", "role": role,
            "password": NEW_PASSWORD, "password_confirmation": NEW_PASSWORD,
        })
        assert response.status_code == 403, response.text
    assert role_files.env_path.read_bytes() == before


@pytest.mark.parametrize("role", ["user", "advanced"])
def test_owner_creates_privileged_accounts_only_with_a_password(role_files, role):
    with TestClient(webapp.app) as client:
        sign_in_role(client, "owner")
        payload = {"username": "fixture_created", "role": role}
        assert client.post("/api/accounts/add", json=payload).status_code == 400
        response = client.post("/api/accounts/add", json={
            **payload, "password": NEW_PASSWORD, "password_confirmation": NEW_PASSWORD,
        })
        assert response.status_code == 200, response.text
        sign_in(client, "fixture_created", NEW_PASSWORD)
        assert client.get("/api/auth/status").json()["role"] == role


@pytest.mark.parametrize("actor", ["advanced", "user"])
def test_only_owner_can_assign_roles(role_files, actor):
    before = role_files.env_path.read_bytes()
    with TestClient(webapp.app) as client:
        sign_in_role(client, actor)
        response = set_role(client, "fixture_guest", "advanced", new_password=NEW_PASSWORD,
                            password_confirmation=NEW_PASSWORD)
        assert response.status_code == 403, response.text
    assert role_files.env_path.read_bytes() == before


def test_advanced_cannot_reset_delete_or_demote_owner_or_reset_guest(role_files):
    before = role_files.env_path.read_bytes()
    with TestClient(webapp.app) as client:
        sign_in_role(client, "advanced")
        for target in ("fixture_owner", "fixture_guest"):
            assert client.post("/api/accounts/reset", json={
                "username": target, "new_password": NEW_PASSWORD,
                "password_confirmation": NEW_PASSWORD,
            }).status_code == 400
        assert client.post("/api/accounts/delete", json={
            "username": "fixture_owner", "confirmed": True,
        }).status_code == 400
        assert set_role(client, "fixture_owner", "guest").status_code == 403
    assert role_files.env_path.read_bytes() == before


def test_advanced_can_reset_and_delete_other_non_owner_accounts(role_files):
    with TestClient(webapp.app) as advanced, TestClient(webapp.app) as user:
        sign_in_role(advanced, "advanced")
        sign_in_role(user, "user")
        response = advanced.post("/api/accounts/reset", json={
            "username": "fixture_user", "new_password": NEW_PASSWORD,
            "password_confirmation": NEW_PASSWORD,
        })
        assert response.status_code == 200, response.text
        assert user.get("/api/accounts").status_code == 401
        sign_in(user, "fixture_user", NEW_PASSWORD)
        assert advanced.post("/api/accounts/delete", json={
            "username": "fixture_user", "confirmed": True,
        }).status_code == 200
        assert user.get("/api/accounts").status_code == 401
        assert advanced.post("/api/accounts/delete", json={
            "username": "fixture_guest", "confirmed": True,
        }).status_code == 200


@pytest.mark.parametrize("operation", ["reset", "delete"])
def test_user_cannot_manage_other_accounts(role_files, operation):
    before = role_files.env_path.read_bytes()
    with TestClient(webapp.app) as client:
        sign_in_role(client, "user")
        response = client.post("/api/accounts/" + operation, json={
            "username": "fixture_advanced", "new_password": NEW_PASSWORD,
            "password_confirmation": NEW_PASSWORD, "confirmed": True,
        })
        assert response.status_code == 403, response.text
    assert role_files.env_path.read_bytes() == before


@pytest.mark.parametrize("role", ROLES)
def test_exports_enforce_current_credentials_and_role_specific_zip_contents(role_files, role):
    with TestClient(webapp.app) as client:
        sign_in_role(client, role)
        assert client.get("/api/configuration/export").status_code in (404, 405)
        for payload in ({}, {"username": "fixture_" + role, "password": "wrong-password"},
                        {"username": "fixture_other_account", "password": PASSWORD}):
            response = client.post("/api/configuration/export", json=payload)
            assert response.status_code == 403, response.text
            assert response.headers.get("content-type") != "application/zip"
        response = client.post("/api/configuration/export", json={
            "username": "fixture_" + role, "password": PASSWORD,
        })
    if role == "guest":
        assert response.status_code == 403
        return
    assert response.status_code == 200, response.text
    assert response.headers["content-type"] == "application/zip"
    assert response.headers["cache-control"] == "no-store"
    assert "attachment" in response.headers["content-disposition"]
    with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
        expected = {"config.json"} if role == "user" else {"config.json", ".env"}
        assert set(archive.namelist()) == expected
        assert json.loads(archive.read("config.json"))["daily_research"]["max_papers_per_run"] == 5
        if role != "user":
            assert archive.read(".env") == role_files.env_path.read_bytes()


@pytest.mark.parametrize("material", ["owner_hash", "unconfigured"])
def test_password_hash_derived_cookie_signatures_cannot_forge_an_owner_session(role_files, material):
    # An exported .env reveals the old signing material. Even a correct current
    # account marker must not make a cookie signed from that material valid.
    password_hash = role_files.owner.password_hash if material == "owner_hash" else "unconfigured"
    old_key = hashlib.sha256(f"adr-modern-ui:v2:{password_hash}".encode()).hexdigest()
    session = {
        "username": role_files.owner.username,
        "account_marker": auth.account_session_marker(role_files.owner),
        "last_activity": time.time(),
    }
    data = base64.b64encode(json.dumps(session).encode())
    forged_cookie = TimestampSigner(old_key).sign(data).decode()
    with TestClient(webapp.app) as client:
        client.cookies.set("adr_modern_session", forged_cookie)
        assert client.get("/api/accounts").status_code == 401
        assert client.get("/api/auth/status").json()["authenticated"] is False


def test_legacy_non_owner_accounts_migrate_to_guest_access(account_files, original_hash):
    registry = {"v": 1, "accounts": [
        {"u": "fixture_owner", "p": original_hash, "o": True},
        {"u": "fixture_legacy", "p": original_hash, "o": False},
    ]}
    values = config_io.read_env(account_files.env_path)
    values["WEBUI_ACCOUNTS"] = base64.urlsafe_b64encode(json.dumps(registry).encode()).decode().rstrip("=")
    config_io.write_env(values, account_files.env_path)
    with TestClient(webapp.app) as client:
        assert client.post("/api/auth/login", json={"username": "fixture_legacy"}).status_code == 200
        assert client.get("/api/auth/status").json()["role"] == "guest"
        assert client.put("/api/settings", json={"config": {"daily_max_papers_per_run": 4}}).status_code == 403


@pytest.mark.parametrize("method,path", [
    ("PUT", "/api/settings"),
    ("POST", "/api/system/restart-worker"),
    ("POST", "/api/triggers/stale"),
    ("POST", "/api/tasks/stop"),
    ("POST", "/api/daily/stop"),
    ("POST", "/api/tasks/daily_research"),
    ("POST", "/api/daily/run"),
    ("POST", "/api/history/fixture-job/retry"),
    ("POST", "/api/history/supplement-reports/migrate"),
    ("POST", "/api/favorites/collect"),
    ("PUT", "/api/preferences"),
    ("POST", "/api/zotero/save-report-paper"),
    ("PUT", "/api/trend/templates"),
    ("POST", "/api/trend/templates/delete"),
    ("POST", "/api/analytics/import-history"),
    ("POST", "/api/backups/create"),
    ("POST", "/api/backups/restore"),
    ("POST", "/api/webdav"),
    ("POST", "/api/notifications/dingtalk/test"),
    ("POST", "/api/connections/cheap_llm"),
    ("POST", "/api/llm/providers/models"),
    ("POST", "/api/subscriptions/authorize/start"),
    ("POST", "/api/subscriptions/authorize/complete"),
    ("POST", "/api/subscriptions/select"),
    ("POST", "/api/subscriptions/disconnect"),
    ("POST", "/api/accounts/change-password"),
    ("POST", "/api/accounts/add"),
    ("POST", "/api/accounts/role"),
    ("POST", "/api/accounts/reset"),
    ("POST", "/api/accounts/delete"),
])
def test_guest_cannot_invoke_mutating_endpoints(role_files, method, path):
    before = role_files.env_path.read_bytes()
    with TestClient(webapp.app) as client:
        sign_in_role(client, "guest")
        response = client.request(method, path, json={})
        assert response.status_code == 403, (path, response.text)
    assert role_files.env_path.read_bytes() == before


@pytest.mark.parametrize("path", [
    "/api/logs", "/api/logs/fixture-log", "/api/backups", "/api/backups/export",
    "/api/history", "/api/diagnostics", "/api/daily/status", "/api/status/daily",
    "/api/subscriptions/status", "/api/subscriptions/models", "/api/zotero/libraries",
])
def test_guest_cannot_read_operational_or_credential_endpoints(role_files, path):
    with TestClient(webapp.app) as client:
        sign_in_role(client, "guest")
        response = client.get(path)
        assert response.status_code == 403, (path, response.text)


def test_guest_can_read_reports_search_and_analytics_without_configuration(role_files, monkeypatch, tmp_path):
    report = tmp_path / "fixture-report.html"
    report.write_text("<h1>Synthetic report</h1>", encoding="utf-8")
    search = Mock(return_value={"items": [], "total": 0})
    monkeypatch.setattr(backend, "list_reports", lambda *_, **__: {"items": []})
    monkeypatch.setattr(backend, "paper_search", search)
    monkeypatch.setattr(backend, "analytics", lambda *_: {"total_papers": 0})
    monkeypatch.setattr(backend, "report_detail", lambda token: {"id": token})
    monkeypatch.setattr(backend, "report_file", lambda *_: (report, "text/html"))
    monkeypatch.setattr(backend, "report_papers", lambda *_: [])
    with TestClient(webapp.app) as client:
        assert client.get("/api/reports/fixture/detail").status_code == 401
        sign_in_role(client, "guest")
        for path in ("/api/reports", "/api/papers?q=synthetic", "/api/analytics", "/api/reports/fixture/papers"):
            assert client.get(path).status_code == 200, path
        assert client.get("/api/reports/fixture/detail").json() == {"id": "fixture"}
        response = client.get("/api/reports/fixture/file")
        assert response.status_code == 200
        assert "Synthetic report" in response.text
        assert response.headers["content-security-policy"] == "sandbox"
        settings = client.get("/api/settings").json()
        assert settings["config"] == settings["env"] == settings["secrets"] == {}
        assert settings["capabilities"]["configure"] is False
    search.assert_called_once_with({"q": "synthetic"})


def test_settings_authority_binds_the_draft_to_the_current_account(role_files):
    with TestClient(webapp.app) as client:
        sign_in_role(client, "owner")
        owner = client.get("/api/auth/status").json()["settings_authority"]
        sign_in_role(client, "advanced")
        advanced = client.get("/api/auth/status").json()["settings_authority"]
        assert owner != advanced
        headers = {"X-ADR-Settings-Authority": owner}
        attempted = {"config": {"daily_max_papers_per_run": 12}}
        assert client.get("/api/settings", headers=headers).status_code == 401
        rejected = client.put("/api/settings", headers=headers, json=attempted)
        assert rejected.status_code == 401
        assert "set-cookie" not in rejected.headers
        assert client.get("/api/settings").json()["config"]["daily_max_papers_per_run"] == 5
        headers["X-ADR-Settings-Authority"] = advanced
        assert client.put("/api/settings", headers=headers, json=attempted).status_code == 200


def test_user_can_save_configuration_without_rewriting_environment_bytes(role_files):
    # Comments and formatting make a silent dotenv reserialization observable.
    with role_files.env_path.open("ab") as stream:
        stream.write(b"\n# synthetic comment retained byte for byte\nROLE_TEST_UNMANAGED = 'fixture-value'\n")
    before = role_files.env_path.read_bytes()
    with TestClient(webapp.app) as client:
        sign_in_role(client, "user")
        settings = client.get("/api/settings")
        assert settings.status_code == 200
        assert settings.json()["env"] == {}
        response = client.put("/api/settings", json={
            "config": {"daily_max_papers_per_run": 4},
        })
        assert response.status_code == 200, response.text
        assert response.json()["env"] == {}
        assert response.json()["config"]["daily_max_papers_per_run"] == 4
    assert role_files.env_path.read_bytes() == before
    assert backend.flat_config()["daily_max_papers_per_run"] == 4


@pytest.mark.parametrize("payload", [
    {"env": {"CHEAP_LLM__MODEL_NAME": "fixture-replaced-model"}},
    {"clear_env": ["CHEAP_LLM__API_KEY"]},
    {"config": {"llm_workspace": {}}},
    {"config": {"llm_workspace": None}},
])
def test_user_cannot_change_environment_directly_or_through_model_workspace(role_files, payload):
    config_path = role_files.env_path.with_name("config.json")
    before = (role_files.env_path.read_bytes(), config_path.read_bytes())
    with TestClient(webapp.app) as client:
        sign_in_role(client, "user")
        response = client.put("/api/settings", json=payload)
        assert response.status_code == 403, response.text
    assert (role_files.env_path.read_bytes(), config_path.read_bytes()) == before


@pytest.mark.parametrize("method,path", [
    ("POST", "/api/connections/cheap_llm"),
    ("POST", "/api/notifications/email/test"),
    ("POST", "/api/llm/providers/models"),
    ("POST", "/api/webdav"),
    ("GET", "/api/subscriptions/status"),
    ("GET", "/api/subscriptions/models"),
    ("POST", "/api/subscriptions/authorize/start"),
    ("POST", "/api/subscriptions/select"),
])
def test_user_cannot_invoke_credential_or_remote_storage_operations(role_files, method, path):
    with TestClient(webapp.app) as client:
        sign_in_role(client, "user")
        response = client.request(method, path)
        assert response.status_code == 403, response.text


def test_user_can_run_business_tasks_and_local_backups_without_overrides(role_files, monkeypatch):
    enqueue = Mock(return_value={"ok": True, "request_id": "fixture-request"})
    backup = Mock(return_value={"ok": True, "filename": "fixture-database.zip"})
    monkeypatch.setattr(backend, "enqueue_task", enqueue)
    monkeypatch.setattr(backend, "create_local_backup", backup)
    with TestClient(webapp.app) as client:
        sign_in_role(client, "user")
        assert client.post("/api/daily/run").status_code == 200
        assert client.post("/api/backups/create", json={}).status_code == 200
        for override in ({"config": {"daily_max_papers_per_run": 4}},
                         {"env": {"WEBDAV__PASSWORD": "fixture-only"}}):
            assert client.post("/api/backups/create", json=override).status_code == 403
    enqueue.assert_called_once_with("daily_research")
    backup.assert_called_once_with(None, None)


def test_advanced_can_save_configuration_and_environment(role_files):
    with TestClient(webapp.app) as client:
        sign_in_role(client, "advanced")
        response = client.put("/api/settings", json={
            "config": {"daily_max_papers_per_run": 4},
            "env": {"CHEAP_LLM__MODEL_NAME": "fixture-advanced-model"},
        })
        assert response.status_code == 200, response.text
        assert response.json()["config"]["daily_max_papers_per_run"] == 4
        assert response.json()["capabilities"]["manage_env"] is True
    assert config_io.read_env(role_files.env_path)["CHEAP_LLM__MODEL_NAME"] == "fixture-advanced-model"
    assert backend.flat_config()["daily_max_papers_per_run"] == 4


def test_queued_settings_save_rechecks_session_after_owner_demotion(role_files, monkeypatch):
    reached, resume = Event(), Event()
    first_entry = True
    entry_lock = Lock()
    original_lock = backend.settings_write_lock
    config_path = role_files.env_path.with_name("config.json")
    before = config_path.read_bytes()

    @contextmanager
    def delay_first_transaction(*args, **kwargs):
        nonlocal first_entry
        with entry_lock:
            delay = first_entry
            first_entry = False
        if delay:
            reached.set()
            assert resume.wait(10), "owner demotion did not finish"
        with original_lock(*args, **kwargs):
            yield

    with TestClient(webapp.app) as pending, TestClient(webapp.app) as owner, ThreadPoolExecutor(max_workers=1) as pool:
        sign_in_role(pending, "advanced")
        sign_in_role(owner, "owner")
        monkeypatch.setattr(backend, "settings_write_lock", delay_first_transaction)
        save = pool.submit(pending.put, "/api/settings", json={
            "config": {"daily_max_papers_per_run": 4},
            "env": {"CHEAP_LLM__MODEL_NAME": "fixture-stale-update"},
        })
        try:
            assert reached.wait(10), "settings request did not reach its transaction"
            response = set_role(owner, "fixture_advanced", "guest")
            assert response.status_code == 200, response.text
        finally:
            resume.set()
        response = save.result(timeout=10)
        assert response.status_code == 401, response.text
    assert config_path.read_bytes() == before
    assert config_io.read_env(role_files.env_path)["CHEAP_LLM__MODEL_NAME"] == "fixture-old-model"


def test_advanced_cannot_reset_or_delete_self_or_peer_advanced(role_files, original_hash):
    role_files.set_accounts((
        role_files.owner,
        auth.Account("fixture_advanced", original_hash, role="advanced"),
        auth.Account("fixture_peer_advanced", original_hash, role="advanced"),
        auth.Account("fixture_user", original_hash, role="user"),
        auth.Account("fixture_guest", "", role="guest"),
    ))
    before = role_files.env_path.read_bytes()
    with TestClient(webapp.app) as client:
        sign_in_role(client, "advanced")
        # Self reset/delete blocked
        assert client.post("/api/accounts/reset", json={
            "username": "fixture_advanced",
            "new_password": NEW_PASSWORD,
            "password_confirmation": NEW_PASSWORD,
        }).status_code == 400
        assert client.post("/api/accounts/delete", json={
            "username": "fixture_advanced",
            "confirmed": True,
        }).status_code == 400
        # Peer advanced reset/delete blocked
        assert client.post("/api/accounts/reset", json={
            "username": "fixture_peer_advanced",
            "new_password": NEW_PASSWORD,
            "password_confirmation": NEW_PASSWORD,
        }).status_code == 403
        assert client.post("/api/accounts/delete", json={
            "username": "fixture_peer_advanced",
            "confirmed": True,
        }).status_code == 403
    assert role_files.env_path.read_bytes() == before


def test_owner_can_reset_and_delete_advanced_account(role_files, original_hash):
    with TestClient(webapp.app) as owner:
        sign_in_role(owner, "owner")
        assert owner.post("/api/accounts/reset", json={
            "username": "fixture_advanced",
            "new_password": NEW_PASSWORD,
            "password_confirmation": NEW_PASSWORD,
        }).status_code == 200
        assert owner.post("/api/accounts/delete", json={
            "username": "fixture_advanced",
            "confirmed": True,
        }).status_code == 200
    assert auth.find_account(role_files.config(), "fixture_advanced") is None


def test_login_attempt_state_is_bounded_against_random_username_spray(monkeypatch):
    monkeypatch.setattr(auth, "_MAX_ATTEMPT_ENTRIES", 5)
    with auth._attempt_lock:
        auth._attempt_state.clear()
    try:
        for i in range(12):
            auth._record_failed_attempt(f"spray_user_{i}")
        with auth._attempt_lock:
            assert len(auth._attempt_state) <= 5
            assert "spray_user_11" in auth._attempt_state
            assert "spray_user_0" not in auth._attempt_state
    finally:
        with auth._attempt_lock:
            auth._attempt_state.clear()


def test_account_change_password_throttles_repeated_wrong_current_password(role_files):
    auth._clear_attempts("password-change:fixture_user")
    try:
        with TestClient(webapp.app) as client:
            sign_in_role(client, "user")
            for _ in range(5):
                resp = client.post("/api/accounts/change-password", json={
                    "current_password": "wrong-password",
                    "new_password": NEW_PASSWORD,
                    "password_confirmation": NEW_PASSWORD,
                })
                assert resp.status_code == 400
            throttled = client.post("/api/accounts/change-password", json={
                "current_password": "wrong-password",
                "new_password": NEW_PASSWORD,
                "password_confirmation": NEW_PASSWORD,
            })
            assert throttled.status_code == 429
            assert "retry-after" in throttled.headers
    finally:
        auth._clear_attempts("password-change:fixture_user")


def test_configuration_export_verifies_password_outside_settings_write_lock(role_files, monkeypatch):
    lock_held = {"value": False}
    lock_state_during_verify = []
    real_lock = backend.settings_write_lock
    real_verify = webapp.verify_password_hash

    @contextmanager
    def tracked_lock(*args, **kwargs):
        with real_lock(*args, **kwargs):
            lock_held["value"] = True
            try:
                yield
            finally:
                lock_held["value"] = False

    def tracked_verify(stored, candidate):
        lock_state_during_verify.append(lock_held["value"])
        return real_verify(stored, candidate)

    monkeypatch.setattr(backend, "settings_write_lock", tracked_lock)
    monkeypatch.setattr(webapp, "verify_password_hash", tracked_verify)
    with TestClient(webapp.app) as client:
        sign_in_role(client, "owner")
        lock_state_during_verify.clear()
        resp = client.post("/api/configuration/export", json={
            "username": "fixture_owner",
            "password": PASSWORD,
        })
        assert resp.status_code == 200
        assert lock_state_during_verify == [False]
