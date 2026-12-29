"""Authenticated, optional arXiv metadata collector for multiple deployments.

Only the fixed arXiv query endpoint crosses this boundary. Collector clients
never fall back to making their own arXiv requests when the service is down.
"""

from __future__ import annotations

import argparse
import hmac
import ipaddress
import json
import logging
import math
import re
import socket
import ssl
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Callable, Mapping, Optional, Sequence
from urllib.parse import urlsplit, urlunsplit

import requests

from utils.arxiv_request import (
    ARXIV_RETRY_INITIAL_SECONDS,
    ArxivRequestDeferred,
    ArxivRequestError,
    ArxivResponse,
    normalize_arxiv_query_url,
    retry_after_deadline,
    validate_arxiv_atom,
)


logger = logging.getLogger(__name__)

QUERY_PATH = "/v1/arxiv/query"
MAX_REQUEST_BYTES = 64 * 1024
MAX_RESPONSE_BYTES = 16 * 1024 * 1024
_MAX_BASE_URL_CHARS = 2048
_RESPONSE_HEADERS = {"content-type", "retry-after", "x-arxiv-cache"}
_PRIVATE_NETWORKS = tuple(
    ipaddress.ip_network(value)
    for value in (
        "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16",
        "100.64.0.0/10", "fc00::/7",
    )
)


class ArxivCollectorError(RuntimeError):
    """The configured collector failed; no direct upstream fallback occurs."""


def validate_collector_token(value: object) -> str:
    """Require a Bearer token that survives dotenv and HTTP unchanged."""
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9._~+/\-=]{32,512}", value):
        # Quotes and ${...} are valid visible ASCII but dotenv parses them;
        # accept the Bearer token alphabet so saved and transmitted bytes match.
        raise ValueError("采集端令牌需为 32–512 个字母、数字或 -._~+/= 字符")
    return value


def _private_http_host(host: str) -> bool:
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        name = host.lower().rstrip(".")
        if name.isdigit() or re.fullmatch(r"0x[0-9a-f]+", name):
            return False
        # These names explicitly describe an operator-managed local network.
        # Public DNS names require TLS, even if they currently resolve privately.
        return (
            name == "localhost" or name.endswith(".localhost")
            or name.endswith(".local") or name.endswith(".internal")
            or "." not in name
        )
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped:
        address = address.ipv4_mapped
    return address.is_loopback or any(
        address.version == network.version and address in network
        for network in _PRIVATE_NETWORKS
    )


def validate_collector_url(value: object) -> str:
    """Normalize a collector base URL; HTTP is reserved for private networks."""
    if not isinstance(value, str) or not value or len(value) > _MAX_BASE_URL_CHARS:
        raise ValueError("采集端地址需要有效的 HTTP(S) URL")
    if value != value.strip() or any(ord(char) <= 32 or ord(char) == 127 for char in value):
        raise ValueError("采集端地址含有无效字符")
    try:
        parsed = urlsplit(value)
        port = parsed.port
        host = parsed.hostname
    except ValueError as exc:
        raise ValueError("采集端地址需要有效的 HTTP(S) URL") from exc
    if (
        parsed.scheme not in {"http", "https"} or not host or "%" in host
        or parsed.username is not None or parsed.password is not None
        or parsed.query or parsed.fragment or "?" in value or "#" in value
        or (port is not None and not 1 <= port <= 65535)
    ):
        raise ValueError("采集端地址只接受无凭据、查询和片段的 HTTP(S) URL")
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        try:
            host = host.encode("idna").decode("ascii").lower()
        except UnicodeError as exc:
            raise ValueError("采集端主机名无效") from exc
        labels = host.rstrip(".").split(".")
        if any(not re.fullmatch(r"[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?", label) for label in labels):
            raise ValueError("采集端主机名无效")
        host = host.rstrip(".")
    else:
        if address.is_unspecified or address.is_multicast or address.is_link_local:
            raise ValueError("采集端地址需要明确的服务主机")
        host = address.compressed
    if parsed.scheme == "http" and not _private_http_host(host):
        raise ValueError("公网采集端地址需要 HTTPS；HTTP 仅用于可信内网")
    path = parsed.path.rstrip("/")
    if path and (
        not re.fullmatch(r"/(?:[A-Za-z0-9._~-]+/)*[A-Za-z0-9._~-]+", path)
        or any(part in {".", ".."} for part in path.split("/"))
    ):
        raise ValueError("采集端地址路径无效")
    authority = f"[{host}]" if ":" in host else host
    if port is not None and port != (443 if parsed.scheme == "https" else 80):
        authority += f":{port}"
    return urlunsplit((parsed.scheme, authority, path, "", ""))


def parse_collector_enabled(value: object) -> bool | None:
    """A missing switch follows the URL for existing deployments."""
    if isinstance(value, bool) or value is None:
        return value
    text = str(value).strip().lower()
    if not text:
        return None
    if text in {"1", "true", "yes", "on"}:
        return True
    if text in {"0", "false", "no", "off"}:
        return False
    raise ValueError("采集服务开关必须为 true 或 false")


def validate_collector_settings(enabled: bool | None, url: str, token: str) -> str:
    if enabled is True and not url:
        raise ValueError("开启采集服务后必须填写地址")
    if url:
        url = validate_collector_url(url)
    if token or (url and enabled is not False):
        validate_collector_token(token)
    return url


def _safe_response_headers(headers: Mapping[str, Any]) -> dict[str, str]:
    return {
        str(key): value for key, value in headers.items()
        if str(key).lower() in _RESPONSE_HEADERS
        and isinstance(value, str) and len(value) <= 256
        and all(ord(char) >= 32 and ord(char) != 127 for char in value)
    }


def _read_response(response: Any) -> bytes:
    length = response.headers.get("Content-Length")
    if length is not None:
        try:
            declared = int(length)
        except (TypeError, ValueError) as exc:
            raise ArxivCollectorError("采集服务返回无效响应长度") from None
        if declared < 0 or declared > MAX_RESPONSE_BYTES:
            raise ArxivCollectorError("采集服务响应超过大小限制")
    chunks: list[bytes] = []
    total = 0
    for chunk in response.iter_content(chunk_size=64 * 1024):
        if not chunk:
            continue
        if not isinstance(chunk, bytes):
            raise ArxivCollectorError("采集服务返回无效响应")
        total += len(chunk)
        if total > MAX_RESPONSE_BYTES:
            raise ArxivCollectorError("采集服务响应超过大小限制")
        chunks.append(chunk)
    return b"".join(chunks)


def _retry_deadline(headers: Mapping[str, Any], payload: Mapping[str, Any]) -> float:
    value = payload.get("retry_at")
    if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) and value >= 0:
        return float(value)
    now = time.time()
    deadline = retry_after_deadline(headers, now)
    return deadline if deadline is not None else now + ARXIV_RETRY_INITIAL_SECONDS


def _is_certificate_verification_error(error: BaseException) -> bool:
    # Requests wraps the underlying TLS error through urllib3, sometimes
    # inserting a MaxRetryError with a nested reason.
    cause: object = error
    for _ in range(4):
        if isinstance(cause, ssl.SSLCertVerificationError):
            return True
        if not isinstance(cause, BaseException):
            break
        cause = getattr(cause, "reason", None) or (cause.args[0] if cause.args else None)
    return False


class ArxivCollectorClient:
    """An SDK-compatible GET facade for an authenticated collector endpoint."""

    def __init__(
        self,
        base_url: str,
        token: str,
        *,
        session: Optional[requests.Session] = None,
        timeout: Any = (10, 120),
    ) -> None:
        self.base_url = validate_collector_url(base_url)
        self._token = validate_collector_token(token)
        self._session = session or requests.Session()
        self._owns_session = session is None
        # The arXiv proxy belongs at the collector. Infrastructure requests
        # should not silently follow an unrelated process-level proxy setting.
        self._session.trust_env = False
        self.timeout = timeout
        # Compatibility with arxiv.Client callers that configure Session.proxies.
        # This mapping is deliberately never forwarded to the collector.
        self.proxies: dict[str, str] = {}

    def get(self, url: str, *, headers=None, proxies=None, **kwargs) -> ArxivResponse:
        del headers, proxies, kwargs
        query_url = normalize_arxiv_query_url(url)
        response = None
        safe_headers: dict[str, str] = {}
        try:
            response = self._session.post(
                self.base_url + QUERY_PATH,
                json={"url": query_url},
                headers={"Authorization": "Bearer " + self._token, "Accept": "application/atom+xml, application/json"},
                timeout=self.timeout,
                allow_redirects=False,
                stream=True,
            )
            safe_headers = _safe_response_headers(response.headers)
            content = _read_response(response)
            status = int(response.status_code)
            payload: Mapping[str, Any] = {}
            if status != 200:
                try:
                    decoded = json.loads(content)
                    if isinstance(decoded, dict):
                        payload = decoded
                except (ValueError, UnicodeDecodeError):
                    pass
            # A gateway can fail before reaching the collector. Keep the
            # collector's explicit upstream validation errors actionable.
            gateway_unavailable = status in {502, 504} and payload.get("error") != "upstream_error"
            if status in {429, 503} or gateway_unavailable:
                upstream_status = payload.get("status_code", status)
                if not isinstance(upstream_status, int) or isinstance(upstream_status, bool) or not 400 <= upstream_status <= 599:
                    upstream_status = status
                response_status = None
                page_start = None
                if payload.get("error") == "deferred":
                    response_value = payload.get("upstream_status")
                    if type(response_value) is int and 100 <= response_value <= 599:
                        response_status = response_value
                    start_value = payload.get("page_start")
                    if type(start_value) is int and 0 <= start_value <= 30000:
                        page_start = start_value
                pagination_conflict = (
                    response_status == 200 and page_start is not None
                    and payload.get("pagination_conflict") is True
                )
                raise ArxivRequestDeferred(
                    _retry_deadline(safe_headers, payload),
                    status_code=upstream_status,
                    headers=safe_headers,
                    reason="arXiv 采集端检测到分页冲突" if pagination_conflict else "arXiv 采集请求已延后",
                    upstream_status=response_status,
                    page_start=page_start,
                    pagination_conflict=pagination_conflict,
                )
            if status in {401, 403} and payload.get("error") == "unauthorized":
                raise ArxivCollectorError("采集服务认证失败，请核对采集端令牌")
            if 300 <= status <= 399:
                raise ArxivCollectorError("采集服务发生重定向，请配置最终服务地址")
            if status != 200:
                raise ArxivCollectorError(f"采集服务请求失败（HTTP {status}）")
            try:
                validate_arxiv_atom(content)
            except (TypeError, ValueError, ArxivRequestError):
                raise ArxivCollectorError("采集服务返回无效的 arXiv Atom 响应") from None
            return ArxivResponse(status_code=200, content=content, headers=safe_headers, url=query_url)
        except (
            requests.ConnectionError,
            requests.Timeout,
            requests.exceptions.ChunkedEncodingError,
            requests.exceptions.ContentDecodingError,
        ) as exc:
            if isinstance(exc, requests.exceptions.SSLError) and _is_certificate_verification_error(exc):
                raise ArxivCollectorError("采集服务证书校验失败，请核对采集端 HTTPS 配置") from None
            raise ArxivRequestDeferred(
                _retry_deadline(safe_headers, {}),
                status_code=503,
                headers=safe_headers,
                reason="采集服务连接暂时不可用，已延后重试",
            ) from None
        except requests.RequestException:
            raise ArxivCollectorError("采集服务请求失败，请核对采集端配置") from None
        finally:
            if response is not None:
                response.close()

    def close(self) -> None:
        if self._owns_session:
            self._session.close()


class _CollectorServer(ThreadingHTTPServer):
    daemon_threads = True
    block_on_close = False
    request_queue_size = 32
    token: str
    fetch: Callable[[str], ArxivResponse]


class _CollectorServerV6(_CollectorServer):
    address_family = socket.AF_INET6


def _unique_json_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON key")
        result[key] = value
    return result


def make_collector_server(
    address: tuple[str, int], token: str, fetch_callable: Callable[[str], ArxivResponse]
) -> ThreadingHTTPServer:
    """Build a bounded metadata-only HTTP service; callers own its lifecycle."""
    secret = validate_collector_token(token)
    if not callable(fetch_callable):
        raise ValueError("采集服务需要有效的请求处理器")

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def setup(self) -> None:
            super().setup()
            self.connection.settimeout(15)

        def log_message(self, format: str, *args: Any) -> None:
            # BaseHTTPRequestHandler logs the raw request target, which is
            # attacker-controlled and may contain secrets. Keep it private.
            return

        def _reply(self, status: int, content: bytes, headers: Optional[Mapping[str, str]] = None) -> None:
            self.close_connection = True
            self.send_response(status)
            self.send_header("Content-Length", str(len(content)))
            self.send_header("Connection", "close")
            self.send_header("Cache-Control", "no-store")
            for key, value in (headers or {}).items():
                self.send_header(key, value)
            self.end_headers()
            self.wfile.write(content)

        def _json(self, status: int, payload: Mapping[str, Any], *, headers=None) -> None:
            extras = {key: value for key, value in (headers or {}).items() if key.lower() != "content-type"}
            self._reply(status, json.dumps(payload, separators=(",", ":")).encode(), {"Content-Type": "application/json", **extras})

        def do_GET(self) -> None:
            if self.path == "/health":
                self._reply(200, b"ok", {"Content-Type": "text/plain"})
            else:
                self._json(404, {"error": "not_found"})

        def do_POST(self) -> None:
            if self.path != QUERY_PATH:
                self._json(404, {"error": "not_found"})
                return
            authorization = self.headers.get_all("Authorization", [])
            expected = ("Bearer " + self.server.token).encode()
            provided = authorization[0].encode("utf-8") if len(authorization) == 1 else b""
            if not hmac.compare_digest(provided, expected):
                self._json(401, {"error": "unauthorized"})
                return
            lengths = self.headers.get_all("Content-Length", [])
            if self.headers.get("Transfer-Encoding") is not None or len(lengths) != 1:
                self._json(400, {"error": "invalid_length"})
                return
            try:
                length = int(lengths[0])
            except ValueError:
                length = -1
            if length < 1 or length > MAX_REQUEST_BYTES:
                self._json(413, {"error": "request_too_large"})
                return
            if self.headers.get_content_type() != "application/json":
                self._json(415, {"error": "invalid_content_type"})
                return
            try:
                raw = self.rfile.read(length)
                if len(raw) != length:
                    raise ValueError("incomplete request")
                payload = json.loads(raw, object_pairs_hook=_unique_json_object)
                if not isinstance(payload, dict) or set(payload) != {"url"}:
                    raise ValueError("invalid request schema")
                query_url = normalize_arxiv_query_url(payload["url"])
            except (ValueError, TypeError, UnicodeDecodeError, OSError, RecursionError):
                self._json(400, {"error": "invalid_query"})
                return
            try:
                response = self.server.fetch(query_url)
                if response.status_code != 200:
                    status = int(response.status_code)
                    if not 400 <= status <= 599:
                        status = 502
                    self._json(status, {"error": "upstream_error", "status_code": status}, headers=_safe_response_headers(response.headers))
                    return
                if not isinstance(response.content, bytes) or len(response.content) > MAX_RESPONSE_BYTES:
                    raise ValueError("invalid response size")
                validate_arxiv_atom(response.content)
                headers = _safe_response_headers(response.headers)
                headers = {key: value for key, value in headers.items() if key.lower() != "content-type"}
                headers["Content-Type"] = "application/atom+xml"
                self._reply(200, response.content, headers)
            except ArxivRequestDeferred as exc:
                status = exc.status_code if exc.status_code in {429, 503} else 503
                deadline = float(exc.retry_at)
                if not math.isfinite(deadline) or deadline < 0:
                    self._json(502, {"error": "upstream_error"})
                    return
                retry = str(max(0, math.ceil(deadline - time.time())))
                self._json(
                    status,
                    {
                        "error": "deferred", "retry_at": deadline, "status_code": status,
                        "upstream_status": exc.upstream_status, "page_start": exc.page_start,
                        "pagination_conflict": exc.pagination_conflict,
                    },
                    headers={"Retry-After": retry},
                )
            except Exception as exc:
                logger.error("arXiv 采集请求失败（%s）", type(exc).__name__)
                self._json(502, {"error": "upstream_error"})

    server_cls = _CollectorServerV6 if ':' in str(address[0]) else _CollectorServer
    server = server_cls(address, Handler)
    server.token = secret
    server.fetch = fetch_callable
    return server


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Run the shared arXiv metadata collector on a trusted network")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8731)
    args = parser.parse_args(argv)
    if not 1 <= args.port <= 65535:
        parser.error("port must be between 1 and 65535")
    transport = None
    server = None
    try:
        from config import settings
        from utils.arxiv_client import create_local_transport

        token = settings.ARXIV_COLLECTOR_TOKEN
        validate_collector_token(token)
        transport = create_local_transport(settings)
        server = make_collector_server((args.host, args.port), token, transport.get)
        logger.info("arXiv 统一采集服务已启动")
        server.serve_forever(poll_interval=0.5)
    except KeyboardInterrupt:
        return 0
    except (ValueError, OSError) as exc:
        logger.error("arXiv 采集服务启动失败（%s）", type(exc).__name__)
        return 2
    finally:
        if server is not None:
            server.server_close()
        if transport is not None and hasattr(transport, "close"):
            transport.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
