"""Per-client LLM proxy routing shared by the worker and thin WebUI.

Callers resolve the saved enable/scope switches before passing a proxy URL.
Without that override, HTTP clients retain their normal environment settings.
No process environment or worker configuration is imported or changed here.
"""
from __future__ import annotations

from ipaddress import ip_address, ip_network
import re
from typing import Any
from urllib.parse import urlsplit


def bypass_proxy(url: str, no_proxy: str) -> bool:
    """Match comma/whitespace-separated host, suffix, IP, CIDR or port rules."""
    try:
        target = urlsplit(url)
        host = (target.hostname or "").lower().rstrip(".")
        port = target.port or {"http": 80, "https": 443}.get(target.scheme)
    except ValueError:
        return False
    if not host:
        return False
    try:
        address = ip_address(host)
    except ValueError:
        address = None

    for entry in re.split(r"[,\s]+", str(no_proxy or "").strip()):
        if not entry:
            continue
        if entry == "*":
            return True
        if "/" in entry and "://" not in entry:
            try:
                if address is not None and address in ip_network(entry, strict=False):
                    return True
            except ValueError:
                pass
            continue
        # Recognize an IPv6 literal before parsing host:port syntax.
        try:
            rule_address = ip_address(entry.strip("[]"))
        except ValueError:
            rule_address = None
        if rule_address is not None:
            if address == rule_address:
                return True
            continue
        try:
            rule = urlsplit(entry if "://" in entry else "//" + entry)
            rule_host = (rule.hostname or "").lower().rstrip(".")
            rule_port = rule.port
        except ValueError:
            continue
        if rule.scheme and rule.scheme != target.scheme:
            continue
        if rule_port is not None and rule_port != port:
            continue
        if rule_host.startswith("*."):
            rule_host = rule_host[2:]
        rule_host = rule_host.lstrip(".")
        if rule_host and (host == rule_host or host.endswith("." + rule_host)):
            return True
    return False


def httpx_proxy_kwargs(url: str, *, proxy_url: str = "", no_proxy: str = "") -> dict[str, Any]:
    """HTTPX options for one destination, including an explicit direct route."""
    proxy = str(proxy_url or "").strip()
    if not proxy:
        return {"proxy": None, "trust_env": True}
    if bypass_proxy(url, no_proxy):
        # Passing proxy=None alone would re-enable HTTP(S)_PROXY.
        return {"proxy": None, "trust_env": False}
    return {"proxy": proxy, "trust_env": True}


def requests_proxy_kwargs(url: str, *, proxy_url: str = "", no_proxy: str = "") -> dict[str, Any]:
    """Requests options that keep ambient defaults unless explicitly overridden."""
    proxy = str(proxy_url or "").strip()
    if not proxy:
        return {}
    if bypass_proxy(url, no_proxy):
        # Empty values override environment proxies without disabling custom
        # CA bundles or mutating the shared requests/session environment.
        return {"proxies": {"http": "", "https": "", "all": ""}}
    return {"proxies": {"http": proxy, "https": proxy}}
