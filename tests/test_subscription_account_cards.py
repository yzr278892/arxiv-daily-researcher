"""Per-account subscription status and revocation use synthetic local records."""
from contextlib import contextmanager
from copy import deepcopy
from dataclasses import replace
import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from starlette.testclient import TestClient

from modern_webui import app as webapp, backend
from utils import subscription_siwc as siwc, subscription_state as state
from test_account_transactions import account_files, original_hash, sign_in


FIRST = "oaiapp_cards_first"
SECOND = "oaiapp_cards_second"


def account(client_id):
    return {
        "client_id": client_id, "subject": f"synthetic-subject-{client_id}",
        "issuer": siwc.ISSUER,
        "access_token": f"synthetic-access-{client_id}",
        "refresh_token": f"synthetic-refresh-{client_id}",
        "id_token": f"synthetic-id-{client_id}",
        "scopes": ["chatgpt.tokens.use.direct", "offline_access"],
        "expires_at": 4102444800,
    }


@pytest.fixture
def subscriptions(tmp_path, monkeypatch):
    root = tmp_path / "subscriptions"
    monkeypatch.setenv("ADR_SUBSCRIPTION_DIR", str(root))
    initial = {"schema": 1, "active": FIRST, "accounts": {
        FIRST: account(FIRST), SECOND: account(SECOND),
    }}
    with state.locked_store():
        state.write_accounts(deepcopy(initial))
    return SimpleNamespace(initial=initial, path=root / "openai.json")


@pytest.fixture
def remote(monkeypatch):
    endpoint = Mock(return_value=siwc.ISSUER + "/api/accounts/revoke")
    post = Mock(return_value=SimpleNamespace(status_code=200))
    monkeypatch.setattr(siwc, "_discover_revocation_endpoint", endpoint)
    monkeypatch.setattr(siwc, "_proxy_settings", lambda: {})
    monkeypatch.setattr(siwc.requests, "post", post)
    return SimpleNamespace(endpoint=endpoint, post=post)


def assert_only_disconnected(subscriptions, client_id):
    expected = deepcopy(subscriptions.initial)
    expected["accounts"][client_id].update(
        access_token="", refresh_token="", id_token="", expires_at=0,
    )
    assert state.read_accounts() == expected


def test_account_cards_include_provider_without_credentials(subscriptions):
    status = state.public_status()
    assert {(item["provider"], item["client_id"]) for item in status["accounts"]} == {
        ("openai_siwc", FIRST), ("openai_siwc", SECOND),
    }
    assert status["active"]["provider"] == "openai_siwc"
    assert status["active"]["client_id"] == FIRST
    assert all(item["connected"] for item in status["accounts"])
    assert "synthetic-" not in json.dumps(status)


def test_disconnect_other_account_preserves_active_and_other_tokens(subscriptions, remote):
    assert siwc.disconnect(SECOND) is True
    assert_only_disconnected(subscriptions, SECOND)
    remote.post.assert_called_once()
    payload = remote.post.call_args.kwargs["data"]
    assert payload["client_id"] == SECOND
    assert payload["token"] == subscriptions.initial["accounts"][SECOND]["refresh_token"]


def test_disconnect_without_id_keeps_current_account_compatibility(subscriptions, remote):
    assert siwc.disconnect() is True
    assert_only_disconnected(subscriptions, FIRST)
    assert remote.post.call_args.kwargs["data"]["client_id"] == FIRST


@pytest.mark.parametrize("failure", ["missing_endpoint", "discovery_unavailable", "request_failed", "http_503"])
def test_remote_failure_still_clears_only_the_named_account(subscriptions, remote, failure):
    if failure == "missing_endpoint":
        remote.endpoint.return_value = None
    elif failure == "discovery_unavailable":
        remote.endpoint.side_effect = siwc.requests.ConnectionError("synthetic discovery outage")
    elif failure == "request_failed":
        remote.post.side_effect = siwc.requests.ConnectionError("synthetic revoke outage")
    else:
        remote.post.return_value.status_code = 503
    assert siwc.disconnect(SECOND) is False
    assert_only_disconnected(subscriptions, SECOND)


@pytest.mark.parametrize("client_id", ["oaiapp_missing", "", [], {}, 12, False])
def test_adapter_unknown_or_invalid_account_never_writes_or_revokes(subscriptions, remote, client_id):
    before = subscriptions.path.read_bytes()
    with pytest.raises(state.SubscriptionError, match="Unknown ChatGPT account"):
        siwc.disconnect(client_id)
    assert subscriptions.path.read_bytes() == before
    remote.endpoint.assert_not_called()
    remote.post.assert_not_called()


def test_disconnect_reads_current_selection_after_acquiring_store_lock(subscriptions, remote, monkeypatch):
    @contextmanager
    def lock_after_selection_changes():
        with state.locked_store():
            latest = state.read_accounts()
            latest["active"] = SECOND
            state.write_accounts(latest)
            yield

    monkeypatch.setattr(siwc, "locked_store", lock_after_selection_changes)
    assert siwc.disconnect() is True
    result = state.read_accounts()
    assert result["active"] == SECOND
    assert result["accounts"][FIRST] == subscriptions.initial["accounts"][FIRST]
    assert result["accounts"][SECOND]["refresh_token"] == ""
    assert remote.post.call_args.kwargs["data"]["client_id"] == SECOND


@pytest.mark.parametrize("client_id", [" leading", "trailing ", "bad\nidentifier", "x" * 257, [], {}, 12, False])
def test_backend_invalid_id_is_rejected_before_revocation(subscriptions, remote, client_id):
    before = subscriptions.path.read_bytes()
    with pytest.raises(backend.ModernWebUIError, match="ID 无效"):
        backend.subscription_disconnect(client_id)
    assert subscriptions.path.read_bytes() == before
    remote.endpoint.assert_not_called()
    remote.post.assert_not_called()


def test_backend_missing_account_returns_user_error_without_write(subscriptions, remote):
    before = subscriptions.path.read_bytes()
    with pytest.raises(backend.ModernWebUIError, match="Unknown ChatGPT account"):
        backend.subscription_disconnect("oaiapp_missing")
    assert subscriptions.path.read_bytes() == before
    remote.post.assert_not_called()


def test_backend_returns_named_account_status_without_changing_active(subscriptions, remote):
    result = backend.subscription_disconnect(SECOND)
    assert result["remote_revoked"] is True
    assert result["status"]["active"]["client_id"] == FIRST
    cards = {card["client_id"]: card for card in result["status"]["accounts"]}
    assert cards[FIRST]["connected"] is True
    assert cards[SECOND]["connected"] is False
    assert_only_disconnected(subscriptions, SECOND)


@pytest.mark.parametrize("client_id", [None, ""])
def test_backend_optional_id_keeps_existing_normalization(subscriptions, remote, client_id):
    assert backend.subscription_disconnect(client_id)["remote_revoked"] is True
    assert_only_disconnected(subscriptions, FIRST)


@pytest.mark.parametrize("role", ["guest", "user"])
def test_disconnect_api_rejects_accounts_without_credential_access(account_files, subscriptions, remote, role):
    account_files.set_accounts((account_files.owner, replace(account_files.delegate, role=role)))
    before = subscriptions.path.read_bytes()
    with TestClient(webapp.app) as client:
        assert client.post("/api/subscriptions/disconnect", json={"client_id": SECOND}).status_code == 401
        sign_in(client, "fixture_delegate")
        assert client.post("/api/subscriptions/disconnect", json={"client_id": SECOND}).status_code == 403
        client.post("/api/auth/logout")
        values = webapp.read_env()
        webapp.write_env({**values, "WEBUI_AUTH_ENABLED": "false"})
        assert client.post("/api/subscriptions/disconnect", json={"client_id": SECOND}).status_code == 403
    assert subscriptions.path.read_bytes() == before
    remote.post.assert_not_called()


def test_disconnect_api_allows_advanced_user(account_files, subscriptions, remote):
    with TestClient(webapp.app) as client:
        sign_in(client, "fixture_delegate")
        response = client.post("/api/subscriptions/disconnect", json={"client_id": SECOND})
    assert response.status_code == 200, response.text
    assert_only_disconnected(subscriptions, SECOND)


@pytest.mark.parametrize("client_id", ["bad\nidentifier", [], 12, "oaiapp_missing"])
def test_disconnect_api_invalid_or_missing_account_returns_400(account_files, subscriptions, remote, client_id):
    before = subscriptions.path.read_bytes()
    with TestClient(webapp.app) as client:
        sign_in(client)
        response = client.post("/api/subscriptions/disconnect", json={"client_id": client_id})
    assert response.status_code == 400
    assert subscriptions.path.read_bytes() == before
    remote.post.assert_not_called()


def test_disconnect_api_forwards_explicit_account_to_real_backend(account_files, subscriptions, remote):
    with TestClient(webapp.app) as client:
        sign_in(client)
        response = client.post("/api/subscriptions/disconnect", json={"client_id": SECOND})
    assert response.status_code == 200
    assert response.json()["remote_revoked"] is True
    assert response.json()["status"]["active"]["client_id"] == FIRST
    assert_only_disconnected(subscriptions, SECOND)
    assert remote.post.call_args.kwargs["data"]["client_id"] == SECOND


@pytest.mark.parametrize("options", [{}, {"json": {}}])
def test_disconnect_api_accepts_legacy_empty_request(account_files, subscriptions, remote, options):
    with TestClient(webapp.app) as client:
        sign_in(client)
        response = client.post("/api/subscriptions/disconnect", **options)
    assert response.status_code == 200
    assert_only_disconnected(subscriptions, FIRST)


def test_disconnect_api_rejects_malformed_payload(account_files, subscriptions, remote):
    before = subscriptions.path.read_bytes()
    with TestClient(webapp.app) as client:
        sign_in(client)
        response = client.post("/api/subscriptions/disconnect", content="not-json")
    assert response.status_code == 400
    assert subscriptions.path.read_bytes() == before
    remote.post.assert_not_called()


def test_disconnect_api_reads_named_account_from_chunked_body(account_files, subscriptions, remote):
    with TestClient(webapp.app) as client:
        sign_in(client)
        response = client.post(
            "/api/subscriptions/disconnect",
            content=iter([b'{"client_id":', json.dumps(SECOND).encode() + b"}"]),
            headers={"Content-Type": "application/json"},
        )
    assert response.request.headers.get("content-length") is None
    assert response.request.headers["transfer-encoding"] == "chunked"
    assert response.status_code == 200
    assert_only_disconnected(subscriptions, SECOND)


def test_disconnect_api_rejects_chunked_malformed_json(account_files, subscriptions, remote):
    before = subscriptions.path.read_bytes()
    with TestClient(webapp.app) as client:
        sign_in(client)
        response = client.post(
            "/api/subscriptions/disconnect", content=iter([b'{"client_id":', b"invalid}"]),
            headers={"Content-Type": "application/json"},
        )
    assert response.request.headers.get("content-length") is None
    assert response.request.headers["transfer-encoding"] == "chunked"
    assert response.status_code == 400
    assert subscriptions.path.read_bytes() == before
    remote.post.assert_not_called()


def test_disconnect_api_does_not_ignore_body_with_zero_declared_length(account_files, subscriptions, remote):
    with TestClient(webapp.app) as client:
        sign_in(client)
        response = client.post(
            "/api/subscriptions/disconnect", json={"client_id": SECOND},
            headers={"Content-Length": "0"},
        )
    assert response.request.headers["content-length"] == "0"
    assert response.status_code == 200
    assert_only_disconnected(subscriptions, SECOND)
