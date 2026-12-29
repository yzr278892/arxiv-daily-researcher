"""OpenAI SIWC public-client OAuth and subscription-only Responses adapter.

No browser token interception, CLI-cookie reuse, or fallback to paid API billing.
All inference uses the official public Responses endpoint with store=False,
stream=True and explicit completion verification.
"""
from __future__ import annotations

import argparse
import base64
import hashlib
from http.server import BaseHTTPRequestHandler, HTTPServer
from datetime import datetime, timezone
from dataclasses import dataclass
from threading import Lock
import json
import re
import secrets
from types import SimpleNamespace
import time
from urllib.parse import parse_qs, urlencode, urlparse
import webbrowser

import requests

from utils.config_io import read_config_json
from utils.llm_proxy import httpx_proxy_kwargs, requests_proxy_kwargs
from utils.llm_request_budget import (
    LLMRequestBudgetExceeded,
    client_for_budgeted_request,
    request_budget_exhausted,
)
from utils.subscription_state import (
    SubscriptionError,
    SubscriptionLimitError,
    SubscriptionTransientError,
    host_id,
    locked_store,
    public_status,
    read_accounts,
    selected_account,
    write_accounts,
)

ISSUER = "https://auth.openai.com"
AUTHORIZE_URL = ISSUER + "/api/accounts/authorize"
TOKEN_URL = ISSUER + "/api/accounts/oauth/token"
JWKS_URL = ISSUER + "/.well-known/jwks.json"
RESOURCE = "https://api.openai.com/v1"
SCOPES = "openid profile email offline_access resource.invoke chatgpt.tokens.use.direct"
AGENT_NAME = "ArXiv Daily Researcher"
LIMIT_CODES = {"subscription_sharing_usage_limit_exceeded"}
FATAL_CODES = {
    "subscription_sharing_user_not_eligible",
    "subscription_sharing_route_not_supported",
    "subscription_sharing_invalid_user",
    "subscription_sharing_unsupported_capability",
    "chatpass_v2_scope_not_authorized",
    "chatpass_v2_invalid_authorization_context",
}
# Only documented error identifiers may be shown. An arbitrary error.code can
# echo the submitted authorization code or another unlabelled credential.
_OAUTH_PUBLIC_ERROR_CODES = {
    "invalid_request", "invalid_client", "unauthorized_client", "access_denied",
    "unsupported_response_type", "invalid_scope", "server_error",
    "temporarily_unavailable", "unsupported_grant_type", "invalid_target",
} | FATAL_CODES | LIMIT_CODES

# A subscription usage-limit event stops further requests for this account
# in this worker process. Never guess the server-side reset time.
_QUOTA_LOCK = Lock()
_QUOTA_BLOCKED: set[str] = set()


class AuthorizationCodeRejected(SubscriptionError):
    """A fresh sign-in can reuse the public client ID from this exchange."""

    def __init__(self, client_id: str) -> None:
        super().__init__("OpenAI rejected the one-time ChatGPT sign-in code.")
        self.client_id = client_id


class _RefreshTokenRejected(SubscriptionError):
    pass


def _proxy_settings() -> dict:
    """Use the same saved LLM proxy scope for OAuth and subscription inference."""
    proxy = read_config_json().get("proxy", {})
    enabled = proxy.get("enabled", False) and proxy.get("scope", {}).get("llm_api", False)
    return {
        "proxy_url": str(proxy.get("url") or "") if enabled else "",
        "no_proxy": str(proxy.get("no_proxy", "localhost,127.0.0.1")),
    }


def _block_quota(client_id: str | None) -> None:
    if client_id:
        with _QUOTA_LOCK:
            _QUOTA_BLOCKED.add(client_id)


def _assert_quota_available(client_id: str | None) -> None:
    with _QUOTA_LOCK:
        blocked = client_id in _QUOTA_BLOCKED
    if blocked:
        raise SubscriptionLimitError(
            "ChatGPT plan app limit reached for this worker run. Check ChatGPT Settings > Usage."
        )


def _earliest_refresh_epoch(value: object) -> float:
    """OpenAI may return an epoch or an RFC 3339 datetime."""
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    if isinstance(value, str) and value.strip():
        try:
            return float(value)
        except ValueError:
            try:
                parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
                if parsed.tzinfo is None:
                    return 0.0
                return parsed.astimezone(timezone.utc).timestamp()
            except ValueError:
                return 0.0
    return 0.0


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def build_authorize_url(*, client_id: str, host: str, callback: str,
                        state: str, nonce: str, challenge: str,
                        login_hint: str | None = None,
                        prompt_consent: bool = False) -> str:
    params = {
        "client_id": client_id,
        "redirect_uri": callback,
        "response_type": "code",
        "scope": SCOPES,
        "resource": RESOURCE,
        "ext_agent_host_id": host,
        "state": state,
        "nonce": nonce,
        "code_challenge_method": "S256",
        "code_challenge": challenge,
    }
    if prompt_consent:
        # Ask again only after the user explicitly retries a denied plan grant.
        params["prompt"] = "consent"
    if client_id == "dynamic_agent_client":
        params["agent_name_hint"] = AGENT_NAME
    elif login_hint:
        params["login_hint"] = login_hint
    return AUTHORIZE_URL + "?" + urlencode(params)


def validate_callback(query: dict, *, expected_state: str,
                      expected_client_id: str) -> tuple[str, str]:
    """Fail closed on state mismatch, unexpected client or cancelled consent."""
    state = str(query.get("state", ""))
    if not state or not secrets.compare_digest(state, expected_state):
        raise SubscriptionError("OAuth callback state mismatch.")
    if query.get("error"):
        raise SubscriptionError("ChatGPT authorization was declined or unavailable.")
    code = query.get("code")
    if not isinstance(code, str) or not code:
        raise SubscriptionError("OAuth callback is missing authorization code.")
    returned = str(query.get("client_id", ""))
    if expected_client_id == "dynamic_agent_client":
        if not returned.startswith("oaiapp_"):
            raise SubscriptionError("Dynamic OAuth registration did not return an issued client ID.")
        return code, returned
    if returned and returned != expected_client_id:
        raise SubscriptionError("OAuth client ID changed during reauthorization.")
    return code, expected_client_id


def _post_form(url: str, payload: dict) -> dict:
    try:
        response = requests.post(
            url, data=payload, timeout=30, allow_redirects=False,
            **requests_proxy_kwargs(url, **_proxy_settings()),
        )
    except requests.RequestException as exc:
        raise SubscriptionTransientError("OpenAI OAuth endpoint is unavailable.") from exc
    if response.status_code != 200:
        # Do not include response.text: providers might echo request secrets.
        error_code = ""
        try:
            parsed = response.json()
            raw = parsed.get("error", "")
            error_code = raw if isinstance(raw, str) else raw.get("code", "")
        except (ValueError, AttributeError):
            pass
        if not isinstance(error_code, str):
            error_code = ""
        if response.status_code == 429 or response.status_code >= 500:
            raise SubscriptionTransientError(f"OpenAI authorization unavailable (HTTP {response.status_code}).")
        grant = payload.get("grant_type") if url == TOKEN_URL else None
        if grant == "authorization_code" and error_code == "invalid_grant":
            raise AuthorizationCodeRejected(payload["client_id"])
        if grant == "refresh_token" and error_code in {
            "invalid_grant", "invalid_refresh_token", "refresh_token_expired", "token_expired",
            "refresh_token_invalidated", "refresh_token_reused",
        }:
            raise _RefreshTokenRejected("ChatGPT authorization expired; sign in again.")
        public_code = error_code if error_code in _OAUTH_PUBLIC_ERROR_CODES else "unrecognized_error"
        raise SubscriptionError(f"OpenAI authorization denied (HTTP {response.status_code}, code={public_code}).")
    try:
        body = response.json()
    except ValueError as exc:
        raise SubscriptionError("OpenAI returned an invalid token response.") from exc
    if not isinstance(body, dict):
        raise SubscriptionError("OpenAI returned an invalid token response.")
    return body


def _validate_id_token(raw: str, *, client_id: str, nonce: str | None) -> dict:
    """Verify signature, issuer, audience, lifetime and (for sign-in) nonce."""
    try:
        import jwt

        class ProxyJWKClient(jwt.PyJWKClient):
            def fetch_data(self):
                data = None
                try:
                    response = requests.get(
                        self.uri, timeout=30, allow_redirects=False,
                        **requests_proxy_kwargs(self.uri, **_proxy_settings()),
                    )
                    response.raise_for_status()
                    data = response.json()
                    return data
                finally:
                    if self.jwk_set_cache is not None:
                        self.jwk_set_cache.put(data)

        jwks = ProxyJWKClient(JWKS_URL)
        signing_key = jwks.get_signing_key_from_jwt(raw)
        claims = jwt.decode(
            raw, signing_key.key, algorithms=["RS256"],
            issuer=ISSUER, audience=client_id,
            options={"require": ["iss", "aud", "exp", "iat", "sub"]},
            leeway=5,
        )
    except Exception as exc:
        raise SubscriptionError("OpenAI ID-token validation failed.") from exc
    if nonce is not None and (
        not isinstance(claims.get("nonce"), str)
        or not secrets.compare_digest(claims["nonce"], nonce)
    ):
        raise SubscriptionError("OpenAI identity nonce mismatch.")
    if not isinstance(claims.get("sub"), str) or not claims["sub"]:
        raise SubscriptionError("OpenAI identity has no valid subject.")
    audience = claims.get("aud")
    authorized_party = claims.get("azp")
    if (isinstance(audience, list) and len(audience) > 1 and not authorized_party) or (
        authorized_party is not None and authorized_party != client_id
    ):
        raise SubscriptionError("OpenAI identity authorized-party mismatch.")
    return claims


def _make_record(body: dict, client_id: str, claims: dict, *, previous: dict | None = None) -> dict:
    previous = previous or {}
    token = body.get("access_token")
    refresh = body.get("refresh_token")
    if not isinstance(token, str) or not token or not isinstance(refresh, str) or not refresh:
        raise SubscriptionError("Token response missing access or replacement refresh token.")
    if body.get("token_type", "Bearer").lower() != "bearer":
        raise SubscriptionError("Unsupported OAuth token type.")
    scopes = body.get("scope")
    if isinstance(scopes, str):
        scopes = scopes.split()
    elif not isinstance(scopes, list):
        scopes = previous.get("scopes", [])
    if not isinstance(scopes, list):
        raise SubscriptionError("Invalid OAuth scope response.")
    expires = int(body.get("expires_in", 3600))
    if not 0 < expires <= 86400:
        raise SubscriptionError("Invalid OAuth token lifetime.")
    return {
        "client_id": client_id,
        "subject": claims["sub"],
        "issuer": ISSUER,
        "email": claims.get("email") or previous.get("email") or "",
        "id_token": body.get("id_token") or previous.get("id_token") or "",
        "access_token": token,
        "refresh_token": refresh,
        "scopes": scopes,
        "saved_at": time.time(),
        "expires_at": time.time() + expires,
        "earliest_refresh_at": body.get("earliest_refresh_at") or 0,
    }


def _receive_callback(server: HTTPServer, *, state: str) -> dict:
    """Serve one loopback redirect; callback content never enters the browser."""
    output: dict = {}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass  # authorization codes and state MUST NOT reach access logs

        def do_GET(self):
            host = self.headers.get("Host", "")
            if host != f"127.0.0.1:{server.server_port}" or urlparse(self.path).path != "/auth/callback":
                self.send_error(404)
                return
            pairs = parse_qs(urlparse(self.path).query, keep_blank_values=True)
            query = {k: v[0] for k, v in pairs.items() if len(v) == 1}
            valid = query.get("state") == state
            if valid:
                output.update(query)
            message = (b"Authorization received. Return to your terminal."
                       if valid else b"Invalid authorization state.")
            self.send_response(200 if valid else 400)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(message)))
            self.end_headers()
            self.wfile.write(message)

    server.RequestHandlerClass = Handler
    server.timeout = 180
    server.handle_request()
    return output


@dataclass(frozen=True)
class AuthorizationAttempt:
    """Ephemeral state: never serialize its PKCE verifier to an API response."""

    client_id: str
    callback: str
    state: str
    nonce: str
    verifier: str
    issued_at: float
    registration_pending: bool = False


def begin_authorization(
    callback: str, *, new_account: bool = False, account_client_id: str | None = None
) -> tuple[AuthorizationAttempt, str]:
    """Start a native-browser OAuth attempt with a strict loopback callback."""
    parsed = urlparse(callback)
    if (
        parsed.scheme != "http"
        or parsed.hostname != "127.0.0.1"
        or not parsed.port
        or parsed.path != "/auth/callback"
        or parsed.query
        or parsed.fragment
    ):
        raise SubscriptionError("ChatGPT OAuth requires an exact 127.0.0.1 loopback callback.")
    data = read_accounts()
    previous = None
    if account_client_id:
        previous = data["accounts"].get(account_client_id)
        if not isinstance(previous, dict):
            raise SubscriptionError("Unknown ChatGPT account for reauthorization.")
    elif not new_account and data.get("active") in data["accounts"]:
        previous = data["accounts"][data["active"]]
    pending = str(data.get("pending_client_id") or "")
    registration_pending = bool(not previous and not new_account and pending.startswith("oaiapp_"))
    client_id = previous["client_id"] if previous else pending if registration_pending else "dynamic_agent_client"
    return _new_authorization_attempt(
        callback, client_id, registration_pending=registration_pending, previous=previous,
    )


def _new_authorization_attempt(
    callback: str, client_id: str, *, registration_pending: bool, previous: dict | None = None,
) -> tuple[AuthorizationAttempt, str]:
    verifier = secrets.token_urlsafe(64)
    state = secrets.token_urlsafe(32)
    nonce = secrets.token_urlsafe(32)
    challenge = _b64url(hashlib.sha256(verifier.encode("ascii")).digest())
    attempt = AuthorizationAttempt(
        client_id=client_id, callback=callback, state=state,
        nonce=nonce, verifier=verifier, issued_at=time.time(),
        registration_pending=registration_pending,
    )
    url = build_authorize_url(
        client_id=client_id, host=host_id(), callback=callback,
        state=state, nonce=nonce, challenge=challenge,
        login_hint=(str(previous.get("email") or "") if previous else None),
        prompt_consent=bool(
            previous and "chatgpt.tokens.use.direct" not in previous.get("scopes", [])
        ),
    )
    return attempt, url


def retry_authorization(
    attempt: AuthorizationAttempt, error: AuthorizationCodeRejected,
) -> tuple[AuthorizationAttempt, str]:
    """Use the issued client ID with a fresh state, nonce and PKCE verifier."""
    if attempt.client_id == "dynamic_agent_client" or attempt.registration_pending:
        return _new_authorization_attempt(attempt.callback, error.client_id, registration_pending=True)
    return begin_authorization(attempt.callback, account_client_id=attempt.client_id)


def finish_authorization(query: dict, attempt: AuthorizationAttempt) -> dict:
    """Complete the OAuth exchange once and validate identity before persisting."""
    if time.time() - attempt.issued_at > 300:
        raise SubscriptionError("ChatGPT OAuth attempt expired. Start authorization again.")
    code, issued_id = validate_callback(
        query, expected_state=attempt.state,
        expected_client_id=attempt.client_id,
    )
    is_registration = attempt.client_id == "dynamic_agent_client" or attempt.registration_pending
    if is_registration:
        # Keep the first registration resumable after a CLI restart. Further
        # accounts retry with their own issued client ID in the WebUI attempt.
        with locked_store():
            data = read_accounts()
            if not data["accounts"] and data.get("pending_client_id") != issued_id:
                data["pending_client_id"] = issued_id
                write_accounts(data)
    body = _post_form(TOKEN_URL, {
        "grant_type": "authorization_code",
        "client_id": issued_id,
        "code": code,
        "code_verifier": attempt.verifier,
        "redirect_uri": attempt.callback,
        "resource": RESOURCE,
    })
    raw_id = body.get("id_token")
    if not isinstance(raw_id, str) or not raw_id:
        raise SubscriptionError("OpenAI did not return an ID token.")
    claims = _validate_id_token(raw_id, client_id=issued_id, nonce=attempt.nonce)
    with locked_store():
        data = read_accounts()
        previous = data["accounts"].get(attempt.client_id) if not is_registration else None
        if not is_registration and (
            not isinstance(previous, dict)
            or previous.get("subject") != claims["sub"]
            or issued_id != attempt.client_id
        ):
            raise SubscriptionError("Reauthorization changed the registered ChatGPT identity.")
        existing = data["accounts"].get(issued_id)
        if isinstance(existing, dict) and existing.get("subject") != claims["sub"]:
            raise SubscriptionError("OAuth registration identity mismatch.")
        record = _make_record(body, issued_id, claims, previous=previous)
        data["accounts"][issued_id] = record
        data["active"] = issued_id
        if data.get("pending_client_id") == issued_id:
            del data["pending_client_id"]
        write_accounts(data)
    return public_status()


def login(*, new_account: bool = False, no_browser: bool = False) -> dict:
    """Official local CLI login; browser and callback share one machine."""
    with HTTPServer(("127.0.0.1", 0), BaseHTTPRequestHandler) as server:
        callback = f"http://127.0.0.1:{server.server_port}/auth/callback"
        attempt, url = begin_authorization(callback, new_account=new_account)
        # No ID token is included in the printable URL.
        print("Open this OpenAI authorization URL in the browser on this machine:")
        print(url)
        if not no_browser:
            webbrowser.open(url)
        query = _receive_callback(server, state=attempt.state)
    return finish_authorization(query, attempt)

def get_access_token(client_id: str | None = None) -> str:
    """Refresh one pinned registration atomically, without crossing accounts."""
    with locked_store():
        data = read_accounts()
        selected = client_id or data.get("active")
        account = data["accounts"].get(selected)
        if not isinstance(account, dict) or not account.get("client_id") or account.get("client_id") != selected:
            raise SubscriptionError("Selected ChatGPT account registration is unavailable.")
        if "chatgpt.tokens.use.direct" not in account.get("scopes", []):
            raise SubscriptionError("ChatGPT plan usage consent was not granted; reauthorize.")
        if not account.get("refresh_token"):
            raise SubscriptionError("ChatGPT login is required.")
        if account.get("expires_at", 0) > time.time() + 120 and account.get("access_token"):
            return account["access_token"]
        earliest = max(
            _earliest_refresh_epoch(account.get("earliest_refresh_at")),
            _earliest_refresh_epoch(account.get("refresh_retry_after")),
        )
        if earliest > time.time():
            if account.get("access_token") and account.get("expires_at", 0) > time.time():
                return account["access_token"]
            raise SubscriptionTransientError("OpenAI refresh is not yet available.")
        try:
            body = _post_form(TOKEN_URL, {
                "grant_type": "refresh_token",
                "client_id": account["client_id"],
                "refresh_token": account["refresh_token"],
                "resource": RESOURCE,
            })
        except SubscriptionTransientError:
            # An early refresh is preventative. A short OAuth outage can
            # coexist with a valid inference credential.
            account["refresh_retry_after"] = time.time() + 30
            write_accounts(data)
            if account.get("access_token") and account.get("expires_at", 0) > time.time() + 5:
                return account["access_token"]
            raise
        except _RefreshTokenRejected:
            account.update(access_token="", refresh_token="", expires_at=0)
            write_accounts(data)
            raise
        if body.get("id_token"):
            claims = _validate_id_token(body["id_token"], client_id=account["client_id"], nonce=None)
            if claims["sub"] != account["subject"]:
                raise SubscriptionError("Refresh changed the selected ChatGPT identity.")
        else:
            claims = {"sub": account["subject"], "email": account.get("email", "")}
        updated = _make_record(body, account["client_id"], claims, previous=account)
        data["accounts"][selected] = updated
        write_accounts(data)
        if "chatgpt.tokens.use.direct" not in updated["scopes"]:
            raise SubscriptionError("ChatGPT plan permission was removed.")
        return updated["access_token"]


def list_models(client_id: str | None = None) -> list[dict]:
    """Discover models for one registered ChatGPT identity."""
    token = get_access_token(client_id)
    try:
        response = requests.get(
            RESOURCE + "/models",
            headers={"Authorization": "Bearer " + token},
            timeout=30, allow_redirects=False,
            **requests_proxy_kwargs(RESOURCE + "/models", **_proxy_settings()),
        )
    except requests.RequestException as exc:
        raise SubscriptionTransientError("OpenAI model catalog is unavailable.") from exc
    if response.status_code != 200:
        if response.status_code >= 500 or response.status_code == 429:
            raise SubscriptionTransientError("ChatGPT model catalog is temporarily unavailable.")
        raise SubscriptionError(f"OpenAI model list request failed (HTTP {response.status_code}).")
    try:
        body = response.json()
    except ValueError as exc:
        raise SubscriptionError("OpenAI model list was not JSON.") from exc
    models = body.get("models", []) if isinstance(body, dict) else []
    if not isinstance(models, list):
        raise SubscriptionError("OpenAI model catalog has an invalid format.")
    return [
        {"slug": row["slug"], "display_name": row.get("display_name", row["slug"])}
        for row in models if isinstance(row, dict)
        and row.get("visibility") == "list"
        and isinstance(row.get("slug"), str)
    ]


def _event_attr(obj, attr, default=None):
    return obj.get(attr, default) if isinstance(obj, dict) else getattr(obj, attr, default)


def _infer_error(code: str, status: int = 0) -> SubscriptionError:
    if code in LIMIT_CODES:
        return SubscriptionLimitError(
            "ChatGPT subscription app quota reached. View ChatGPT Settings > Usage."
        )
    if code in FATAL_CODES:
        return SubscriptionError(f"ChatGPT subscription inference rejected ({code}).")
    if status in {400, 401, 403, 404, 422}:
        return SubscriptionError(f"ChatGPT authorization/inference rejected (HTTP {status}).")
    if code in {"subscription_sharing_usage_unavailable", "subscription_sharing_user_unavailable",
                "server_error", "rate_limit_exceeded"} or status == 429 or status >= 500:
        return SubscriptionTransientError("ChatGPT subscription usage service is temporarily unavailable.")
    # Only predefined provider codes are safe to surface; arbitrary codes can
    # contain echoed request data on compatible gateways.
    return SubscriptionError("ChatGPT subscription inference rejected; check provider status.")


def _supports_prefix_breakpoints(model: str) -> bool:
    """GPT-5.6 and later document explicit prefix boundaries in Responses."""
    match = re.match(r"^gpt-?(\d+)(?:\.(\d+))?", model.casefold())
    return bool(match and (int(match[1]), int(match[2] or 0)) >= (5, 6))


def _cache_controls_rejected(exc: Exception) -> bool:
    if getattr(exc, "status_code", None) not in {400, 422}:
        return False
    body = getattr(exc, "body", None)
    if not isinstance(body, dict):
        return False
    detail = body.get("error", body)
    if not isinstance(detail, dict):
        return False
    if detail.get("code") in LIMIT_CODES:
        return False
    parameter = str(detail.get("param") or "").casefold()
    message = str(detail.get("message") or "").casefold()
    fields = ("prompt_cache_breakpoint", "prompt_cache_options", "prompt_cache_key")
    return any(field in parameter for field in fields) or (
        any(field in message for field in fields)
        and any(word in message for word in ("unsupported", "not supported", "unknown", "unrecognized"))
    )


class SIWCClient:
    """Chat-shaped adapter backed exclusively by OAuth Responses streaming."""

    subscription_provider = "openai_siwc"
    base_url = RESOURCE

    def __init__(self, *, timeout: float = 300.0, reasoning_effort: str = "medium", account_id: str | None = None):
        self.timeout = timeout
        self.reasoning_effort = reasoning_effort
        # Freeze account identity at first generation; WebUI account switching
        # must not redirect requests in a running research task.
        self._account_id: str | None = account_id
        self._client_lock = Lock()
        self._sdk_client = None
        self._closed = False
        self._cache_controls_unsupported: set[str] = set()

    @property
    def subscription_account_id(self) -> str | None:
        """Return the registration already bound to this client."""
        return self._account_id

    def _token_for_run(self) -> str:
        with self._client_lock:
            if self._closed:
                raise SubscriptionError("ChatGPT inference client is closed.")
            if self._account_id is None:
                self._account_id = selected_account()["client_id"]
        return get_access_token(self._account_id)

    def _client_for_run(self, token: str):
        from openai import DefaultHttpxClient, OpenAI

        with self._client_lock:
            if self._closed:
                raise SubscriptionError("ChatGPT inference client is closed.")
            if self._sdk_client is None:
                transport = DefaultHttpxClient(
                    timeout=self.timeout,
                    **httpx_proxy_kwargs(RESOURCE, **_proxy_settings()),
                )
                try:
                    self._sdk_client = OpenAI(
                        api_key=token, base_url=RESOURCE, max_retries=0, timeout=self.timeout,
                        http_client=transport,
                    )
                except BaseException:
                    transport.close()
                    raise
            return self._sdk_client

    def close(self) -> None:
        with self._client_lock:
            if self._closed:
                return
            self._closed = True
            client, self._sdk_client = self._sdk_client, None
        if client is not None:
            close = getattr(client, "close", None)
            if callable(close):
                close()

    def generate_chat(self, **kwargs):
        model = kwargs.get("model")
        if not isinstance(model, str) or not model:
            raise SubscriptionError("A ChatGPT subscription model must be selected.")
        messages = kwargs.get("messages", [])
        instructions = []
        context = []
        for item in messages:
            role = item.get("role")
            if role in {"system", "developer"}:
                instructions.append(str(item.get("content") or ""))
            elif role in {"user", "assistant"}:
                context.append({"role": role, "content": str(item.get("content") or "")})
            else:
                raise SubscriptionError("Unsupported SIWC message role.")
        if not context:
            raise SubscriptionError("SIWC request must contain a user message.")
        payload = {"model": model, "input": context, "store": False, "stream": True}
        if instructions:
            payload["instructions"] = "\n\n".join(instructions)
        request_format = kwargs.get("response_format") or {}
        if request_format.get("type") == "json_object":
            # The subscription endpoint checks the input messages even when
            # the separate instructions already describe the JSON format.
            if not any("json" in item["content"].casefold() for item in context):
                context.insert(0, {"role": "developer", "content": "Return a valid JSON object."})
            payload["text"] = {"format": {"type": "json_object"}}
        reasoning_effort = kwargs.get("reasoning_effort") or self.reasoning_effort
        if reasoning_effort:
            payload["reasoning"] = {"effort": reasoning_effort}
        plain_payload = payload
        with self._client_lock:
            # The request pool has charged this call. Use the plain request
            # when the stage has no spare slot for a compatibility retry.
            use_cache_controls = (
                not request_budget_exhausted() and model not in self._cache_controls_unsupported
            )
        if use_cache_controls:
            payload = dict(plain_payload)
            if instructions and _supports_prefix_breakpoints(model):
                # The default implicit cache may end after changing paper
                # text. A separate breakpoint lets later papers reuse only
                # the unchanged instructions, when the prefix is eligible.
                # No padding or extended retention is added.
                payload.pop("instructions", None)
                payload["input"] = [{"role": "developer", "content": [{
                    "type": "input_text", "text": "\n\n".join(instructions),
                    "prompt_cache_breakpoint": {"mode": "explicit"},
                }]}, *context]
            if isinstance(kwargs.get("prompt_cache_key"), str) and kwargs["prompt_cache_key"]:
                payload["prompt_cache_key"] = kwargs["prompt_cache_key"]
            options = kwargs.get("prompt_cache_options")
            if isinstance(options, dict):
                allowed = {}
                if options.get("mode") in {"implicit", "explicit"}:
                    allowed["mode"] = options["mode"]
                if options.get("ttl") in {"30m", "12h"}:
                    allowed["ttl"] = options["ttl"]
                if allowed:
                    # The pinned SDK predates these documented fields.
                    payload["extra_body"] = {"prompt_cache_options": allowed}
        # Never send temperature, top_p, background, user or other unsupported
        # Chat parameters in the subscription route.
        token = self._token_for_run()
        _assert_quota_available(self._account_id)
        client = self._client_for_run(token)
        chunks = []
        total = 0
        completed = False
        usage = None
        try:
            # Refresh authorization per request while retaining the HTTP
            # connection pool. Never mutate a shared client's api_key while
            # parallel paper requests may be building their headers.
            headers = {"Authorization": f"Bearer {token}"}
            try:
                response_stream = client.responses.create(**payload, extra_headers=headers)
            except Exception as exc:
                if payload == plain_payload or not _cache_controls_rejected(exc):
                    raise
                with self._client_lock:
                    self._cache_controls_unsupported.add(model)
                # Compatibility retries share the same request budget as
                # inference, and keep precisely the original instructions.
                client_for_budgeted_request(self)
                response_stream = client.responses.create(**plain_payload, extra_headers=headers)
            with response_stream as stream:
                for event in stream:
                    event_type = _event_attr(event, "type")
                    if event_type == "response.output_text.delta":
                        delta = _event_attr(event, "delta", "")
                        if isinstance(delta, str):
                            total += len(delta)
                            if total > 4_000_000:
                                raise SubscriptionError("SIWC response exceeded safety size limit.")
                            chunks.append(delta)
                    elif event_type == "error":
                        # Responses can fail before a response object exists.
                        # The SDK exposes the code directly on ResponseErrorEvent.
                        code = _event_attr(event, "code", "unknown_error")
                        raise _infer_error(str(code))
                    elif event_type == "response.failed":
                        error = _event_attr(_event_attr(event, "response"), "error")
                        code = _event_attr(error, "code", "unknown_error")
                        raise _infer_error(str(code))
                    elif event_type == "response.incomplete":
                        raise SubscriptionError("SIWC inference was incomplete.")
                    elif event_type == "response.completed":
                        completed = True
                        usage = _event_attr(_event_attr(event, "response"), "usage")
        except SubscriptionLimitError:
            _block_quota(self._account_id)
            raise
        except SubscriptionError:
            raise
        except LLMRequestBudgetExceeded:
            raise
        except Exception as exc:
            # Preserve failure metadata without echoing response bodies or
            # bearer credentials into logs or user-visible diagnostics.
            status = getattr(exc, "status_code", 0)
            if not isinstance(status, int):
                status = 0
            code = getattr(exc, "code", None)
            if not code:
                body = getattr(exc, "body", None)
                if isinstance(body, dict):
                    detail = body.get("error", {})
                    code = detail.get("code") if isinstance(detail, dict) else None
            if code or status:
                classified = _infer_error(str(code or ""), status)
                if isinstance(classified, SubscriptionLimitError):
                    _block_quota(self._account_id)
                raise classified from exc
            from openai import APIConnectionError, APITimeoutError
            if status >= 500 or isinstance(exc, (TimeoutError, ConnectionError, APIConnectionError, APITimeoutError)):
                raise SubscriptionTransientError("ChatGPT inference temporarily unavailable.") from exc
            raise SubscriptionError("ChatGPT subscription inference failed; check provider status.") from exc
        if not completed:
            raise SubscriptionTransientError("SIWC stream ended before response.completed.")
        text = "".join(chunks)
        if not text.strip():
            raise SubscriptionError("SIWC completed without output text.")
        return SimpleNamespace(
            model=model,
            choices=[SimpleNamespace(message=SimpleNamespace(content=text))],
            usage=usage,
        )

    def generate_responses(self, **kwargs):
        messages = []
        if kwargs.get("instructions"):
            messages.append({"role": "system", "content": kwargs["instructions"]})
        supplied = kwargs.get("input", "")
        if isinstance(supplied, list):
            messages.extend(supplied)
        else:
            messages.append({"role": "user", "content": supplied})
        request = {
            "model": kwargs["model"], "messages": messages,
        }
        if isinstance(kwargs.get("text"), dict):
            request["response_format"] = kwargs["text"].get("format")
        if isinstance(kwargs.get("reasoning"), dict):
            request["reasoning_effort"] = kwargs["reasoning"].get("effort")
        for key in ("prompt_cache_key", "prompt_cache_options"):
            if key in kwargs:
                request[key] = kwargs[key]
        chat = self.generate_chat(**request)
        return SimpleNamespace(output_text=chat.choices[0].message.content, usage=chat.usage)


def _discover_revocation_endpoint() -> str | None:
    """Follow OpenID discovery, never an arbitrary revocation URL."""
    try:
        response = requests.get(
            ISSUER + "/.well-known/openid-configuration",
            timeout=10, allow_redirects=False,
            **requests_proxy_kwargs(ISSUER + "/.well-known/openid-configuration", **_proxy_settings()),
        )
        if response.status_code != 200:
            return None
        url = response.json().get("revocation_endpoint")
    except (requests.RequestException, ValueError, AttributeError):
        return None
    if not isinstance(url, str):
        return None
    parsed = urlparse(url)
    try:
        port = parsed.port
    except ValueError:
        return None
    if (
        parsed.scheme != "https"
        or parsed.hostname != "auth.openai.com"
        or port not in (None, 443)
        or not parsed.path.startswith("/api/accounts/")
        or parsed.query
        or parsed.fragment
    ):
        return None
    return url


def disconnect(client_id: str | None = None) -> bool:
    """Revoke one registration without changing the selected account."""
    with locked_store():
        data = read_accounts()
        if client_id is None:
            account = selected_account(data)
        else:
            account = data["accounts"].get(client_id) if isinstance(client_id, str) else None
            if not isinstance(account, dict) or account.get("client_id") != client_id or not account.get("subject"):
                raise SubscriptionError("Unknown ChatGPT account registration.")
        token = account.get("refresh_token")
        revoked = False
        if token:
            try:
                endpoint = _discover_revocation_endpoint()
                if endpoint is None:
                    raise SubscriptionTransientError("OpenAI revocation endpoint is unavailable.")
                response = requests.post(
                    endpoint,
                    data={"token": token, "token_type_hint": "refresh_token",
                          "client_id": account["client_id"]},
                    timeout=15, allow_redirects=False,
                    **requests_proxy_kwargs(endpoint, **_proxy_settings()),
                )
                revoked = response.status_code == 200
            except (requests.RequestException, SubscriptionTransientError):
                pass
        account.update(access_token="", refresh_token="", id_token="", expires_at=0)
        write_accounts(data)
    return revoked


def select_account(client_id: str) -> dict:
    with locked_store():
        data = read_accounts()
        if not isinstance(client_id, str) or client_id not in data["accounts"]:
            raise SubscriptionError("Unknown ChatGPT account registration.")
        data["active"] = client_id
        write_accounts(data)
    return public_status()


def main() -> int:
    parser = argparse.ArgumentParser(description="Local OpenAI SIWC authorization for ArXiv Daily Researcher")
    sub = parser.add_subparsers(dest="command", required=True)
    auth = sub.add_parser("login", help="Authorize in a local system browser")
    auth.add_argument("--new-account", action="store_true")
    auth.add_argument("--no-browser", action="store_true")
    sub.add_parser("status")
    sub.add_parser("models")
    smoke = sub.add_parser("smoke", help="Run one consented live subscription Responses request")
    smoke.add_argument("--model", required=True, help="Visible model slug from the models command")
    sub.add_parser("disconnect")
    choose = sub.add_parser("select")
    choose.add_argument("client_id")
    args = parser.parse_args()
    try:
        if args.command == "login":
            result = login(new_account=args.new_account, no_browser=args.no_browser)
            print(json.dumps(result, indent=2))
        elif args.command == "status":
            print(json.dumps(public_status(), indent=2))
        elif args.command == "models":
            print(json.dumps(list_models(), indent=2))
        elif args.command == "smoke":
            models = [item["slug"] for item in list_models()]
            if args.model not in models:
                raise SubscriptionError("Model is not visible to the selected ChatGPT account.")
            print("Sending one stream request using your ChatGPT subscription allowance.")
            response = SIWCClient().generate_chat(
                model=args.model,
                messages=[{"role": "user", "content": "Reply with exactly: SIWC OK"}],
            )
            print("Completed subscription response: " + response.choices[0].message.content)
        elif args.command == "select":
            print(json.dumps(select_account(args.client_id), indent=2))
        elif args.command == "disconnect":
            confirmed = disconnect()
            print("Disconnected locally." + ("" if confirmed else " Remote revocation unconfirmed; disconnect in ChatGPT settings."))
        return 0
    except SubscriptionError as exc:
        print("Subscription authorization error: " + str(exc))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
