"""ASGI security headers, same-origin CSRF guard, and OAuth query redaction."""

from __future__ import annotations

from urllib.parse import urlsplit

from starlette import status
from starlette.responses import JSONResponse

from . import mcp_gateway


class _RedactSIWCCallbackQuery:
    """Keep OAuth codes out of ASGI/Uvicorn request URL access logs.

    The original query exists only in ephemeral ASGI state for the single
    callback handler. Uvicorn logs scope["query_string"] after response start,
    which is deliberately empty by then.
    """

    def __init__(self, app: Any):
        self.app = app

    async def __call__(self, scope: dict, receive: Any, send: Any) -> None:
        if scope.get("type") == "http" and scope.get("path") == "/auth/callback":
            original = scope.get("query_string", b"")
            if len(original) > 16384:
                original = b""
            scope.setdefault("state", {})["siwc_query_string"] = original
            scope["query_string"] = b""
        await self.app(scope, receive, send)


_STATE_CHANGING_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})


def _same_origin_url(raw_url: str, host_header: str, *, allow_path: bool = False) -> bool:
    """Validate that an Origin or Referer URL matches the request Host header."""
    if not raw_url or not host_header:
        return False
    try:
        parsed = urlsplit(raw_url.strip())
        host_parsed = urlsplit("//" + host_header.strip())
    except ValueError:
        return False
    if parsed.scheme not in {"http", "https"}:
        return False
    if parsed.username is not None or parsed.password is not None:
        return False
    if not allow_path and (parsed.path or parsed.query or parsed.fragment):
        return False
    if not parsed.hostname or not host_parsed.hostname:
        return False
    if parsed.hostname.lower() != host_parsed.hostname.lower():
        return False
    default_port = 443 if parsed.scheme == "https" else 80
    try:
        origin_port = parsed.port or default_port
        host_port = host_parsed.port or default_port
    except ValueError:
        return False
    return origin_port == host_port


class _SecurityAndCsrfMiddleware:
    """Enforce same-origin CSRF checks on state changes and baseline security headers."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return

        method = str(scope.get("method") or "").upper()
        path = str(scope.get("path") or "")
        if method in _STATE_CHANGING_METHODS and path != mcp_gateway.ENDPOINT:
            headers = {
                k.decode("latin-1").lower(): v.decode("latin-1")
                for k, v in (scope.get("headers") or ())
            }
            host = headers.get("host", "")
            sec_fetch_site = headers.get("sec-fetch-site", "").strip().lower()
            origin = headers.get("origin")
            referer = headers.get("referer")
            rejected = False
            if sec_fetch_site == "cross-site":
                rejected = True
            elif origin is not None:
                if not _same_origin_url(origin, host, allow_path=False):
                    rejected = True
            elif referer is not None:
                if not _same_origin_url(referer, host, allow_path=True):
                    rejected = True
            if rejected:
                response = JSONResponse(
                    {"detail": "跨站请求已被拒绝。"},
                    status_code=status.HTTP_403_FORBIDDEN,
                    headers={
                        "X-Content-Type-Options": "nosniff",
                        "X-Frame-Options": "DENY",
                        "Referrer-Policy": "no-referrer",
                    },
                )
                await response(scope, receive, send)
                return

        async def send_with_security_headers(message):
            if message.get("type") == "http.response.start":
                raw_headers = list(message.get("headers") or ())
                present = {k.lower() for k, _ in raw_headers}
                if b"x-content-type-options" not in present:
                    raw_headers.append((b"x-content-type-options", b"nosniff"))
                if b"referrer-policy" not in present:
                    raw_headers.append((b"referrer-policy", b"no-referrer"))
                if b"x-frame-options" not in present:
                    raw_headers.append((b"x-frame-options", b"DENY"))
                message = {**message, "headers": raw_headers}
            await send(message)

        await self.app(scope, receive, send_with_security_headers)
