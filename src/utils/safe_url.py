"""Small helpers for rendering untrusted external URLs safely."""

from __future__ import annotations

import ipaddress
import socket
from urllib.parse import urlsplit


def safe_http_url(value: object, *, prefer_https: bool = False) -> str:
    """Return a normalized HTTP(S) URL, or an empty string when unsafe.

    Paper metadata and LLM-derived content are external input.  HTML escaping
    an attribute prevents quote injection but does not make a ``javascript:``
    or ``data:`` URL safe to follow, so report and notification renderers must
    validate the scheme before creating a link.

    ``prefer_https`` is intended for rendered links only: it upgrades an
    absolute HTTP URL to HTTPS.  Download and service-endpoint callers keep the
    original scheme because a self-hosted or legacy host may not serve TLS.
    """
    if value is None:
        return ""

    url = str(value).strip()
    if not url or "\\" in url or any(ord(character) < 0x20 for character in url):
        return ""

    try:
        parsed = urlsplit(url)
    except ValueError:
        return ""

    if parsed.scheme.lower() not in {"http", "https"} or not parsed.netloc:
        return ""
    if prefer_https and parsed.scheme.lower() == "http":
        return parsed._replace(scheme="https").geturl()
    return url


def normalize_paper_display_url(value: object) -> str:
    """Normalize a paper landing URL for storage and display.

    New paper records should not persist ``http://`` links that browsers may
    block or warn about.  Non-HTTP values are returned unchanged so an unusual
    source URL is not silently dropped; renderers still validate the scheme.
    """
    raw = str(value or "").strip()
    normalized = safe_http_url(raw, prefer_https=True)
    return normalized or raw


def safe_configured_http_url(value: object, *, allow_query: bool = True) -> str:
    """Return a safe HTTP(S) service endpoint configured by the local user.

    This is deliberately less restrictive than :func:`safe_external_http_url`:
    a self-hosted WebDAV server or local notification relay is a valid user
    configuration.  It still rejects URL-embedded credentials (which would be
    easy to leak through exports/logs), malformed ports, fragments, and
    whitespace.  Callers may reject query strings when their protocol treats
    the whole value as a base endpoint rather than a signed webhook URL.
    """
    url = safe_http_url(value)
    if not url or any(character.isspace() for character in url):
        return ""
    try:
        parsed = urlsplit(url)
        # Accessing ``port`` forces urlsplit to validate malformed host:port
        # syntax and bracketed IPv6 literals.
        _ = parsed.port
    except ValueError:
        return ""
    if (
        not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
        or parsed.fragment
        or (not allow_query and parsed.query)
    ):
        return ""
    return url


def _numeric_host_address(hostname: str):
    """Return a numeric IP hidden in a hostname spelling, if one is present.

    ``ipaddress`` intentionally rejects historical IPv4 spellings such as
    ``127.1`` and ``0x7f000001``.  Some HTTP stacks still interpret those as
    loopback addresses, so use ``inet_aton`` as a non-DNS fallback solely for
    detecting them before a background downloader connects.
    """
    try:
        return ipaddress.ip_address(hostname)
    except ValueError:
        pass
    try:
        return ipaddress.ip_address(socket.inet_aton(hostname))
    except (OSError, ValueError):
        return None


def _is_public_ip(address: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    """Return True only when an IP (including IPv4-mapped IPv6) is globally routable."""
    mapped = getattr(address, "ipv4_mapped", None)
    if mapped is not None:
        address = mapped
    return (
        address.is_global
        and not address.is_private
        and not address.is_loopback
        and not address.is_link_local
        and not address.is_multicast
        and not address.is_reserved
        and not address.is_unspecified
    )


class UnsafeExternalAddressError(ValueError):
    """A hostname or its resolved socket addresses are not public."""


def resolve_public_address(value: object) -> str:
    """Resolve one external URL and return a validated public socket address.

    Every returned address is checked, rather than letting the HTTP client
    select a different record later. The downloader uses this value to pin its
    direct connection; a trusted proxy path performs resolution elsewhere.
    """
    url = safe_external_http_url(value)
    if not url:
        raise UnsafeExternalAddressError("URL 不是允许的外部 HTTP(S) 地址")
    parsed = urlsplit(url)
    hostname = parsed.hostname or ""
    numeric_address = _numeric_host_address(hostname.rstrip("."))
    if numeric_address is not None:
        return str(numeric_address)
    try:
        records = socket.getaddrinfo(
            hostname, parsed.port or (443 if parsed.scheme == "https" else 80),
            type=socket.SOCK_STREAM, proto=socket.IPPROTO_TCP,
        )
    except (socket.gaierror, UnicodeError) as exc:
        raise UnsafeExternalAddressError("外部地址无法安全解析") from exc
    if not records:
        raise UnsafeExternalAddressError("外部地址没有可用解析结果")
    addresses = []
    for record in records:
        address = ipaddress.ip_address(record[4][0].split("%", 1)[0])
        if not _is_public_ip(address):
            raise UnsafeExternalAddressError("外部地址解析到非公网地址")
        addresses.append(str(address))
    return addresses[0]


def safe_external_http_url(value: object) -> str:
    """Return a URL whose literal host is allowed for an external fetch.

    This is deliberately stricter than :func:`safe_http_url`, which is used
    only to render links.  It rejects embedded credentials and direct local or
    non-global numeric addresses. Direct downloads must additionally use
    :func:`resolve_public_address` and pin the connection; a configured proxy
    remains responsible for the actual destination connection.
    """
    url = safe_http_url(value)
    if not url:
        return ""
    try:
        parsed = urlsplit(url)
        # Accessing port forces urlsplit to reject malformed ``host:port``
        # syntax as well as malformed bracketed IPv6 literals.
        _ = parsed.port
        hostname = parsed.hostname
    except ValueError:
        return ""
    if not hostname or parsed.username is not None or parsed.password is not None:
        return ""

    normalized_host = hostname.rstrip(".").casefold()
    if not normalized_host or normalized_host == "localhost" or normalized_host.endswith(
        ".localhost"
    ):
        return ""
    numeric_address = _numeric_host_address(normalized_host)
    if numeric_address is not None and not _is_public_ip(numeric_address):
        return ""
    return url
