"""ASGI management application for ArXiv Daily Researcher.

All writes go through portable configuration helpers, the SQLite ledger, and
the Worker-owned trigger queue.  The browser service stays presentation-only.
"""

from __future__ import annotations

from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass, replace
from html import escape
from html.parser import HTMLParser
import hashlib
import hmac
import ipaddress
import json
import os
import re
import secrets
import sqlite3
import sys
import tempfile
import threading
import time
from urllib.parse import parse_qs, quote, unquote, urlsplit
from functools import lru_cache, partial
from pathlib import Path
from typing import Any, BinaryIO

from starlette import status
from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException
from starlette.middleware.gzip import GZipMiddleware
from starlette.requests import Request
from starlette.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response, StreamingResponse
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

_PROJECT_ROOT = Path(__file__).resolve().parents[2]
_SRC_ROOT = _PROJECT_ROOT / "src"
if str(_SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(_SRC_ROOT))

from modern_webui import backend, browser_sessions, log_content, mcp_control, mcp_gateway, report_archive  # noqa: E402
from modern_webui.auth import (  # noqa: E402
    Account,
    AuthConfig,
    _clear_attempts,
    _configured,
    _record_failed_attempt,
    _remaining_retry_seconds,
    account_is_owner,
    account_role,
    account_capabilities,
    account_session_marker,
    find_account,
    hash_password,
    read_auth_config,
    serialize_accounts,
    session_secret,
    validate_password,
    validate_username,
    verify_password_hash,
    verify_unknown_password,
)
from modern_webui.i18n import client_catalogue  # noqa: E402
from modern_webui.mcp_common import McpError  # noqa: E402
from utils.config_io import DEFAULT_ENV_PATH, read_env, write_env  # noqa: E402
from utils.secret_redaction import redact_credentials  # noqa: E402


STATIC_DIR = Path(__file__).resolve().parent / "static"
_MAX_JSON_BYTES = 1_000_000
_MAX_RESTORE_BYTES = backend.MAX_BACKUP_UPLOAD_BYTES
_ASSET_VERSION_TOKEN = "__ASSET_VERSION__"

# Every authenticated endpoint resolves the session against ``.env``.  On a
# slow volume that file read dominated small status polls, so keep the parsed
# values in-process and re-read only when the file signature changes.  Every
# write path (setup, account and settings saves) goes through ``write_env``'s
# atomic replacement, which changes the signature.  A replaced ``read_env``
# (tests or embedding layers) bypasses the cache and is honoured directly.
_ENV_CACHE_LOCK = threading.Lock()
_ENV_CACHE_SIGNATURE: tuple[int, int, int] | None = None
_ENV_CACHE_VALUES: dict[str, str] | None = None
_ORIGINAL_READ_ENV = read_env


def _cached_env() -> dict[str, str]:
    global _ENV_CACHE_SIGNATURE, _ENV_CACHE_VALUES
    if read_env is not _ORIGINAL_READ_ENV:
        return read_env()
    try:
        stat = DEFAULT_ENV_PATH.stat()
        signature: tuple[int, int, int] | None = (
            stat.st_mtime_ns,
            stat.st_size,
            stat.st_ino,
        )
    except OSError:
        signature = None
    with _ENV_CACHE_LOCK:
        if _ENV_CACHE_VALUES is not None and _ENV_CACHE_SIGNATURE == signature:
            return _ENV_CACHE_VALUES
    values = read_env()
    with _ENV_CACHE_LOCK:
        _ENV_CACHE_SIGNATURE = signature
        _ENV_CACHE_VALUES = values
    return values


class VersionedStaticFiles(StaticFiles):
    """Cache fingerprinted assets aggressively without pinning direct links."""

    async def get_response(self, path: str, scope: Any) -> Response:
        response = await super().get_response(path, scope)
        if Path(path).parts[:2] == ("vendor", "katex") and response.status_code in (
            status.HTTP_200_OK, status.HTTP_304_NOT_MODIFIED,
        ):
            # Preview frames have opaque origins. Only the public, versioned
            # KaTeX resources need cross-origin access for their web fonts.
            response.headers["Access-Control-Allow-Origin"] = "*"
            response.headers["Cache-Control"] = "public, max-age=31536000, immutable"
        elif response.status_code == status.HTTP_200_OK:
            # The SPA document injects a file fingerprint into its static
            # asset URLs. A direct asset URL remains revalidatable for operators and
            # tests, while a fingerprinted URL avoids repeat transfers over a
            # LAN or Tailscale connection.
            query = scope.get("query_string", b"")
            response.headers["Cache-Control"] = (
                "public, max-age=31536000, immutable"
                if b"v=" in query
                else "no-cache"
            )
        return response


_SHELL_ASSET_NAMES = (
    "app.css", "report-preview.js", "app.js", "app-en.js", "mcp.js", "log-viewer.js", "log-worker.js", "icon.svg", "favicon-32.png",
)
_SHELL_CACHE_LOCK = threading.Lock()
_SHELL_CACHE: tuple[tuple[Any, ...], str] | None = None


def _static_signature(path: Path) -> tuple[int, int] | None:
    try:
        stat = path.stat()
    except OSError:
        return None
    return (stat.st_mtime_ns, stat.st_size)


def _frontend_asset_version() -> str:
    """Return a cheap content-change token for the SPA entry assets."""

    parts: list[str] = []
    for name in _SHELL_ASSET_NAMES:
        signature = _static_signature(STATIC_DIR / name)
        if signature is None:
            # A development edit can briefly race with a request.  The HTML
            # still loads normally and the next refresh gets the new token.
            parts.append("missing")
        else:
            parts.append(f"{signature[0]:x}-{signature[1]:x}")
    return ".".join(parts)


def _shell_body() -> str:
    """Return the SPA shell with its fingerprinted asset URLs.

    The document and the entry asset signatures were re-read on every page
    load, in the event loop.  The rendered body only changes when one of those
    files changes, so cache it behind the same signatures.
    """

    global _SHELL_CACHE
    index_path = STATIC_DIR / "index.html"
    signature = (
        _static_signature(index_path),
        *(_static_signature(STATIC_DIR / name) for name in _SHELL_ASSET_NAMES),
    )
    with _SHELL_CACHE_LOCK:
        cached = _SHELL_CACHE
    if cached is not None and cached[0] == signature and signature[0] is not None:
        return cached[1]
    html = index_path.read_text(encoding="utf-8")
    body = html.replace(_ASSET_VERSION_TOKEN, _frontend_asset_version())
    with _SHELL_CACHE_LOCK:
        _SHELL_CACHE = (signature, body)
    return body


async def _blocking_call(function: Any, /, *args: Any, **kwargs: Any) -> Any:
    """Run legacy synchronous storage/network helpers outside Uvicorn's loop.

    The UI deliberately shares the existing backend helpers.  Those helpers
    perform SQLite access, report-directory walks, file writes and
    occasional network connection tests synchronously.  Calling them directly
    from an ``async`` endpoint blocks every other request served by this
    process, which made the lightweight UI feel less responsive than expected.
    """

    if kwargs:
        function = partial(function, *args, **kwargs)
        return await run_in_threadpool(function)
    return await run_in_threadpool(function, *args)


class _TemporaryBackupFileResponse(FileResponse):
    """Remove a generated export even when delivery stops before completion."""

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            Path(self.path).unlink(missing_ok=True)


_AUTH_CACHE_LOCK = threading.Lock()
_AUTH_CACHE_ENV: dict[str, str] | None = None
_AUTH_CACHE_CONFIG: Any | None = None


def _auth_config():
    """Return the parsed account registry, cached until ``.env`` changes.

    Every authenticated endpoint decodes the base64 registry and rebuilds its
    account objects on each request, including five-second status polls.  The
    Key the parsed result to the exact environment snapshot. Re-statting the
    file after reading could associate old accounts with a newly saved file
    and keep a changed password or removed account active indefinitely.
    A replaced ``read_env`` (tests or embedding layers)
    bypasses this cache so a patched value is honoured immediately.
    """
    global _AUTH_CACHE_ENV, _AUTH_CACHE_CONFIG
    if read_env is not _ORIGINAL_READ_ENV:
        return read_auth_config(read_env())
    values = _cached_env()
    with _AUTH_CACHE_LOCK:
        if _AUTH_CACHE_CONFIG is not None and _AUTH_CACHE_ENV is values:
            return _AUTH_CACHE_CONFIG
    config = read_auth_config(values)
    with _AUTH_CACHE_LOCK:
        _AUTH_CACHE_ENV = values
        _AUTH_CACHE_CONFIG = config
    return config


def _session_secret() -> str:
    return session_secret(_auth_config())


def _session_revocations_path() -> Path:
    return backend.DEFAULT_CONFIG_PATH.parent / ".webui-session-revocations.sqlite"


def _start_browser_session(request: Request, account: Account) -> None:
    request.session.clear()
    request.session.update(
        username=account.username, account_marker=account_session_marker(account),
        last_activity=time.time(), session_id=secrets.token_hex(16),
    )


def _modern_session_authenticated(request: Request, config: Any | None = None) -> bool:
    """Check a browser session against an optionally preloaded auth config."""
    if config is None:
        config = _auth_config()
    if not config.enabled:
        return True
    if not _configured(config):
        return False
    username = request.session.get("username")
    last_activity = request.session.get("last_activity")
    now = time.time()
    # An invalid request may finish after the browser signs in again. Keep
    # rejection side-effect free so its response cannot clear the new cookie.
    if not isinstance(last_activity, (int, float)) or now - last_activity > config.session_timeout_minutes * 60:
        return False
    account = find_account(config, username)
    if account is None:
        return False
    marker = request.session.get("account_marker")
    if not isinstance(marker, str) or marker != account_session_marker(account):
        return False
    if browser_sessions.is_revoked(_session_revocations_path(), request.session.get("session_id")):
        return False
    request.session["last_activity"] = now
    return True


def _require_session(request: Request, config: AuthConfig | None = None) -> None:
    if config is None:
        config = _auth_config()
    if not config.enabled:
        return
    if not _configured(config):
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="管理员账户尚未初始化。",
        )
    if not _modern_session_authenticated(request, config):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="请先登录。")
    capabilities = _capabilities(request, config)
    path = request.url.path
    if not capabilities["configure"]:
        readable = {
            "/api/settings", "/api/version", "/api/reports", "/api/papers",
            "/api/favorites", "/api/learned-preferences", "/api/analytics", "/api/accounts",
        }
        if request.method not in {"GET", "HEAD"} or not (
            path in readable or path.startswith(("/api/reports/", "/api/papers/", "/reports/"))
        ):
            raise HTTPException(status_code=403, detail="访客只能查看报告及个人面板选项。")
    if not capabilities["manage_env"] and (
        path == "/api/webdav" or path.startswith((
            "/api/connections/", "/api/notifications/", "/api/llm/providers/", "/api/subscriptions/",
        ))
    ):
        raise HTTPException(status_code=403, detail="此操作需要高级用户或管理员权限。")


def _capabilities(request: Request, config: Any | None = None) -> dict[str, bool]:
    config = config or _auth_config()
    if not config.enabled:
        return {key: key not in {"manage_roles", "manage_accounts", "create_accounts", "download_config"}
                for key in ("configure", "manage_env", "manage_roles", "manage_accounts", "create_accounts", "download_config")}
    account = find_account(config, request.session.get("username"))
    return account_capabilities(account)


def _require_capability(request: Request, capability: str, config: Any | None = None) -> None:
    if not _capabilities(request, config).get(capability, False):
        raise HTTPException(status_code=403, detail="当前账户没有执行此操作的权限。")


def _settings_authority(config: AuthConfig, account: Account | None) -> str:
    if not config.enabled:
        return "local"
    return hashlib.sha256(f"adr-webui-settings:{account_session_marker(account)}".encode()).hexdigest() if account else ""


def _require_settings_authority(request: Request, config: AuthConfig) -> None:
    expected = request.headers.get("x-adr-settings-authority")
    if expected is None:
        return
    account = find_account(config, request.session.get("username")) if config.enabled else None
    actual = _settings_authority(config, account)
    if not actual or not hmac.compare_digest(expected.encode(), actual.encode()):
        raise HTTPException(status_code=401, detail="配置编辑账户已变更，请重新登录。")


def _settings_response(
    request: Request,
    result: dict[str, Any] | None = None,
    *,
    capabilities: dict[str, bool] | None = None,
) -> dict[str, Any]:
    if capabilities is None:
        capabilities = _capabilities(request)
    if not capabilities["configure"]:
        result = {"current_version": backend.updater._get_local_version(), "config": {}, "env": {}, "secrets": {}}
    elif result is None:
        from modern_webui.mcp_config import config_revision

        for _ in range(3):
            revision = config_revision()
            current = backend.public_settings()
            if revision == config_revision():
                result = {**current, "config_revision": revision}
                break
        else:
            raise backend.ModernWebUIError("配置正在变动，请重新加载设置。")
    result = dict(result)
    if not capabilities["manage_env"]:
        result["env"] = {}
    result["capabilities"] = capabilities
    return result


def _actor(request: Request) -> str:
    config = _auth_config()
    if not config.enabled:
        return "local"
    username = request.session.get("username")
    if not isinstance(username, str) or find_account(config, username) is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="请先登录。")
    return username


def _require_owner(request: Request) -> tuple[str, Any]:
    actor = _actor(request)
    config = _auth_config()
    if not account_is_owner(config, actor):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="只有账户所有者可以管理账户。")
    return actor, config


async def _bounded_body(request: Request, *, limit: int) -> bytes:
    """Read a request body under a hard byte budget.

    ``Content-Length`` is inspected first for a cheap early rejection, but a
    chunked upload carries no such header.  The stream is therefore accumulated
    incrementally and abandoned as soon as the limit is crossed, so an
    oversized body can never be fully buffered in server memory.
    """
    header = request.headers.get("content-length")
    if header:
        try:
            declared = int(header)
        except ValueError:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="请求长度无效。") from None
        if declared > limit:
            raise HTTPException(status_code=status.HTTP_413_CONTENT_TOO_LARGE, detail="请求内容过大。")
    chunks: list[bytes] = []
    total = 0
    async for chunk in request.stream():
        total += len(chunk)
        if total > limit:
            raise HTTPException(status_code=status.HTTP_413_CONTENT_TOO_LARGE, detail="请求内容过大。")
        chunks.append(chunk)
    return b"".join(chunks)


async def _payload(
    request: Request, *, limit: int = _MAX_JSON_BYTES, allow_empty: bool = False,
) -> dict[str, Any]:
    raw = await _bounded_body(request, limit=limit)
    if allow_empty and not raw:
        return {}
    try:
        value = json.loads(raw)
    except (TypeError, ValueError, json.JSONDecodeError):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="请求必须是 JSON 对象。") from None
    if not isinstance(value, dict):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="请求必须是 JSON 对象。")
    return value


async def _optional_payload(request: Request) -> dict[str, Any]:
    """Keep legacy POST endpoints usable when they intentionally send no body."""

    return await _payload(request, allow_empty=True)


def _safe_error(exc: Exception) -> HTTPException:
    if isinstance(exc, backend.DatabaseUnavailableError):
        return HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc))
    if isinstance(exc, backend.ModernWebUIError):
        return HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))
    return HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="请求未完成，请查看系统日志。")


async def health(_request: Request) -> Response:
    return Response("ok", media_type="text/plain")


@lru_cache(maxsize=1)
def _translation_representation() -> tuple[bytes, str]:
    content = JSONResponse({"items": client_catalogue()}).body
    return content, f'"{hashlib.sha256(content).hexdigest()}"'


async def translations_get(request: Request) -> Response:
    """Expose the shared static catalogue before sign-in and revalidate it."""

    content, tag = _translation_representation()
    headers = {"Cache-Control": "private, no-cache", "ETag": f"W/{tag}"}
    requested = request.headers.get("if-none-match", "").split(",")
    if any(item.strip().removeprefix("W/") in {tag, "*"} for item in requested):
        return Response(status_code=304, headers=headers)
    return Response(content, media_type="application/json", headers=headers)


def _env_flag(values: dict[str, str], key: str, *, default: bool = False) -> bool:
    value = values.get(key)
    if value is None:
        return default
    return str(value).strip().lower() in {"1", "true", "yes", "on"}


def _guest_registration_enabled() -> bool:
    return _env_flag(_cached_env(), "WEBUI_GUEST_REGISTRATION_ENABLED")


def _direct_loopback_request(request: Request) -> bool:
    host = request.client.host if request.client else ""
    try:
        loopback = ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False
    # A local reverse proxy makes every remote client look like loopback. Its
    # forwarding headers therefore select the same token-required path.
    forwarded = any(request.headers.get(name) for name in ("forwarded", "x-forwarded-for", "x-real-ip"))
    return loopback and not forwarded


def _require_setup_access(request: Request, payload: dict[str, Any]) -> None:
    expected = str(_cached_env().get("WEBUI_SETUP_TOKEN") or "").strip()
    if not expected and _direct_loopback_request(request):
        return
    if len(expected) < 32:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="远程或反向代理初始化需要先在 .env 配置至少 32 位的 WEBUI_SETUP_TOKEN。",
        )
    provided = str(payload.get("setup_token") or "").strip()
    if len(provided) > 1024 or not hmac.compare_digest(provided.encode("utf-8"), expected.encode("utf-8")):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="初始化令牌不正确。")


async def auth_status(request: Request) -> JSONResponse:
    config = _auth_config()
    configured = _configured(config) if config.enabled else True
    authenticated = _modern_session_authenticated(request, config) if configured else False
    account = find_account(config, request.session.get("username")) if authenticated else None
    capabilities = _capabilities(request, config) if authenticated else account_capabilities(None)
    response = {
        "enabled": config.enabled, "configured": configured, "authenticated": authenticated,
        "username": account.username if account else None,
        "role": account_role(account) if account else None,
        "capabilities": capabilities,
        "session_timeout_minutes": config.session_timeout_minutes,
        "guest_registration": bool(config.enabled and configured and _guest_registration_enabled()),
    }
    if authenticated and capabilities["configure"]:
        response["settings_authority"] = _settings_authority(config, account)
    bootstrap = request.headers.get("x-adr-bootstrap")
    if authenticated and bootstrap in {"settings", "daily"}:
        try:
            response["settings"] = await _blocking_call(
                _settings_response, request, capabilities=capabilities
            )
        except Exception as exc:
            raise _safe_error(exc) from exc
        if bootstrap == "daily" and capabilities["configure"]:
            try:
                response["daily_status"] = await _blocking_call(backend.run_status, "daily")
            except Exception:
                # Leave the first daily render to the normal status endpoint,
                # which can display an inline error without hiding navigation.
                pass
    return JSONResponse(response, headers={"Cache-Control": "private, no-store"})


async def register_guest(request: Request) -> JSONResponse:
    payload = await _payload(request, limit=4096)
    username = str(payload.get("username") or "").strip()
    if message := validate_username(username):
        raise HTTPException(status_code=400, detail=message)
    if payload.get("role", "guest") != "guest" or payload.get("is_owner"):
        raise HTTPException(status_code=403, detail="注册账户只能是访客。")
    def register():
        with backend.settings_write_lock(backend.DEFAULT_CONFIG_PATH):
            values = read_env()
            config = read_auth_config(values)
            if not config.enabled or not _configured(config):
                raise HTTPException(status_code=403, detail="请先初始化管理员账户。")
            if not _env_flag(values, "WEBUI_GUEST_REGISTRATION_ENABLED"):
                raise HTTPException(status_code=403, detail="公开访客注册已关闭；请由现有账户创建访客。")
            if find_account(config, username):
                raise HTTPException(status_code=409, detail="该用户名已经存在。")
            if len(config.accounts) >= 20:
                raise HTTPException(status_code=400, detail="账户数量已达到上限。")
            account = Account(username, "", role="guest", authorization_version=secrets.token_hex(16))
            _persist_accounts((*config.accounts, account), values=values)
            return account
    account = await _blocking_call(register)
    _start_browser_session(request, account)
    return JSONResponse({"ok": True, "role": "guest"})


async def setup_account(request: Request) -> JSONResponse:
    payload = await _payload(request)
    config = _auth_config()
    if config.enabled and _configured(config):
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="管理员账户已经初始化。")
    _require_setup_access(request, payload)
    if str(payload.get("action") or "") == "skip":
        await _blocking_call(_initialize_accounts, None)
        request.session.clear()
        return JSONResponse({"ok": True, "enabled": False})
    username = str(payload.get("username") or "").strip()
    password = str(payload.get("password") or "")
    confirmation = str(payload.get("password_confirmation") or "")
    if message := validate_username(username):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=message)
    if message := validate_password(password):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=message)
    if password != confirmation:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="两次输入的密码不一致。")
    owner = await _blocking_call(lambda: Account(username, hash_password(password), is_owner=True))
    await _blocking_call(_initialize_accounts, owner)
    _start_browser_session(request, owner)
    return JSONResponse({"ok": True, "configured": True})


async def login(request: Request) -> JSONResponse:
    payload = await _payload(request)
    username = str(payload.get("username") or "")[:64].strip()
    password = str(payload.get("password") or "")[:512]
    config = _auth_config()
    if not config.enabled:
        request.session.clear()
        request.session["username"] = "local"
        request.session["last_activity"] = time.time()
        return JSONResponse({"ok": True})
    if not _configured(config):
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="请先初始化管理员账户。")
    remaining = _remaining_retry_seconds(username or config.username)
    if remaining:
        raise HTTPException(status_code=status.HTTP_429_TOO_MANY_REQUESTS, detail=f"登录尝试过于频繁，请在 {remaining} 秒后重试。")
    account = find_account(config, username)
    password_ok = bool(account and account_role(account) == "guest")
    if account and account_role(account) != "guest":
        password_ok = await _blocking_call(verify_password_hash, account.password_hash, password)
    elif account is None:
        await _blocking_call(verify_unknown_password, password)
    if account is None or password_ok is not True:
        _record_failed_attempt(username or config.username)
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="用户名或密码错误。")
    _clear_attempts(account.username)
    _start_browser_session(request, account)
    return JSONResponse({"ok": True, "username": account.username})


async def logout(request: Request) -> Response:
    try:
        await _blocking_call(browser_sessions.revoke, _session_revocations_path(), request.session.get("session_id"))
    except (OSError, sqlite3.Error) as exc:
        raise HTTPException(status_code=503, detail="暂时无法退出登录，请重试。") from exc
    request.session.clear()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


async def settings_get(request: Request) -> JSONResponse:
    config = _auth_config()
    _require_settings_authority(request, config)
    _require_session(request, config)
    return JSONResponse(await _blocking_call(_settings_response, request, capabilities=_capabilities(request, config)))


async def version_get(request: Request) -> JSONResponse:
    _require_session(request)
    return JSONResponse(await _blocking_call(backend.version_status))


def _require_subscriber_owner_if_needed(
    request: Request, proposed_env: Any = None, proposed_config: Any = None
) -> None:
    """Require credential access when probing saved or proposed subscriptions."""
    current = _cached_env()
    proposed = proposed_env if isinstance(proposed_env, dict) else {}
    keys = ("CHEAP_LLM__AUTH_MODE", "SMART_LLM__AUTH_MODE")
    subscription = any(
        str(current.get(key, "api_key")).strip().lower() == "subscription"
        or str(proposed.get(key, "api_key")).strip().lower() == "subscription"
        for key in keys
    )
    current_workspace = backend.flat_config().get("llm_workspace")
    proposed_workspace = proposed_config.get("llm_workspace") if isinstance(proposed_config, dict) else None
    for workspace in (current_workspace, proposed_workspace):
        if isinstance(workspace, dict) and isinstance(workspace.get("roles"), dict):
            subscription = subscription or any(
                isinstance(role, dict) and role.get("auth_mode") == "subscription"
                for role in workspace["roles"].values()
            )
    # Model preferences belong to registrations even when neither model role
    # currently uses that subscription.
    if isinstance(proposed_config, dict) and "llm_workspace" in proposed_config:
        previous_models = current_workspace.get("subscription_models", {}) if isinstance(current_workspace, dict) else {}
        proposed_models = proposed_workspace.get("subscription_models", {}) if isinstance(proposed_workspace, dict) else {}
        subscription = subscription or proposed_models != previous_models
    if subscription:
        _require_subscription_owner(request)


async def settings_put(request: Request) -> JSONResponse:
    from modern_webui.mcp_config import config_revision, reconcile_config_receipts

    config = _auth_config()
    _require_settings_authority(request, config)
    _require_session(request, config)
    payload = await _payload(request)
    def save():
        # Role changes and settings writes share a transaction. A queued save
        # must recheck the current role before it changes configuration.
        with backend.settings_write_lock(backend.DEFAULT_CONFIG_PATH):
            current_auth = _auth_config()
            _require_settings_authority(request, current_auth)
            _require_session(request, current_auth)
            _require_capability(request, "configure", current_auth)
            if "expected_revision" in payload and payload["expected_revision"] != config_revision():
                raise HTTPException(status_code=409, detail="配置已在其他会话更新，请重新加载后保存。")
            capabilities = _capabilities(request, current_auth)
            manage_env = capabilities["manage_env"]
            if not manage_env:
                incoming = payload.get("config")
                if payload.get("env") or payload.get("clear_env"):
                    raise HTTPException(status_code=403, detail="普通用户不能修改环境配置。")
                previous = backend.public_settings()["config"].get("llm_workspace")
                if isinstance(incoming, dict) and "llm_workspace" in incoming and incoming["llm_workspace"] != previous:
                    raise HTTPException(status_code=403, detail="普通用户不能修改模型供应商或身份配置。")
            reconcile_config_receipts()
            result = backend._save_settings_locked(
                payload.get("config"), payload.get("env"), payload.get("clear_env"),
                allow_env_changes=manage_env,
            )
            return _settings_response(request, {**result, "config_revision": config_revision()}, capabilities=capabilities)
    try:
        result = await _blocking_call(save)
    except HTTPException:
        raise
    except Exception as exc:
        raise _safe_error(exc) from exc
    return JSONResponse(result)


def _mcp_account(request: Request) -> Account:
    config = _auth_config()
    _require_session(request, config)
    account = find_account(config, request.session.get("username")) if config.enabled else None
    if account is None or not account_capabilities(account)["configure"]:
        raise HTTPException(status_code=403, detail="请使用管理员、高级用户或普通用户账户登录 MCP。")
    return account


async def mcp_status_get(request: Request) -> JSONResponse:
    account = _mcp_account(request)
    language = request.query_params.get("lang", "zh")

    def status_payload():
        scopes = mcp_control.account_scopes(account)
        enabled, tokens = mcp_control.status(account, scopes)
        return {
            "enabled": enabled,
            "endpoint": mcp_gateway.ENDPOINT,
            "scopes": mcp_control.scope_catalog(language, scopes),
            "tools": mcp_gateway.tool_catalog(language, scopes),
            "tokens": tokens,
            "owner": account.is_owner,
        }

    try:
        result = await _blocking_call(status_payload)
    except Exception as exc:
        raise _safe_error(exc) from exc
    return JSONResponse(result, headers={"Cache-Control": "private, no-store"})


async def _mcp_manage(request: Request, action: Callable[[Account], dict]) -> JSONResponse:
    origin = request.headers.get("origin")
    if origin is not None:
        try:
            parsed = urlsplit(origin)
            same_origin = (
                parsed.scheme in {"http", "https"}
                and parsed.netloc.lower() == request.headers.get("host", "").lower()
                and not (parsed.path or parsed.query or parsed.fragment or parsed.username)
            )
        except ValueError:
            same_origin = False
        if not same_origin:
            raise HTTPException(status_code=403, detail="MCP 设置只能从当前 WebUI 修改。")

    def mutate():
        with backend.settings_write_lock(backend.DEFAULT_CONFIG_PATH):
            return action(_mcp_account(request))

    try:
        result = await _blocking_call(mutate)
    except HTTPException:
        raise
    except McpError as exc:
        status_code = 403 if exc.code == "FORBIDDEN_SCOPE" else 400
        raise HTTPException(status_code=status_code, detail=str(exc)) from None
    except Exception as exc:
        raise _safe_error(exc) from exc
    return JSONResponse(result, headers={"Cache-Control": "private, no-store"})


async def mcp_settings_post(request: Request) -> JSONResponse:
    payload = await _payload(request, limit=4096)
    enabled = payload.get("enabled")
    if type(enabled) is not bool:
        raise HTTPException(status_code=400, detail="MCP 启用状态必须是开关值。")

    def update(account):
        if not account.is_owner:
            raise HTTPException(status_code=403, detail="只有管理员可以启停 MCP 服务。")
        mcp_control.set_enabled(enabled)
        return {"enabled": enabled}

    return await _mcp_manage(request, update)


async def mcp_tokens_post(request: Request) -> JSONResponse:
    payload = await _payload(request, limit=4096)
    return await _mcp_manage(request, lambda account: mcp_control.issue(account, payload))


async def mcp_tokens_delete(request: Request) -> JSONResponse:
    def revoke(account):
        mcp_control.revoke(account, request.path_params["token_id"])
        return {"ok": True}

    return await _mcp_manage(request, revoke)


async def restart_worker(request: Request) -> JSONResponse:
    _require_session(request)
    try:
        await _blocking_call(backend.request_worker_restart)
    except Exception as exc:
        raise _safe_error(exc) from exc
    return JSONResponse({"ok": True})


async def status_get(request: Request) -> JSONResponse:
    _require_session(request)
    kind = request.path_params.get("kind", "daily")
    if kind not in {"daily", "past", "trend", "history", "zotero"}:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="未知状态页面。")
    try:
        return JSONResponse(await _blocking_call(backend.run_status, kind))
    except Exception as exc:
        raise _safe_error(exc) from exc


async def daily_status(request: Request) -> JSONResponse:
    _require_session(request)
    try:
        return JSONResponse(await _blocking_call(backend.run_status, "daily"))
    except Exception as exc:
        raise _safe_error(exc) from exc


async def clear_stale_triggers(request: Request) -> JSONResponse:
    _require_session(request)
    try:
        return JSONResponse(await _blocking_call(backend.clear_stale_triggers))
    except Exception as exc:
        raise _safe_error(exc) from exc


async def start_task(request: Request) -> JSONResponse:
    _require_session(request)
    mode = request.path_params.get("mode", "")
    payload = await _payload(request)
    try:
        return JSONResponse(await _blocking_call(backend.enqueue_task, mode, payload.get("args")))
    except Exception as exc:
        raise _safe_error(exc) from exc


async def daily_start(request: Request) -> JSONResponse:
    _require_session(request)
    try:
        return JSONResponse(await _blocking_call(backend.enqueue_task, "daily_research"))
    except Exception as exc:
        raise _safe_error(exc) from exc


async def stop_tasks(request: Request) -> JSONResponse:
    _require_session(request)
    payload = await _optional_payload(request)
    # ``/api/daily/stop`` predates scoped controls. Keep its intuitive
    # compatibility meaning while the generic endpoint receives the exact
    # status-card scope from the modern client.
    kind = payload.get("kind")
    if kind is None and request.url.path.endswith("/daily/stop"):
        kind = "daily"
    try:
        pids = await _blocking_call(backend.stop_active_tasks, kind)
    except Exception as exc:
        raise _safe_error(exc) from exc
    return JSONResponse({"ok": True, "pids": pids})


async def history_get(request: Request) -> JSONResponse:
    _require_session(request)
    try:
        return JSONResponse(await _blocking_call(backend.history_status))
    except Exception as exc:
        raise _safe_error(exc) from exc


async def history_retry(request: Request) -> JSONResponse:
    _require_session(request)
    try:
        return JSONResponse(
            await _blocking_call(backend.retry_history_task, request.path_params.get("request_id", ""))
        )
    except Exception as exc:
        raise _safe_error(exc) from exc


async def migrate_supplement_reports(request: Request) -> JSONResponse:
    _require_session(request)
    try:
        return JSONResponse(await _blocking_call(backend.migrate_supplement_reports))
    except Exception as exc:
        raise _safe_error(exc) from exc


async def papers_get(request: Request) -> JSONResponse:
    _require_session(request)
    filters = {key: value for key, value in request.query_params.items()}
    try:
        return JSONResponse(await _blocking_call(backend.paper_search, filters))
    except Exception as exc:
        raise _safe_error(exc) from exc


async def paper_detail_get(request: Request) -> JSONResponse:
    _require_session(request)
    try:
        paper = await _blocking_call(
            backend.paper_detail,
            request.path_params["entity_id"],
            request.query_params.get("source", ""),
            request.query_params.get("paper_id", ""),
        )
    except Exception as exc:
        raise _safe_error(exc) from exc
    if paper is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="这篇论文已变更，请重新检索。")
    return JSONResponse(paper)


async def favorites_get(request: Request) -> JSONResponse:
    _require_session(request)
    try:
        offset = int(request.query_params.get("offset", 0))
        limit = int(request.query_params.get("limit", 50))
    except ValueError as exc:
        raise _safe_error(backend.ModernWebUIError("收藏分页参数无效。")) from exc
    try:
        return JSONResponse(await _blocking_call(
            backend.preferences_summary, liked_offset=offset, liked_limit=limit
        ))
    except Exception as exc:
        raise _safe_error(exc) from exc


async def favorites_collect(request: Request) -> JSONResponse:
    _require_session(request)
    try:
        return JSONResponse(await _blocking_call(backend.collect_qualified_favorites))
    except Exception as exc:
        raise _safe_error(exc) from exc


async def preference_put(request: Request) -> JSONResponse:
    _require_session(request)
    payload = await _payload(request)
    try:
        return JSONResponse(await _blocking_call(backend.set_preference, payload))
    except Exception as exc:
        raise _safe_error(exc) from exc


async def learned_get(request: Request) -> JSONResponse:
    _require_session(request)
    return JSONResponse(await _blocking_call(backend.learned_preference_terms))


async def zotero_libraries_get(request: Request) -> JSONResponse:
    _require_session(request)
    try:
        return JSONResponse(await _blocking_call(
            backend.zotero_libraries, force_refresh=request.query_params.get("refresh") == "true",
        ))
    except Exception as exc:
        raise _safe_error(exc) from exc


async def zotero_selected_collections_get(request: Request) -> JSONResponse:
    _require_session(request)
    try:
        return JSONResponse(await _blocking_call(backend.zotero_selected_collections))
    except Exception as exc:
        raise _safe_error(exc) from exc


async def zotero_save_report_paper_post(request: Request) -> JSONResponse:
    _require_session(request)
    payload = await _payload(request)
    try:
        return JSONResponse(await _blocking_call(
            backend.save_report_paper,
            payload.get("report_token"), payload.get("source"), payload.get("paper_id"),
            card_token=payload.get("card_token"),
        ))
    except Exception as exc:
        raise _safe_error(exc) from exc


async def zotero_collections_get(request: Request) -> JSONResponse:
    _require_session(request)
    try:
        return JSONResponse(await _blocking_call(
            backend.zotero_collections,
            request.query_params.get("kind"), request.query_params.get("library_id"),
            force_refresh=request.query_params.get("refresh") == "true",
        ))
    except Exception as exc:
        raise _safe_error(exc) from exc


async def zotero_sync_status_get(request: Request) -> JSONResponse:
    _require_session(request)
    try:
        return JSONResponse(await _blocking_call(backend.zotero_sync_task_status))
    except Exception as exc:
        raise _safe_error(exc) from exc


async def keyword_library_get(request: Request) -> JSONResponse:
    _require_session(request)
    params = request.query_params
    try:
        return JSONResponse(await _blocking_call(
            backend.keyword_library,
            source=params.get("source"),
            term_type=params.get("term_type"),
            query=params.get("q", ""),
            page=params.get("page", "1"),
            page_size=params.get("page_size", "50"),
        ))
    except Exception as exc:
        raise _safe_error(exc) from exc


async def keyword_library_status_get(request: Request) -> JSONResponse:
    _require_session(request)
    try:
        return JSONResponse(await _blocking_call(backend.keyword_library_availability))
    except Exception as exc:
        raise _safe_error(exc) from exc


async def extracted_keywords_get(request: Request) -> JSONResponse:
    _require_session(request)
    return JSONResponse({"items": await _blocking_call(backend.extracted_keywords)})


async def trend_templates_get(request: Request) -> JSONResponse:
    _require_session(request)
    return JSONResponse({"items": await _blocking_call(backend.list_trend_prompt_templates)})


async def trend_templates_put(request: Request) -> JSONResponse:
    _require_session(request)
    payload = await _payload(request)
    options = {"previous_name": payload["previous_name"]} if "previous_name" in payload else {}
    try:
        return JSONResponse(
            {
                "items": await _blocking_call(
                    backend.save_trend_prompt_template, payload.get("name"), payload.get("text"), **options
                )
            }
        )
    except Exception as exc:
        raise _safe_error(exc) from exc


async def trend_templates_delete(request: Request) -> JSONResponse:
    _require_session(request)
    payload = await _payload(request)
    try:
        return JSONResponse(
            {"items": await _blocking_call(backend.delete_trend_prompt_template, payload.get("name"))}
        )
    except Exception as exc:
        raise _safe_error(exc) from exc


async def diagnostics_get(request: Request) -> JSONResponse:
    _require_session(request)
    params = request.query_params
    raw_days = params.get("days", "7")
    try:
        days = None if raw_days == "all" else int(raw_days)
        sections = params.getlist("section") or None
        paging = {}
        if "run_limit" in params or "run_offset" in params:
            try:
                paging = {
                    "run_limit": int(params.get("run_limit", "5")),
                    "run_offset": int(params.get("run_offset", "0")),
                }
            except ValueError as exc:
                raise backend.ModernWebUIError("运行诊断分页参数无效。") from exc
        return JSONResponse(await _blocking_call(backend.diagnostics, days, sections=sections, **paging))
    except Exception as exc:
        raise _safe_error(exc) from exc


async def analytics_get(request: Request) -> JSONResponse:
    _require_session(request)
    try:
        return JSONResponse(
            await _blocking_call(
                backend.analytics,
                request.query_params.get("range", "30d"),
                request.query_params.get("date_from"),
                request.query_params.get("date_to"),
            )
        )
    except Exception as exc:
        raise _safe_error(exc) from exc


async def analytics_import_history(request: Request) -> JSONResponse:
    _require_session(request)
    try:
        return JSONResponse(
            await _blocking_call(backend.import_historical_report_token_usage)
        )
    except Exception as exc:
        raise _safe_error(exc) from exc


async def reports_get(request: Request) -> JSONResponse:
    _require_session(request)
    show_non_arxiv = request.query_params.get("non_arxiv") == "1"
    refresh = request.query_params.get("refresh") == "1"
    params = request.query_params
    selected = params.get("selected", "")
    if params.get("paged") == "1" or any(key in params for key in ("group_limit", "group", "cursor")):
        try:
            group_limit = int(params["group_limit"]) if "group_limit" in params else None
            offset = int(params.get("offset", "0"))
            limit = int(params.get("limit", "100"))
        except ValueError as exc:
            raise _safe_error(backend.ModernWebUIError("报告分页参数无效。")) from exc
        try:
            selection = {"selected": selected} if selected else {}
            return JSONResponse(await _blocking_call(
                backend.report_directory_page,
                show_non_arxiv,
                group_limit=group_limit,
                group=params.get("group", ""),
                offset=offset,
                cursor=params.get("cursor", ""),
                limit=limit,
                refresh=refresh,
                **selection,
            ))
        except Exception as exc:
            raise _safe_error(exc) from exc
    if selected:
        try:
            return JSONResponse(await _blocking_call(backend.report_directory_selection, show_non_arxiv, selected))
        except Exception as exc:
            raise _safe_error(exc) from exc
    return JSONResponse(await _blocking_call(backend.list_reports, show_non_arxiv, refresh=refresh))


async def report_detail_get(request: Request) -> JSONResponse:
    _require_session(request)
    try:
        return JSONResponse(await _blocking_call(backend.report_detail, request.path_params["token"]))
    except Exception as exc:
        raise _safe_error(exc) from exc


async def report_file(request: Request) -> FileResponse:
    _require_session(request)
    try:
        path, media_type = await _blocking_call(backend.report_file, request.path_params.get("token", ""))
    except Exception as exc:
        raise _safe_error(exc) from exc
    # Archived HTML may originate from a legacy import or a remote backup.
    # The in-app preview fetches this response into a sandboxed srcdoc iframe;
    # a direct browser navigation must not grant the archived document the
    # management application's origin or script privileges.
    return FileResponse(
        path,
        media_type=media_type,
        content_disposition_type="inline",
        headers={
            "Content-Security-Policy": "sandbox",
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "private, no-store",
        },
    )


from .report_view import (  # noqa: E402
    _REPORT_KATEX_ASSETS,
    _REPORT_KATEX_STYLESHEET,
    _REPORT_MATH_DELIMITERS,
    _REPORT_VIEW_CACHE,
    _REPORT_VIEW_CACHE_LOCK,
    _REPORT_VIEW_CACHE_MAX_BYTES,
    _REPORT_VIEW_CACHE_MAX_ENTRIES,
    _StandaloneReportDocument,
    _StandaloneReportMarkup,
    _standalone_report_body,
    _standalone_report_document,
)


async def report_view(request: Request) -> Response:
    _require_session(request)
    nonce = secrets.token_urlsafe(24)
    try:
        body = await _blocking_call(
            _standalone_report_body,
            request.path_params["token"],
            nonce,
            parser_cls=_StandaloneReportMarkup,
        )
    except Exception as exc:
        raise _safe_error(exc) from exc
    # A unique nonce authorizes only the local math renderer. The sandbox
    # gives the report an opaque origin while leaving its paper links usable.
    return Response(
        body,
        media_type="text/html",
        headers={
            "Content-Security-Policy": (
                "sandbox allow-scripts allow-popups allow-popups-to-escape-sandbox; "
                f"default-src 'none'; script-src 'nonce-{nonce}'; "
                "style-src 'unsafe-inline' 'self'; font-src 'self'; img-src data: https: http:; "
                "base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
            ),
            "Cross-Origin-Opener-Policy": "same-origin",
            "Referrer-Policy": "no-referrer",
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "private, no-store",
        },
    )


async def report_papers_get(request: Request) -> JSONResponse:
    _require_session(request)
    try:
        return JSONResponse(
            {"items": await _blocking_call(backend.report_papers, request.path_params.get("token", ""))}
        )
    except Exception as exc:
        raise _safe_error(exc) from exc


async def backups_get(request: Request) -> JSONResponse:
    _require_session(request)
    try:
        return JSONResponse({"items": await _blocking_call(backend.local_backups)})
    except Exception as exc:
        raise _safe_error(exc) from exc


async def backup_create(request: Request) -> JSONResponse:
    _require_session(request)
    payload = await _optional_payload(request)
    if not _capabilities(request)["manage_env"] and (payload.get("env") or payload.get("config")):
        raise HTTPException(status_code=403, detail="普通用户不能覆盖备份连接配置。")
    try:
        return JSONResponse(
            await _blocking_call(
                backend.create_local_backup,
                payload.get("config"),
                payload.get("env"),
            )
        )
    except Exception as exc:
        raise _safe_error(exc) from exc


async def backup_export(request: Request) -> Response:
    _require_session(request)
    try:
        path, filename = await _blocking_call(backend.export_database_backup_file)
    except Exception as exc:
        raise _safe_error(exc) from exc
    # Stream the zip from its temporary file and unlink it after the response;
    # buffering multi-hundred-MB databases in memory would peak at two copies.
    return _TemporaryBackupFileResponse(
        path,
        media_type="application/zip",
        filename=filename,
    )


def _backup_error(exc: Exception) -> HTTPException:
    if isinstance(exc, FileNotFoundError):
        return HTTPException(status_code=404, detail="本地备份文件不存在。")
    if isinstance(exc, FileExistsError):
        return HTTPException(status_code=409, detail="此备份文件名已存在。")
    if isinstance(exc, backend.DatabaseRestoreBusyError):
        return HTTPException(status_code=409, detail="有运行中的任务正在使用数据库，请等待任务完成后再恢复备份。")
    if isinstance(exc, backend.LocalBackupBusyError):
        return HTTPException(status_code=409, detail=str(exc))
    if isinstance(exc, ValueError):
        return HTTPException(status_code=400, detail=str(exc))
    return _safe_error(exc)


async def _backup_upload(
    request: Request, filename: str, handler: Callable[[Path, str], dict[str, Any]],
) -> JSONResponse:
    header = request.headers.get("content-length")
    if header:
        try:
            declared = int(header)
            if declared < 0:
                raise ValueError
        except ValueError:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="请求长度无效。") from None
        if declared > _MAX_RESTORE_BYTES:
            raise HTTPException(status_code=status.HTTP_413_CONTENT_TOO_LARGE, detail="请求内容过大。")
    staging_dir = backend.configured_data_dir() / "backups"
    try:
        await _blocking_call(staging_dir.mkdir, parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=staging_dir, prefix=".restore-upload.") as staging:
            with tempfile.NamedTemporaryFile(dir=staging, delete=False) as upload:
                path = Path(upload.name)
                total = 0
                async for chunk in request.stream():
                    total += len(chunk)
                    if total > _MAX_RESTORE_BYTES:
                        raise HTTPException(status_code=status.HTTP_413_CONTENT_TOO_LARGE, detail="请求内容过大。")
                    await _blocking_call(upload.write, chunk)
                await _blocking_call(upload.flush)
            return JSONResponse(await _blocking_call(handler, path, filename))
    except HTTPException:
        raise
    except Exception as exc:
        raise _backup_error(exc) from exc


async def backup_restore(request: Request) -> JSONResponse:
    _require_session(request)
    filename = Path(request.headers.get("x-file-name", "backup.zip")).name
    return await _backup_upload(request, filename, backend.restore_database_backup)


async def backup_import(request: Request) -> JSONResponse:
    _require_session(request)
    try:
        filename = unquote(request.headers.get("x-file-name", ""), errors="strict")
    except UnicodeDecodeError:
        raise HTTPException(status_code=400, detail="备份文件名无效。") from None
    return await _backup_upload(request, filename, backend.import_local_backup)


async def backup_item_export(request: Request) -> Response:
    _require_session(request)
    filename = request.path_params["name"]
    try:
        archive, size_bytes = await _blocking_call(backend.open_local_backup, filename)
    except Exception as exc:
        raise _backup_error(exc) from exc
    encoded = quote(filename, safe="")
    disposition = f'attachment; filename="{filename}"' if filename == encoded else f"attachment; filename*=utf-8''{encoded}"
    headers = {
        "Cache-Control": "private, no-store",
        "Content-Disposition": disposition,
        "Content-Length": str(size_bytes),
    }
    extension = Path(filename).suffix.lower()
    media_type = {".zip": "application/zip", ".gz": "application/gzip"}.get(extension, "application/vnd.sqlite3")
    if request.method == "HEAD":
        archive.close()
        return Response(headers=headers, media_type=media_type)
    return _BackupArchiveResponse(archive, headers=headers, media_type=media_type)


class _BackupArchiveResponse(StreamingResponse):
    """Keep the selected archive open across renames, deletes and rotation."""

    def __init__(self, archive: BinaryIO, *, headers: dict[str, str], media_type: str) -> None:
        self.archive = archive
        super().__init__(iter(lambda: archive.read(1024 * 1024), b""), headers=headers, media_type=media_type)

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            self.archive.close()


async def backup_item_rename(request: Request) -> JSONResponse:
    _require_session(request)
    payload = await _payload(request, limit=4096)
    try:
        return JSONResponse(await _blocking_call(backend.rename_local_backup, request.path_params["name"], payload.get("name")))
    except Exception as exc:
        raise _backup_error(exc) from exc


async def backup_item_delete(request: Request) -> JSONResponse:
    _require_session(request)
    try:
        return JSONResponse(await _blocking_call(backend.delete_local_backup, request.path_params["name"]))
    except Exception as exc:
        raise _backup_error(exc) from exc


async def backup_item_restore(request: Request) -> JSONResponse:
    _require_session(request)
    try:
        return JSONResponse(await _blocking_call(backend.restore_local_backup, request.path_params["name"]))
    except Exception as exc:
        raise _backup_error(exc) from exc


def _confirmed_configuration_export(request: Request, payload: dict[str, Any]) -> tuple[bytes, str]:
    # Verify the slow PBKDF2 password check outside settings_write_lock so
    # exports never stall concurrent configuration or account writers, then
    # re-verify under the lock that neither the session nor password changed.
    config = read_auth_config(read_env())
    if not config.enabled:
        raise HTTPException(status_code=403, detail="启用身份验证并登录后才能导出配置。")
    if not _modern_session_authenticated(request, config):
        raise HTTPException(status_code=401, detail="请先登录。")
    actor = request.session["username"]
    attempt_key = "configuration-export:" + actor
    if retry_after := _remaining_retry_seconds(attempt_key):
        raise HTTPException(
            status_code=429, detail="验证尝试过多，请稍后再试。",
            headers={"Retry-After": str(retry_after)},
        )
    username, password = payload.get("username"), payload.get("password")
    account = find_account(config, actor)
    if (
        username != actor or not isinstance(password, str)
        or not password or len(password) > 512 or account is None
        or not verify_password_hash(account.password_hash, password)
    ):
        _record_failed_attempt(attempt_key)
        raise HTTPException(status_code=403, detail="当前登录账户的用户名或密码不正确。")

    verified_hash = account.password_hash
    with backend.settings_write_lock(backend.DEFAULT_CONFIG_PATH):
        fresh_config = read_auth_config(read_env())
        if not fresh_config.enabled:
            raise HTTPException(status_code=403, detail="启用身份验证并登录后才能导出配置。")
        if not _modern_session_authenticated(request, fresh_config):
            raise HTTPException(status_code=401, detail="请先登录。")
        fresh_account = find_account(fresh_config, actor)
        if fresh_account is None or not secrets.compare_digest(fresh_account.password_hash, verified_hash):
            raise HTTPException(status_code=401, detail="登录状态已失效，请重新登录。")
        _require_capability(request, "download_config", fresh_config)
        _clear_attempts(attempt_key)
        return backend.export_configuration(include_env=_capabilities(request, fresh_config)["manage_env"])


async def configuration_export(request: Request) -> Response:
    _require_session(request)
    payload = await _payload(request, limit=4096)
    try:
        content, filename = await _blocking_call(_confirmed_configuration_export, request, payload)
    except HTTPException:
        raise
    except Exception as exc:
        raise _safe_error(exc) from exc
    return Response(content, media_type="application/zip", headers={
        "Content-Disposition": f'attachment; filename="{filename}"',
        "Cache-Control": "no-store", "Pragma": "no-cache",
        "X-Content-Type-Options": "nosniff",
    })


async def webdav_post(request: Request) -> JSONResponse:
    _require_session(request)
    payload = await _payload(request)
    if "snapshot_id" in payload or "snapshot_revision" in payload:
        raise HTTPException(status_code=400, detail="WebDAV 恢复界面已更新，请刷新页面后再试。")
    try:
        return JSONResponse(
            await _blocking_call(
                backend.webdav_operation,
                str(payload.get("operation") or ""),
                payload.get("config"),
                payload.get("env"),
            )
        )
    except Exception as exc:
        raise _safe_error(exc) from exc


def _require_subscription_owner(request: Request) -> None:
    """Subscription management requires credential access and WebUI auth.

    An intentionally unauthenticated LAN panel must never become a remote
    interface for managing personal OAuth credentials.
    """
    _require_session(request)
    if not _auth_config().enabled:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="启用 WebUI 身份验证后才能管理 ChatGPT 订阅账户。",
        )
    _require_capability(request, "manage_env")


# Any authorized panel origin may start OAuth. The callback remains
# protected by a one-time server-side state and PKCE verifier, never a new session.
@dataclass(frozen=True)
class _PendingSIWC:
    attempt: Any
    username: str
    account_marker: str
    session_nonce: str
    return_url: str
    language: str


_SIWC_AUTH_ATTEMPTS: dict[str, _PendingSIWC] = {}
_SIWC_AUTH_ATTEMPTS_LOCK = threading.Lock()


def _remember_siwc_attempt(pending: _PendingSIWC) -> None:
    with _SIWC_AUTH_ATTEMPTS_LOCK:
        now = time.time()
        expired = [
            state for state, item in _SIWC_AUTH_ATTEMPTS.items()
            if now - item.attempt.issued_at > 300
        ]
        for state in expired:
            del _SIWC_AUTH_ATTEMPTS[state]
        # Limit unconsumed attempts; never persist PKCE secrets in the browser.
        if len(_SIWC_AUTH_ATTEMPTS) >= 4:
            raise HTTPException(status_code=429, detail="登录尝试过多，请稍后再试。")
        _SIWC_AUTH_ATTEMPTS[pending.attempt.state] = pending


async def subscription_authorize_start(request: Request) -> JSONResponse:
    _require_subscription_owner(request)
    payload = await _payload(request)
    from utils.subscription_siwc import begin_authorization

    callback = "http://127.0.0.1:" + str(request.url.port or 80) + "/auth/callback"
    try:
        attempt, url = await _blocking_call(
            begin_authorization, callback,
            new_account=(payload.get("new_account") is True),
        )
    except Exception as exc:
        raise _safe_error(exc) from exc
    session_nonce = request.session.setdefault("siwc_session", secrets.token_urlsafe(32))
    _remember_siwc_attempt(_PendingSIWC(
        attempt=attempt, username=request.session["username"],
        account_marker=request.session["account_marker"], session_nonce=session_nonce,
        return_url=str(request.base_url) + "?subscription=connected#configuration/api",
        language="zh-CN" if payload.get("language") == "zh" else "en",
    ))
    is_loopback = request.url.scheme == "http" and request.url.hostname in {"127.0.0.1", "localhost"}
    return JSONResponse({
        "authorization_url": url,
        "callback_mode": "loopback" if is_loopback else "manual",
        "expires_in": 300,
    }, headers={"Cache-Control": "no-store"})


def _siwc_callback_query(raw: bytes) -> dict[str, str]:
    if len(raw) > 16384:
        raise HTTPException(status_code=400, detail="OAuth 回调长度无效。")
    try:
        pairs = parse_qs(raw.decode("ascii"), keep_blank_values=True, max_num_fields=12)
    except (UnicodeDecodeError, ValueError):
        raise HTTPException(status_code=400, detail="OAuth 回调编码无效。") from None
    state = pairs.get("state", [""])[0] if len(pairs.get("state", [])) == 1 else ""
    if not state or len(state) > 256:
        raise HTTPException(status_code=400, detail="OAuth 回调无效。")
    if any(len(values) != 1 for values in pairs.values()):
        raise HTTPException(status_code=400, detail="OAuth 回调重复参数无效。")
    query = {
        key: pairs[key][0]
        for key in ("state", "code", "client_id", "scope", "error")
        if key in pairs
    }
    if any(not isinstance(value, str) or len(value) > 8192 for value in query.values()):
        raise HTTPException(status_code=400, detail="OAuth 回调长度无效。")
    return query


def _claim_siwc_attempt(
    query: dict[str, str], *, request: Request | None = None, callback: str | None = None,
) -> _PendingSIWC:
    with _SIWC_AUTH_ATTEMPTS_LOCK:
        pending = _SIWC_AUTH_ATTEMPTS.get(query["state"])
        if pending is None or time.time() - pending.attempt.issued_at > 300:
            _SIWC_AUTH_ATTEMPTS.pop(query["state"], None)
            raise HTTPException(status_code=400, detail="OAuth 登录已过期或回调重复。")
        # The direct loopback redirect has no Strict session cookie. Its
        # initiating account must still hold manage_env with the original credentials.
        config = _auth_config()
        account = find_account(config, pending.username)
        if (
            not config.enabled
            or account is None
            or not account_capabilities(account)["manage_env"]
            or account_session_marker(account) != pending.account_marker
        ):
            del _SIWC_AUTH_ATTEMPTS[query["state"]]
            raise HTTPException(status_code=403, detail="发起授权的登录已失效，请重新登录并授权。")
        if request is not None and (
            request.session.get("username") != pending.username
            or request.session.get("account_marker") != pending.account_marker
            or not secrets.compare_digest(str(request.session.get("siwc_session") or ""), pending.session_nonce)
        ):
            raise HTTPException(status_code=403, detail="请在发起授权的浏览器会话中完成回调。")
        if callback is not None and callback != pending.attempt.callback:
            raise HTTPException(status_code=400, detail="回调地址与本次授权不一致，请粘贴完整的原始回调地址。")
        del _SIWC_AUTH_ATTEMPTS[query["state"]]
        return pending


def _siwc_failure_detail(
    exc: Exception, *, private_values: tuple[str, ...] = (), language: str = "en",
) -> str:
    from utils.subscription_siwc import AuthorizationCodeRejected
    from utils.subscription_state import SubscriptionError

    if language == "zh-CN" and isinstance(exc, AuthorizationCodeRejected):
        return "OpenAI 拒绝了本次登录的一次性授权码。"
    return redact_credentials(exc, secrets=private_values) if isinstance(exc, SubscriptionError) else (
        f"Unexpected {type(exc).__name__} while processing authorization."
    )


async def _siwc_retry_url(pending: _PendingSIWC, error: Exception) -> str | None:
    from utils.subscription_siwc import AuthorizationCodeRejected, retry_authorization
    from utils.subscription_state import SubscriptionError

    if not isinstance(error, AuthorizationCodeRejected):
        return None
    try:
        attempt, url = await _blocking_call(retry_authorization, pending.attempt, error)
        _remember_siwc_attempt(replace(pending, attempt=attempt))
    except (HTTPException, SubscriptionError, OSError):
        return None
    return url


async def subscription_authorize_complete(request: Request) -> JSONResponse:
    """Relay a loopback callback from a remote owner's browser without logging it."""
    _require_subscription_owner(request)
    payload = await _payload(request, limit=20000)
    raw_url = payload.get("callback_url")
    if not isinstance(raw_url, str) or not raw_url or len(raw_url) > 18000:
        raise HTTPException(status_code=400, detail="请粘贴授权完成后的完整回调地址。")
    try:
        parsed = urlsplit(raw_url.strip())
        # The browser omits an explicit default HTTP port in the address bar.
        if parsed.netloc == "127.0.0.1":
            parsed = parsed._replace(netloc="127.0.0.1:80")
        valid = (
            parsed.scheme == "http" and parsed.hostname == "127.0.0.1"
            and parsed.port is not None and parsed.path == "/auth/callback"
            and parsed.username is None and parsed.password is None and not parsed.fragment
        )
        raw_query = parsed.query.encode("ascii")
    except (ValueError, UnicodeError):
        valid = False
    if not valid:
        raise HTTPException(status_code=400, detail="请粘贴原始的 127.0.0.1 OAuth 回调地址。")
    query = _siwc_callback_query(raw_query)
    callback = parsed._replace(query="", fragment="").geturl()
    pending = _claim_siwc_attempt(query, request=request, callback=callback)
    from utils.subscription_siwc import finish_authorization

    try:
        await _blocking_call(finish_authorization, query, pending.attempt)
    except Exception as exc:
        retry_url = await _siwc_retry_url(pending, exc)
        detail = _siwc_failure_detail(
            exc, language="zh-CN", private_values=(
                query.get("code", ""), query["state"], pending.attempt.verifier, pending.attempt.nonce,
            ),
        )
        return JSONResponse({
            "detail": detail,
            "attempt_finished": True,
            "retry_authorization_url": retry_url,
        }, status_code=400, headers={"Cache-Control": "no-store"})
    return JSONResponse({"ok": True}, headers={"Cache-Control": "no-store"})


async def subscription_oauth_callback(request: Request) -> Response:
    # The outer middleware removes the query before Uvicorn can log it.
    raw = request.scope.get("state", {}).pop("siwc_query_string", b"")
    query = _siwc_callback_query(raw)
    pending = _claim_siwc_attempt(query)
    from utils.subscription_siwc import finish_authorization

    try:
        await _blocking_call(finish_authorization, query, pending.attempt)
    except Exception as exc:
        retry_url = await _siwc_retry_url(pending, exc)
        detail = _siwc_failure_detail(exc, language=pending.language, private_values=(
            query.get("code", ""), query["state"], pending.attempt.verifier, pending.attempt.nonce,
        ))
        if retry_url:
            zh = pending.language == "zh-CN"
            title = "重新授权 ChatGPT" if zh else "Retry ChatGPT sign-in"
            return HTMLResponse(
                f'<!doctype html><html lang="{pending.language}"><head><meta charset="utf-8">'
                f'<meta name="viewport" content="width=device-width, initial-scale=1"><title>{title}</title>'
                f'</head><body><main><h1>{title}</h1><p>{escape(detail)}</p>'
                f'<p><a href="{escape(retry_url)}" rel="noreferrer">{title}</a></p></main></body></html>',
                status_code=400,
                headers={
                    "Cache-Control": "no-store",
                    "Referrer-Policy": "no-referrer",
                    "Content-Security-Policy": "default-src 'none'; base-uri 'none'; frame-ancestors 'none'",
                },
            )
        return Response(
            f"ChatGPT authorization failed: {detail}\nReturn to the WebUI and retry sign-in.",
            status_code=400,
            media_type="text/plain",
            headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"},
        )
    return RedirectResponse(
        url=pending.return_url,
        status_code=303,
        headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"},
    )


async def subscription_status(request: Request) -> JSONResponse:
    _require_subscription_owner(request)
    return JSONResponse(await _blocking_call(backend.subscription_status))


async def subscription_models(request: Request) -> JSONResponse:
    _require_subscription_owner(request)
    try:
        client_id = request.query_params.get("client_id")
        models = await _blocking_call(backend.subscription_models, client_id) if client_id else (
            await _blocking_call(backend.subscription_models)
        )
        return JSONResponse(models)
    except Exception as exc:
        raise _safe_error(exc) from exc


async def subscription_select(request: Request) -> JSONResponse:
    _require_subscription_owner(request)
    payload = await _payload(request)
    try:
        return JSONResponse(await _blocking_call(
            backend.subscription_select, str(payload.get("client_id") or "")
        ))
    except Exception as exc:
        raise _safe_error(exc) from exc


async def subscription_disconnect(request: Request) -> JSONResponse:
    _require_subscription_owner(request)
    payload = await _optional_payload(request)
    try:
        if "client_id" in payload:
            result = await _blocking_call(backend.subscription_disconnect, payload["client_id"])
        else:
            result = await _blocking_call(backend.subscription_disconnect)
        return JSONResponse(result)
    except Exception as exc:
        raise _safe_error(exc) from exc


async def connection_test(request: Request) -> JSONResponse:
    _require_session(request)
    payload = await _payload(request)
    kind = request.path_params.get("kind", "")
    if kind in {"cheap_llm", "smart_llm"}:
        role = "CHEAP_LLM" if kind == "cheap_llm" else "SMART_LLM"
        _require_subscriber_owner_if_needed(
            request, {role + "__AUTH_MODE": payload.get("auth_mode", "api_key")}
        )
    try:
        return JSONResponse(
            await _blocking_call(backend.connection_test, request.path_params.get("kind", ""), payload)
        )
    except Exception as exc:
        raise _safe_error(exc) from exc


async def llm_provider_models(request: Request) -> JSONResponse:
    _require_session(request)
    payload = await _payload(request)
    try:
        return JSONResponse(await _blocking_call(backend.llm_provider_models, payload))
    except Exception as exc:
        raise _safe_error(exc) from exc


async def notification_test(request: Request) -> JSONResponse:
    _require_session(request)
    payload = await _payload(request)
    try:
        return JSONResponse(
            await _blocking_call(
                backend.test_notification,
                request.path_params.get("channel", ""),
                payload,
            )
        )
    except Exception as exc:
        raise _safe_error(exc) from exc


async def logs_get(request: Request) -> JSONResponse:
    _require_session(request)
    query = request.query_params
    refresh = query.get("refresh") == "1"
    try:
        offset = int(query.get("offset", 0))
        raw_limit = query.get("limit", "100")
        limit = None if raw_limit == "all" else int(raw_limit)
    except ValueError as exc:
        raise _safe_error(backend.ModernWebUIError("日志分页参数无效。")) from exc
    try:
        if query.get("grouped") == "1":
            if limit is None:
                raise backend.ModernWebUIError("日志分页参数无效。")
            return JSONResponse(await _blocking_call(backend.log_directory, limit, selected=query.get("selected", ""), refresh=refresh))
        pagination = {"snapshot": query["snapshot"]} if "snapshot" in query else {}
        return JSONResponse(await _blocking_call(
            backend.list_logs_page, offset, limit,
            category=query.get("category", ""), kind=query.get("kind", ""),
            prefix=query.get("prefix", ""), query=query.get("q", ""), refresh=refresh,
            **pagination,
        ))
    except Exception as exc:
        raise _safe_error(exc) from exc


_LOG_CONTENT_HEADERS = {"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"}


class _LogTextResponse(StreamingResponse):
    def __init__(self, path: Path):
        self.file = path.open("rb")
        super().__init__(self._chunks(), media_type="text/plain", headers=_LOG_CONTENT_HEADERS)

    async def _chunks(self):
        # Use the size at the start of the request so a live writer cannot
        # keep an open viewer downloading indefinitely.
        remaining = os.fstat(self.file.fileno()).st_size
        while remaining:
            block = await _blocking_call(self.file.read, min(remaining, 64 * 1024))
            if not block:
                break
            remaining -= len(block)
            yield block

    async def __call__(self, scope, receive, send) -> None:
        with self.file:
            await super().__call__(scope, receive, send)


async def log_get(request: Request) -> Response:
    _require_session(request)
    token = request.path_params.get("token", "")
    try:
        if request.query_params.get("view") == "full":
            _, path = await _blocking_call(backend.log_file, token)
            return await _blocking_call(_LogTextResponse, path)
        if request.query_params.get("view") == "chunk":
            return await _log_chunk(request, token)
        return JSONResponse(await _blocking_call(backend.read_log, token))
    except HTTPException:
        raise
    except Exception as exc:
        raise _safe_error(exc) from exc


async def _log_chunk(request: Request, token: str) -> Response:
    query = request.query_params
    version = query.get("version", "")
    block = query.get("block")
    lines = query.get("lines")
    before = query.get("before")
    selectors = sum(value is not None for value in (block, lines, before))
    try:
        if (version and not re.fullmatch(r"[a-f0-9]{32}", version)) or (selectors and not version) or selectors > 1:
            raise ValueError
        if any(value is not None and not re.fullmatch(r"[0-9]{1,16}", value) for value in (block, before)):
            raise ValueError
        selected = None
        if lines is not None:
            if not re.fullmatch(rf"[0-9]{{1,16}}(?:,[0-9]{{1,16}}){{0,{log_content.MAX_ROWS - 1}}}", lines):
                raise ValueError
            selected = sorted({int(line) for line in lines.split(",")})
        _, path = await _blocking_call(backend.log_file, token)
        if block is not None:
            data = await _blocking_call(log_content.read_block, path, version, int(block))
            return Response(data, media_type="application/octet-stream", headers=_LOG_CONTENT_HEADERS)
        if before is not None:
            traceback = await _blocking_call(log_content.read_traceback_before, path, version, int(before))
            data = {"traceback": traceback}
        else:
            data = await _blocking_call(log_content.read_rows, path, version, selected)
        return JSONResponse(data, headers=_LOG_CONTENT_HEADERS)
    except log_content.LogChangedError as exc:
        raise HTTPException(status_code=409, detail="日志已更改，请重新读取。") from exc
    except ValueError as exc:
        raise backend.ModernWebUIError("日志分页参数无效。") from exc


def _persist_accounts(accounts: tuple[Account, ...], *, values: dict[str, str]) -> None:
    """Write the caller's freshly read values while its settings lock is held."""
    owner = next(account for account in accounts if account.is_owner)
    values.update({"WEBUI_AUTH_ENABLED": "true", "WEBUI_ADMIN_USERNAME": owner.username, "WEBUI_ADMIN_PASSWORD_HASH": owner.password_hash, "WEBUI_ACCOUNTS": serialize_accounts(accounts)})
    write_env(values)


def _initialize_accounts(owner: Account | None) -> None:
    with backend.settings_write_lock(backend.DEFAULT_CONFIG_PATH):
        values = read_env()
        config = read_auth_config(values)
        if config.enabled and _configured(config):
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="管理员账户已经初始化。")
        if owner is not None:
            _persist_accounts((owner,), values=values)
        else:
            # Skipping setup is a fresh-start choice; do not retain stale
            # owner credentials or let a pending skip erase a new owner.
            values.update({
                "WEBUI_AUTH_ENABLED": "false",
                "WEBUI_ADMIN_USERNAME": "",
                "WEBUI_ADMIN_PASSWORD_HASH": "",
                "WEBUI_ACCOUNTS": "",
            })
            write_env(values)


def _update_accounts(
    request: Request,
    update: Callable[[AuthConfig, str], tuple[Account, ...]],
    *,
    owner_only: bool = False,
    capability: str | None = None,
) -> None:
    """Recheck access and mutate the latest registry under the settings lock."""
    with backend.settings_write_lock(backend.DEFAULT_CONFIG_PATH):
        values = read_env()
        config = read_auth_config(values)
        if not config.enabled:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="启用身份验证后才能管理账户。")
        if not _configured(config):
            raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="管理员账户尚未初始化。")
        # A request may have waited for password hashing or another writer
        # after its initial session check. Removed accounts and changed
        # passwords must revoke that pending request as well.
        if not _modern_session_authenticated(request, config):
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="请先登录。")
        actor = request.session["username"]
        if owner_only and not account_is_owner(config, actor):
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="只有管理员可以调整账户权限。")
        if capability:
            _require_capability(request, capability, config)
        _persist_accounts(update(config, actor), values=values)


async def accounts_get(request: Request) -> JSONResponse:
    _require_session(request)
    actor = _actor(request)
    config = _auth_config()
    capabilities = _capabilities(request, config)
    labels = {"owner": "管理员", "advanced": "高级用户", "user": "普通用户", "guest": "访客"}
    account = find_account(config, actor)
    is_owner = account_is_owner(config, actor)
    return JSONResponse({
        "enabled": config.enabled, "actor": actor,
        "role": account_role(account) if account else None,
        "is_owner": is_owner, "capabilities": capabilities,
        "items": [{"username": item.username, "role": labels[account_role(item)],
                   "role_code": account_role(item), "is_owner": item.is_owner, "current": item.username == actor}
                  for item in config.accounts if capabilities["manage_accounts"] and (is_owner or not item.is_owner)],
    })


async def account_change_password(request: Request) -> JSONResponse:
    _require_session(request)
    actor = _actor(request)
    attempt_key = "password-change:" + actor
    if retry_after := _remaining_retry_seconds(attempt_key):
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=f"密码验证尝试过于频繁，请在 {retry_after} 秒后重试。",
            headers={"Retry-After": str(retry_after)},
        )
    payload = await _payload(request)
    current_password = str(payload.get("current_password") or "")
    new_password = str(payload.get("new_password") or "")
    confirmation = str(payload.get("password_confirmation") or "")
    config = _auth_config()
    account = find_account(config, actor)
    password_ok = (
        await _blocking_call(verify_password_hash, account.password_hash, current_password)
        if account
        else False
    )
    if account is None or password_ok is not True:
        _record_failed_attempt(attempt_key)
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="当前密码不正确。")
    _clear_attempts(attempt_key)
    if message := validate_password(new_password):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=message)
    if new_password != confirmation:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="两次输入的密码不一致。")
    new_hash = await _blocking_call(hash_password, new_password)

    def _change_password(current: AuthConfig, current_actor: str) -> tuple[Account, ...]:
        return tuple(
            replace(item, password_hash=new_hash) if item.username == current_actor else item
            for item in current.accounts
        )

    await _blocking_call(_update_accounts, request, _change_password)
    # Changing a password invalidates the active browser session.  The user
    # explicitly authenticates with the new
    # password instead of keeping a pre-change session alive.
    request.session.clear()
    return JSONResponse({"ok": True})


async def account_add(request: Request) -> JSONResponse:
    _require_session(request)
    _require_capability(request, "create_accounts")
    payload = await _payload(request, limit=4096)
    username = str(payload.get("username") or "").strip()
    role = payload.get("role", "guest")
    if role not in ("guest", "user", "advanced") or payload.get("is_owner"):
        raise HTTPException(status_code=400, detail="账户角色无效。")
    if role != "guest":
        _require_capability(request, "manage_roles")
    if message := validate_username(username):
        raise HTTPException(status_code=400, detail=message)
    password_hash = ""
    if role != "guest":
        password = str(payload.get("password") or "")
        if message := validate_password(password):
            raise HTTPException(status_code=400, detail=message)
        if password != payload.get("password_confirmation"):
            raise HTTPException(status_code=400, detail="两次输入的密码不一致。")
        password_hash = await _blocking_call(hash_password, password)
    account = Account(username, password_hash, role=role, authorization_version=secrets.token_hex(16))
    def add(current: AuthConfig, actor: str):
        if role != "guest" and not account_is_owner(current, actor):
            raise HTTPException(status_code=403, detail="只有管理员可以调整账户权限。")
        if find_account(current, username):
            raise HTTPException(status_code=409, detail="该用户名已经存在。")
        if len(current.accounts) >= 20:
            raise HTTPException(status_code=400, detail="账户数量已达到上限。")
        return (*current.accounts, account)
    await _blocking_call(_update_accounts, request, add, capability="create_accounts")
    return JSONResponse({"ok": True})


async def account_set_role(request: Request) -> JSONResponse:
    _require_session(request)
    _require_capability(request, "manage_roles")
    payload = await _payload(request, limit=4096)
    target, role = str(payload.get("username") or "").strip(), payload.get("role")
    if role not in ("guest", "user", "advanced"):
        raise HTTPException(status_code=400, detail="账户角色无效。")
    password = str(payload.get("new_password") or "")
    new_hash = None
    if password:
        if message := validate_password(password):
            raise HTTPException(status_code=400, detail=message)
        if password != payload.get("password_confirmation"):
            raise HTTPException(status_code=400, detail="两次输入的密码不一致。")
        new_hash = await _blocking_call(hash_password, password)
    def change(current: AuthConfig, _actor_name: str):
        account = find_account(current, target)
        if account is None or account.is_owner:
            raise HTTPException(status_code=400, detail="不能更改管理员账户的角色。")
        if account_role(account) == "guest" and role != "guest" and new_hash is None:
            raise HTTPException(status_code=400, detail="提升访客权限时必须设置新密码。")
        password_hash = "" if role == "guest" else (new_hash or account.password_hash)
        authorization_version = (
            secrets.token_hex(16) if account_role(account) != role else account.authorization_version
        )
        changed = replace(
            account, role=role, password_hash=password_hash, authorization_version=authorization_version,
        )
        return tuple(changed if item.username == target else item for item in current.accounts)
    await _blocking_call(_update_accounts, request, change, owner_only=True)
    return JSONResponse({"ok": True})


async def account_reset(request: Request) -> JSONResponse:
    _require_session(request)
    _require_capability(request, "manage_accounts")
    payload = await _payload(request)
    target = str(payload.get("username") or "").strip()
    password = str(payload.get("new_password") or "")
    confirmation = str(payload.get("password_confirmation") or "")
    if message := validate_password(password):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=message)
    if password != confirmation:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="两次输入的密码不一致。")
    new_hash = await _blocking_call(hash_password, password)

    def _reset(current: AuthConfig, actor_name: str) -> tuple[Account, ...]:
        account = find_account(current, target)
        actor_is_owner = account_is_owner(current, actor_name)
        if (
            account is None
            or account.is_owner
            or account.username == actor_name
            or account_role(account) == "guest"
        ):
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="只能重置其他非访客账户的密码。")
        if not actor_is_owner and account_role(account) == "advanced":
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="高级用户不能重置其他高级用户的密码。")
        return tuple(
            replace(item, password_hash=new_hash) if item.username == target else item
            for item in current.accounts
        )

    await _blocking_call(_update_accounts, request, _reset, capability="manage_accounts")
    return JSONResponse({"ok": True})


async def account_delete(request: Request) -> JSONResponse:
    _require_session(request)
    _require_capability(request, "manage_accounts")
    payload = await _payload(request)
    confirmed = str(payload.get("confirmed") or "").strip().lower()
    if confirmed not in {"1", "true", "yes", "on"}:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="请先确认删除该账户。",
        )
    target = str(payload.get("username") or "").strip()

    def _delete(current: AuthConfig, actor_name: str) -> tuple[Account, ...]:
        account = find_account(current, target)
        actor_is_owner = account_is_owner(current, actor_name)
        if account is None or account.is_owner:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="不能删除管理员账户。")
        if account.username == actor_name:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="不能删除当前登录账户。")
        if not actor_is_owner and account_role(account) == "advanced":
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="高级用户不能删除其他高级用户账户。")
        return tuple(item for item in current.accounts if item.username != target)

    await _blocking_call(_update_accounts, request, _delete, capability="manage_accounts")
    return JSONResponse({"ok": True})


async def frontend(request: Request) -> Response:
    """Serve a non-cacheable shell with fingerprinted CSS and JavaScript."""

    if request.url.path == "/api" or request.url.path.startswith("/api/"):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not Found")
    try:
        # The first read happens outside the event loop; afterwards this is a
        # cached string comparison.
        body = await run_in_threadpool(_shell_body)
    except OSError as exc:  # pragma: no cover - packaging failure safeguard
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="无法读取 WebUI 页面。",
        ) from exc
    return Response(
        body,
        media_type="text/html",
        headers={"Cache-Control": "no-store, max-age=0"},
    )


async def http_exception_handler(_request: Request, exc: HTTPException) -> JSONResponse:
    return JSONResponse({"detail": str(exc.detail)}, status_code=exc.status_code, headers=exc.headers)


async def database_unavailable_handler(_request: Request, exc: backend.DatabaseUnavailableError) -> JSONResponse:
    return JSONResponse({"detail": str(exc)}, status_code=status.HTTP_503_SERVICE_UNAVAILABLE)


from .security_middleware import (  # noqa: E402
    _STATE_CHANGING_METHODS,
    _RedactSIWCCallbackQuery,
    _SecurityAndCsrfMiddleware,
    _same_origin_url,
)


app = Starlette(
    lifespan=mcp_gateway.lifespan,
    routes=[
        Route("/api/health", health, methods=["GET"]),
        Route("/api/i18n", translations_get, methods=["GET"]),
        Route("/api/auth/status", auth_status, methods=["GET"]),
        Route("/api/auth/setup", setup_account, methods=["POST"]),
        Route("/api/auth/login", login, methods=["POST"]),
        Route("/api/auth/register", register_guest, methods=["POST"]),
        Route("/api/auth/logout", logout, methods=["POST"]),
        Route("/api/settings", settings_get, methods=["GET"]),
        Route("/api/version", version_get, methods=["GET"]),
        Route("/api/settings", settings_put, methods=["PUT"]),
        Route("/api/mcp/status", mcp_status_get, methods=["GET"]),
        Route("/api/mcp/settings", mcp_settings_post, methods=["POST"]),
        Route("/api/mcp/tokens", mcp_tokens_post, methods=["POST"]),
        Route("/api/mcp/tokens/{token_id:str}", mcp_tokens_delete, methods=["DELETE"]),
        Route(mcp_gateway.ENDPOINT, mcp_gateway.McpEndpoint(lambda: _auth_config()),
              methods=["GET", "POST", "DELETE"]),
        Route("/api/system/restart-worker", restart_worker, methods=["POST"]),
        Route("/api/status/{kind}", status_get, methods=["GET"]),
        Route("/api/daily/status", daily_status, methods=["GET"]),
        Route("/api/triggers/stale", clear_stale_triggers, methods=["POST"]),
        Route("/api/tasks/stop", stop_tasks, methods=["POST"]),
        Route("/api/daily/stop", stop_tasks, methods=["POST"]),
        Route("/api/tasks/{mode}", start_task, methods=["POST"]),
        Route("/api/daily/run", daily_start, methods=["POST"]),
        Route("/api/history", history_get, methods=["GET"]),
        Route("/api/history/{request_id:str}/retry", history_retry, methods=["POST"]),
        Route("/api/history/supplement-reports/migrate", migrate_supplement_reports, methods=["POST"]),
        Route("/api/papers", papers_get, methods=["GET"]),
        Route("/api/papers/{entity_id}", paper_detail_get, methods=["GET"]),
        Route("/api/favorites", favorites_get, methods=["GET"]),
        Route("/api/favorites/collect", favorites_collect, methods=["POST"]),
        Route("/api/preferences", preference_put, methods=["PUT"]),
        Route("/api/learned-preferences", learned_get, methods=["GET"]),
        Route("/api/zotero/libraries", zotero_libraries_get, methods=["GET"]),
        Route("/api/zotero/selected-collections", zotero_selected_collections_get, methods=["GET"]),
        Route("/api/zotero/save-report-paper", zotero_save_report_paper_post, methods=["POST"]),
        Route("/api/zotero/collections", zotero_collections_get, methods=["GET"]),
        Route("/api/zotero/sync/status", zotero_sync_status_get, methods=["GET"]),
        Route("/api/zotero/keyword-library", keyword_library_get, methods=["GET"]),
        Route("/api/keyword-library/status", keyword_library_status_get, methods=["GET"]),
        Route("/api/extracted-keywords", extracted_keywords_get, methods=["GET"]),
        Route("/api/trend/templates", trend_templates_get, methods=["GET"]),
        Route("/api/trend/templates", trend_templates_put, methods=["PUT"]),
        Route("/api/trend/templates/delete", trend_templates_delete, methods=["POST"]),
        Route("/api/diagnostics", diagnostics_get, methods=["GET"]),
        Route("/api/analytics", analytics_get, methods=["GET"]),
        Route("/api/analytics/import-history", analytics_import_history, methods=["POST"]),
        Route("/api/reports", reports_get, methods=["GET"]),
        Route("/api/reports/{token:str}/detail", report_detail_get, methods=["GET"]),
        Route("/api/reports/{token:str}/file", report_file, methods=["GET"]),
        Route("/api/reports/{token:str}/papers", report_papers_get, methods=["GET"]),
        Route("/reports/{token:str}", report_view, methods=["GET"]),
        Route("/api/backups", backups_get, methods=["GET"]),
        Route("/api/backups/create", backup_create, methods=["POST"]),
        Route("/api/backups/export", backup_export, methods=["GET"]),
        Route("/api/backups/restore", backup_restore, methods=["POST"]),
        Route("/api/backups/import", backup_import, methods=["POST"]),
        Route("/api/backups/{name:str}/export", backup_item_export, methods=["GET"]),
        Route("/api/backups/{name:str}/restore", backup_item_restore, methods=["POST"]),
        Route("/api/backups/{name:str}", backup_item_rename, methods=["PATCH"]),
        Route("/api/backups/{name:str}", backup_item_delete, methods=["DELETE"]),
        Route("/api/configuration/export", configuration_export, methods=["POST"]),
        Route("/api/webdav", webdav_post, methods=["POST"]),
        Route("/api/notifications/{channel:str}/test", notification_test, methods=["POST"]),
        Route("/api/connections/{kind:str}", connection_test, methods=["POST"]),
        Route("/api/llm/providers/models", llm_provider_models, methods=["POST"]),
        Route("/api/subscriptions/status", subscription_status, methods=["GET"]),
        Route("/api/subscriptions/authorize/start", subscription_authorize_start, methods=["POST"]),
        Route("/api/subscriptions/authorize/complete", subscription_authorize_complete, methods=["POST"]),
        Route("/auth/callback", subscription_oauth_callback, methods=["GET"]),
        Route("/api/subscriptions/models", subscription_models, methods=["GET"]),
        Route("/api/subscriptions/select", subscription_select, methods=["POST"]),
        Route("/api/subscriptions/disconnect", subscription_disconnect, methods=["POST"]),
        Route("/api/logs", logs_get, methods=["GET"]),
        Route("/api/logs/{token:str}", log_get, methods=["GET"]),
        Route("/api/accounts", accounts_get, methods=["GET"]),
        Route("/api/accounts/change-password", account_change_password, methods=["POST"]),
        Route("/api/accounts/add", account_add, methods=["POST"]),
        Route("/api/accounts/role", account_set_role, methods=["POST"]),
        Route("/api/accounts/reset", account_reset, methods=["POST"]),
        Route("/api/accounts/delete", account_delete, methods=["POST"]),
        Mount("/assets", app=VersionedStaticFiles(directory=STATIC_DIR), name="assets"),
        Route("/{path:path}", frontend, methods=["GET"]),
    ],
    exception_handlers={
        HTTPException: http_exception_handler,
        backend.DatabaseUnavailableError: database_unavailable_handler,
    },
)
# The management panel is often reached through a reverse proxy or a LAN
# rather than directly on localhost. Its JavaScript, stylesheet and shared
# translation catalogue compress very well; without middleware every full
# load transfers their uncompressed payloads. Starlette skips already
# compressed/binary responses, so report downloads and backup exports retain
# their existing behaviour. Level 4 halves the CPU cost of compressing the
# few-hundred-KiB report previews versus the default 9 while keeping their
# transfer size within a couple of percent; payloads above 128 KiB are
# already compressed off the event loop by this middleware.
app.add_middleware(GZipMiddleware, minimum_size=500, compresslevel=4)
app.add_middleware(_SecurityAndCsrfMiddleware)
# The signer is an independent runtime secret, excluded from configuration
# exports. Password and role markers revoke sessions on every request.
app.add_middleware(
    browser_sessions.RevocableSessionMiddleware,
    revocations_path=lambda: _session_revocations_path(),
    secret_key=_session_secret(),
    session_cookie="adr_modern_session",
    max_age=browser_sessions.SESSION_MAX_AGE,
    same_site="strict",
    # Direct LAN/Tailscale HTTP remains supported. Reverse-proxy deployments
    # can require Secure cookies with WEBUI_COOKIE_SECURE=true.
    https_only=os.environ.get("WEBUI_COOKIE_SECURE", "false").strip().lower()
    in {"1", "true", "yes", "on"},
)
# Must be the outermost ASGI middleware to sanitize callback queries early.
app.add_middleware(_RedactSIWCCallbackQuery)
