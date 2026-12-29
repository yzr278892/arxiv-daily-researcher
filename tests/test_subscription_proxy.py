"""Exercise OAuth, verified JWKS, catalog and inference with synthetic transports."""
import json
import os
import time
from urllib.parse import urlsplit

from cryptography.hazmat.primitives.asymmetric import rsa
import httpx
import jwt
import pytest
import requests

from utils import subscription_siwc as siwc, subscription_state as state


CLIENT_ID = "oaiapp_synthetic_proxy"
SAVED_PROXY = "http://saved-proxy.test:8080"
ENV_PROXY = "http://environment-proxy.test:9011"


@pytest.fixture(scope="module")
def signing_keys():
    return tuple(rsa.generate_private_key(public_exponent=65537, key_size=2048) for _ in range(2))


@pytest.fixture
def offline_transport(tmp_path, monkeypatch, signing_keys):
    monkeypatch.setenv("ADR_SUBSCRIPTION_DIR", str(tmp_path / "subscription"))
    for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY"):
        monkeypatch.delenv(name, raising=False)
        monkeypatch.delenv(name.lower(), raising=False)
    proxy_config = {"enabled": True, "url": SAVED_PROXY, "no_proxy": "", "scope": {"llm_api": True}}
    monkeypatch.setattr(siwc, "read_config_json", lambda: {"proxy": proxy_config}, raising=False)
    jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(signing_keys[0].public_key()))
    jwk.update(kid="synthetic-signing-key", use="sig", alg="RS256")
    token_body = {"access_token": "synthetic-access", "refresh_token": "synthetic-refresh",
                  "token_type": "Bearer", "expires_in": 3600,
                  "scope": "openid offline_access chatgpt.tokens.use.direct"}
    observed = []

    def send(_adapter, request, **options):
        proxy = requests.utils.select_proxy(request.url, options.get("proxies", {})) or None
        observed.append((request.url, proxy))
        path = urlsplit(request.url).path
        bodies = {
            "/api/accounts/oauth/token": token_body,
            "/.well-known/jwks.json": {"keys": [jwk]},
            "/v1/models": {"models": [{"slug": "synthetic-model", "visibility": "list"}]},
            "/.well-known/openid-configuration": {
                "revocation_endpoint": siwc.ISSUER + "/api/accounts/revoke",
            },
            "/api/accounts/revoke": {},
        }
        assert path in bodies, "unexpected synthetic request path"
        response = requests.Response()
        response.status_code = 200
        response.url, response.request = request.url, request
        response.headers["Content-Type"] = "application/json"
        response._content = json.dumps(bodies[path]).encode()
        return response

    def infer(transport, request):
        # Inspect the transport HTTPX actually selected after applying HTTPS_PROXY
        # and NO_PROXY; no socket or external provider is involved.
        route = getattr(transport._pool, "_proxy_url", None)
        proxy = f"{route.scheme.decode()}://{route.host.decode()}:{route.port}" if route else None
        observed.append((str(request.url), proxy))
        assert request.url.path == "/v1/responses"
        events = [
            {"type": "response.output_text.delta", "delta": "OK", "sequence_number": 1},
            {"type": "response.completed", "response": {"usage": {"input_tokens": 1, "output_tokens": 1}}},
        ]
        content = "".join("data: " + json.dumps(event) + "\n\n" for event in events).encode()
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=content)

    monkeypatch.setattr(requests.adapters.HTTPAdapter, "send", send)
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", infer)
    return proxy_config, token_body, observed


def signed_token(key, nonce, **overrides):
    claims = {"iss": siwc.ISSUER, "sub": "synthetic-subject", "aud": CLIENT_ID,
              "iat": int(time.time()), "exp": int(time.time()) + 600, "nonce": nonce}
    claims.update(overrides)
    return jwt.encode(claims, key, algorithm="RS256", headers={"kid": "synthetic-signing-key"})


@pytest.mark.parametrize("enabled,scope,no_proxy,ambient,environment_bypass,auth_route,api_route", [
    (True, True, "", False, "", SAVED_PROXY, SAVED_PROXY),
    (True, True, "auth.openai.com,api.openai.com", True, "", None, None),
    (True, True, "api.openai.com", True, "", SAVED_PROXY, None),
    (False, True, "", True, "", ENV_PROXY, ENV_PROXY),
    (True, False, "", True, "", ENV_PROXY, ENV_PROXY),
    (False, False, "", True, "auth.openai.com,api.openai.com", None, None),
])
def test_every_subscription_network_uses_saved_scope_bypass_and_environment_defaults(
    monkeypatch, offline_transport, signing_keys,
    enabled, scope, no_proxy, ambient, environment_bypass, auth_route, api_route,
):
    proxy_config, token_body, observed = offline_transport
    proxy_config.update(enabled=enabled, no_proxy=no_proxy, scope={"llm_api": scope})
    if ambient:
        monkeypatch.setenv("HTTP_PROXY", "http://environment-proxy.test:9010")
        monkeypatch.setenv("HTTPS_PROXY", ENV_PROXY)
        monkeypatch.setenv("NO_PROXY", environment_bypass)
    environment = dict(os.environ)

    attempt, _url = siwc.begin_authorization("http://127.0.0.1:8765/auth/callback", new_account=True)
    token_body["id_token"] = signed_token(signing_keys[0], attempt.nonce)
    result = siwc.finish_authorization(
        {"state": attempt.state, "code": "synthetic-code", "client_id": CLIENT_ID}, attempt,
    )
    assert result["active"]["authorized"]
    with state.locked_store():
        accounts = state.read_accounts()
        accounts["accounts"][CLIENT_ID]["expires_at"] = 0
        state.write_accounts(accounts)
    assert siwc.get_access_token(CLIENT_ID) == "synthetic-access"
    assert siwc.list_models(CLIENT_ID)[0]["slug"] == "synthetic-model"
    client = siwc.SIWCClient(account_id=CLIENT_ID)
    try:
        result = client.generate_chat(model="synthetic-model", messages=[{"role": "user", "content": "Test"}])
        assert result.choices[0].message.content == "OK"
    finally:
        client.close()
    assert siwc.disconnect()
    assert not state.read_accounts()["accounts"][CLIENT_ID]["refresh_token"]

    paths = [urlsplit(url).path for url, _proxy in observed]
    assert paths.count("/api/accounts/oauth/token") == 2  # Code exchange and refresh.
    assert paths.count("/.well-known/jwks.json") == 2
    assert {"/v1/models", "/v1/responses", "/.well-known/openid-configuration", "/api/accounts/revoke"} <= set(paths)
    for url, proxy in observed:
        assert proxy == (auth_route if urlsplit(url).hostname == "auth.openai.com" else api_route)
    assert dict(os.environ) == environment


@pytest.mark.parametrize("failure", ["signature", "nonce", "issuer", "audience", "expiry"])
def test_proxied_jwks_does_not_weaken_id_token_verification(offline_transport, signing_keys, failure):
    _config, _body, observed = offline_transport
    overrides = {
        "issuer": {"iss": "https://different-issuer.test"},
        "audience": {"aud": "different-client"},
        "expiry": {"exp": int(time.time()) - 600},
    }.get(failure, {})
    token = signed_token(signing_keys[failure == "signature"], "synthetic-nonce", **overrides)
    with pytest.raises(state.SubscriptionError):
        siwc._validate_id_token(token, client_id=CLIENT_ID,
                                nonce="incorrect-nonce" if failure == "nonce" else "synthetic-nonce")
    assert observed == [(siwc.JWKS_URL, SAVED_PROXY)]
