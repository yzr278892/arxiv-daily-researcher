"""Configuration ZIP exports require the current session's credentials."""
import io
import zipfile
from concurrent.futures import ThreadPoolExecutor
from threading import Event

import pytest
from starlette.testclient import TestClient

from modern_webui import app as webapp, auth, backend
from test_account_transactions import account_files, original_hash, sign_in, PASSWORD, NEW_PASSWORD


@pytest.fixture(autouse=True)
def clear_export_attempts():
    for username in ("fixture_owner", "fixture_delegate"):
        auth._clear_attempts("configuration-export:" + username)
    yield
    for username in ("fixture_owner", "fixture_delegate"):
        auth._clear_attempts("configuration-export:" + username)


def test_export_requires_authentication_and_has_no_get_bypass(account_files):
    with TestClient(webapp.app) as client:
        assert client.post("/api/configuration/export", json={}).status_code == 401
        sign_in(client)
        assert client.get("/api/configuration/export").status_code in (404, 405)
        account_files.set_accounts(())
        values = webapp.read_env()
        values["WEBUI_AUTH_ENABLED"] = "false"
        webapp.write_env(values)
        assert client.post("/api/configuration/export", json={}).status_code == 403


@pytest.mark.parametrize("payload", [
    {}, {"username": "fixture_owner"},
    {"username": "fixture_owner", "password": "incorrect-password"},
    {"username": "fixture_delegate", "password": PASSWORD},
    {"username": "fixture_owner", "password": {"not": "a password"}},
])
def test_wrong_or_different_account_credentials_never_export(account_files, monkeypatch, payload):
    exported = []
    monkeypatch.setattr(backend, "export_configuration", lambda: exported.append(True))
    with TestClient(webapp.app) as client:
        sign_in(client)
        response = client.post("/api/configuration/export", json=payload)
    assert response.status_code == 403
    assert not exported
    assert PASSWORD not in response.text


def test_current_account_password_downloads_uncached_configuration_zip(account_files):
    with TestClient(webapp.app) as client:
        sign_in(client)
        response = client.post("/api/configuration/export", json={
            "username": "fixture_owner", "password": PASSWORD,
        })
    assert response.status_code == 200
    assert response.headers["content-type"] == "application/zip"
    assert response.headers["cache-control"] == "no-store"
    assert "attachment" in response.headers["content-disposition"]
    with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
        assert set(archive.namelist()) == {"config.json", ".env"}
        assert b"fixture_owner" in archive.read(".env")


def test_delegate_must_use_its_own_password(account_files):
    account_files.set_accounts((account_files.owner, auth.Account(
        "fixture_delegate", auth.hash_password(NEW_PASSWORD), role="user",
    )))
    with TestClient(webapp.app) as client:
        sign_in(client, "fixture_delegate", NEW_PASSWORD)
        for username, password, expected in (
            ("fixture_delegate", PASSWORD, 403),
            ("fixture_owner", PASSWORD, 403),
            ("fixture_delegate", NEW_PASSWORD, 200),
        ):
            assert client.post("/api/configuration/export", json={
                "username": username, "password": password,
            }).status_code == expected


def test_pending_export_rechecks_session_after_password_change(account_files, monkeypatch):
    reached, resume = Event(), Event()
    original = webapp._confirmed_configuration_export

    def delayed_export(request, payload):
        reached.set()
        assert resume.wait(10)
        return original(request, payload)

    monkeypatch.setattr(webapp, "_confirmed_configuration_export", delayed_export)
    with TestClient(webapp.app) as client, ThreadPoolExecutor(max_workers=1) as pool:
        sign_in(client)
        pending = pool.submit(client.post, "/api/configuration/export", json={
            "username": "fixture_owner", "password": PASSWORD,
        })
        try:
            assert reached.wait(10)
            account_files.set_accounts((auth.Account(
                "fixture_owner", auth.hash_password(NEW_PASSWORD), True,
            ),))
        finally:
            resume.set()
        assert pending.result(timeout=10).status_code == 401


def test_repeated_password_failures_are_rate_limited(account_files):
    with TestClient(webapp.app) as client:
        sign_in(client)
        statuses = [client.post("/api/configuration/export", json={
            "username": "fixture_owner", "password": "incorrect-password",
        }).status_code for _ in range(8)]
    assert statuses[-1] == 429
