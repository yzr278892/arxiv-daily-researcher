"""Bounded, redirect-safe downloads for untrusted paper-related URLs."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from io import BytesIO
from typing import Any, BinaryIO
from urllib.parse import urljoin, urlsplit, urlunsplit

import certifi
import requests
import urllib3

from utils.safe_url import UnsafeExternalAddressError, resolve_public_address, safe_external_http_url


class ExternalDownloadError(ValueError):
    """Raised before untrusted remote content reaches a parser or service."""


_REDIRECT_STATUS_CODES = {301, 302, 303, 307, 308}


def _header_value(response: Any, name: str) -> str:
    headers = getattr(response, "headers", None)
    if headers is None or not hasattr(headers, "get"):
        return ""
    value = headers.get(name, "")
    return value.strip() if isinstance(value, str) else ""


def _stream_bounded_response(
    response: Any,
    destination: BinaryIO,
    *,
    max_bytes: int,
    required_magic: bytes | None,
    magic_search_bytes: int,
) -> None:
    content_length = _header_value(response, "Content-Length")
    if content_length:
        try:
            declared_size = int(content_length)
        except ValueError as exc:
            raise ExternalDownloadError("响应 Content-Length 无效") from exc
        if declared_size < 0:
            raise ExternalDownloadError("响应 Content-Length 不能为负数")
        if declared_size > max_bytes:
            raise ExternalDownloadError(
                f"响应大小 {declared_size} 字节超过允许上限 {max_bytes} 字节"
            )

    iterator = getattr(response, "iter_content", None)
    if not callable(iterator):
        raise ExternalDownloadError("下载响应不支持流式读取")

    prefix = bytearray()
    total_size = 0
    prefix_limit = max(1, int(magic_search_bytes))
    for chunk in iterator(chunk_size=64 * 1024):
        if not chunk:
            continue
        if not isinstance(chunk, (bytes, bytearray)):
            raise ExternalDownloadError("下载响应包含非字节内容")
        total_size += len(chunk)
        if total_size > max_bytes:
            raise ExternalDownloadError(f"下载内容超过允许上限 {max_bytes} 字节")
        if len(prefix) < prefix_limit:
            prefix.extend(chunk[: prefix_limit - len(prefix)])
        destination.write(chunk)

    if total_size == 0:
        raise ExternalDownloadError("下载内容为空")
    # A signature can straddle two transport chunks.  Inspect the complete
    # bounded prefix only after streaming finishes instead of rejecting after
    # the first chunk that happens not to contain it.
    if required_magic and required_magic not in prefix:
        raise ExternalDownloadError("下载内容不是预期的文件格式")


def _pinned_public_request(url: str, address: str, **kwargs: Any) -> Any:
    """GET one already validated address without resolving the hostname again."""
    if kwargs.get("stream") is not True or kwargs.get("allow_redirects") is not False:
        raise ExternalDownloadError("固定地址下载必须使用无重定向流式请求")
    parsed = urlsplit(url)
    try:
        hostname = (parsed.hostname or "").encode("idna").decode("ascii")
    except UnicodeError as exc:
        raise ExternalDownloadError("外部主机名无效") from exc
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    host_header = f"[{hostname}]" if ":" in hostname else hostname
    if parsed.port is not None:
        host_header += f":{parsed.port}"
    headers = dict(kwargs.get("headers") or {})
    headers["Host"] = host_header
    timeout = kwargs.get("timeout", 30)
    if isinstance(timeout, (tuple, list)):
        connect_timeout = timeout[0] if timeout else 30
        read_timeout = timeout[1] if len(timeout) > 1 else connect_timeout
        timeout_config = urllib3.Timeout(connect=connect_timeout, read=read_timeout)
    else:
        timeout_config = urllib3.Timeout(connect=timeout, read=timeout)
    options: dict[str, Any] = {
        "host": address, "port": port, "timeout": timeout_config,
        "maxsize": 1, "block": False, "retries": False,
    }
    if parsed.scheme == "https":
        pool = urllib3.HTTPSConnectionPool(
            **options, server_hostname=hostname, assert_hostname=hostname,
            ca_certs=certifi.where(),
        )
    else:
        pool = urllib3.HTTPConnectionPool(**options)
    target = urlunsplit(("", "", parsed.path or "/", parsed.query, ""))
    return pool.urlopen(
        "GET", target, headers=headers, redirect=False,
        preload_content=False, decode_content=False, retries=False,
    )


def public_get(url: str, *, pinned_address: str | None = None, **kwargs: Any) -> Any:
    """Requests-compatible GET for a proxy path or a pinned direct connection."""
    if pinned_address is None:
        return requests.get(url, **kwargs)
    return _pinned_public_request(url, pinned_address, **kwargs)


def _as_requests_response(raw: urllib3.response.HTTPResponse, url: str) -> requests.Response:
    """Use the same status checks and body decoding for pinned and proxy requests."""
    response = requests.Response()
    response.raw = raw
    response.status_code = raw.status
    response.reason = raw.reason
    response.headers = raw.headers
    response.url = url
    return response


def download_external_bytes(
    url: object,
    request: Callable[..., Any],
    *,
    max_bytes: int,
    request_kwargs: Mapping[str, Any] | None = None,
    required_magic: bytes | None = None,
    magic_search_bytes: int = 1024,
    max_redirects: int = 5,
) -> bytes:
    """Fetch a bounded public HTTP(S) resource into memory."""
    with BytesIO() as content:
        download_external_file(
            url,
            request,
            content,
            max_bytes=max_bytes,
            request_kwargs=request_kwargs,
            required_magic=required_magic,
            magic_search_bytes=magic_search_bytes,
            max_redirects=max_redirects,
        )
        return content.getvalue()


def download_external_file(
    url: object,
    request: Callable[..., Any],
    destination: BinaryIO,
    *,
    max_bytes: int,
    request_kwargs: Mapping[str, Any] | None = None,
    required_magic: bytes | None = None,
    magic_search_bytes: int = 1024,
    max_redirects: int = 5,
) -> None:
    """Stream a bounded public HTTP(S) resource into an open binary file.

    Redirects are followed manually so every destination can be checked. Direct
    connections resolve all DNS results once, reject any non-public answer and
    connect only to the validated address. A configured proxy remains the
    trusted egress path and performs its own destination resolution. The final
    body is always streamed with declared-size and actual-byte limits. The
    caller owns the file and discards partial data if the download fails.
    """
    if max_bytes <= 0:
        raise ValueError("max_bytes must be positive")
    current_url = safe_external_http_url(url)
    if not current_url:
        raise ExternalDownloadError("URL 不是允许的外部 HTTP(S) 地址")

    kwargs = dict(request_kwargs or {})
    redirect_limit = max(0, int(max_redirects))
    for redirect_count in range(redirect_limit + 1):
        explicit_proxies = kwargs.get("proxies")
        if isinstance(explicit_proxies, Mapping) and explicit_proxies:
            use_proxy = any(str(val or "").strip() for val in explicit_proxies.values())
        else:
            use_proxy = bool(requests.utils.get_environ_proxies(current_url))
        if use_proxy:
            response = request(current_url, stream=True, allow_redirects=False, **kwargs)
        else:
            try:
                address = resolve_public_address(current_url)
            except (UnsafeExternalAddressError, OSError) as exc:
                raise ExternalDownloadError(str(exc)) from exc
            response = request(
                current_url, pinned_address=address, stream=True,
                allow_redirects=False, **kwargs,
            )
        try:
            download_response = (
                _as_requests_response(response, current_url)
                if isinstance(response, urllib3.response.HTTPResponse)
                else response
            )
            status_code = getattr(download_response, "status_code", None)
            if status_code in _REDIRECT_STATUS_CODES:
                location = _header_value(download_response, "Location")
                if not location:
                    raise ExternalDownloadError("重定向响应缺少 Location")
                next_url = safe_external_http_url(urljoin(current_url, location))
                if not next_url:
                    raise ExternalDownloadError("重定向目标不是允许的外部 HTTP(S) 地址")
                if (
                    urlsplit(current_url).scheme.lower() == "https"
                    and urlsplit(next_url).scheme.lower() == "http"
                ):
                    raise ExternalDownloadError("拒绝从 HTTPS 重定向降级到 HTTP")
                if redirect_count >= redirect_limit:
                    raise ExternalDownloadError("重定向次数超过允许上限")
                current_url = next_url
                continue

            raise_for_status = getattr(download_response, "raise_for_status", None)
            if not callable(raise_for_status):
                raise ExternalDownloadError("下载响应缺少 HTTP 状态校验")
            raise_for_status()
            _stream_bounded_response(
                download_response,
                destination,
                max_bytes=max_bytes,
                required_magic=required_magic,
                magic_search_bytes=magic_search_bytes,
            )
            return
        finally:
            close = getattr(response, "close", None)
            if callable(close):
                close()

    # The loop either returns or raises.  Keep an explicit guard so future
    # refactors cannot turn an exhausted redirect path into a silent None.
    raise ExternalDownloadError("无法完成外部下载")
