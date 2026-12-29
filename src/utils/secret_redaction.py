"""Small, configuration-free credential redaction for diagnostic summaries."""

from __future__ import annotations

import re
from collections.abc import Iterable
from urllib.parse import quote, quote_plus, unquote_plus


_SECRET_FIELD = (
    r"(?:api[\s_-]?key|(?:proxy[\s_-]?)?authorization|"
    r"(?:(?:access|refresh|id|bearer)[\s_-]?)?token|"
    r"(?:client[\s_-]?)?secret|password|passwd|pwd)"
)
# Quoted values can contain spaces, separators and escaped quotes. An
# unterminated quoted value is redacted through the end of the diagnostic.
_VALUE = r'''(?:"(?:\\.|[^"\\])*(?:"|$)|'(?:\\.|[^'\\])*(?:'|$)|[^\s,;&<>"'()\[\]{}]+)'''
_FIELD_VALUE = re.compile(
    r"(?P<prefix>\b" + _SECRET_FIELD
    + r'''\b(?:\s+(?:provided|supplied))?["']?\s*[:=]\s*)'''
    + r"(?P<value>(?:(?:bearer|basic)\s+)?" + _VALUE + r")",
    re.IGNORECASE,
)
_AUTH_VALUE = re.compile(r"(\b(?:bearer|basic)\s+)" + _VALUE, re.IGNORECASE)
_NETWORK_URL = re.compile(r"""\b(?:https?|socks5h?)://[^\s<>"']+""", re.IGNORECASE)
_URL_USERINFO = re.compile(r'''(\b[a-z][a-z0-9+.-]*://)[^/\s?#<>"']+@''', re.IGNORECASE)
_QUERY_VALUE = re.compile(r'''([?&#])([^?&#=\s<>"']+)=([^&#\s<>"']*)''')
_SECRET_QUERY_NAMES = {
    "apikey", "xapikey", "xgoogapikey", "key", "auth", "authorization",
    "token", "accesstoken", "refreshtoken", "idtoken", "bearertoken",
    "secret", "clientsecret", "password", "passwd", "pwd",
    "signature", "sig", "code", "state",
}
_KEY_PREFIX = re.compile(r"\b(?:sk|rk|pk)-[A-Za-z0-9_-]+", re.IGNORECASE)
_JWT = re.compile(r"\beyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]*")


def _redact_query(match: re.Match[str]) -> str:
    name = re.sub(r"[\s_-]", "", unquote_plus(match[2])).lower()
    return f"{match[1]}{match[2]}=***" if name in _SECRET_QUERY_NAMES else match[0]


def _redact_field(match: re.Match[str]) -> str:
    value = match["value"]
    replacement = value[0] + "***" + value[0] if value[0] in "\"'" else "***"
    return match["prefix"] + replacement


def redact_credentials(
    value: object, *, limit: int = 600, secrets: Iterable[str] = (), hide_urls: bool = False
) -> str:
    """Redact credentials, then compact whitespace and bound the output.

    ``secrets`` optionally supplies known values for errors that echo a secret
    without a recognizable field name. URL-escaped copies are covered too.
    Set ``hide_urls`` for external notices to also hide secrets embedded in URL paths.
    No settings, environment variables, SDK clients or stored data are read.
    """
    if value is None:
        return ""
    rendered = str(value)
    known_values = set()
    for secret in (secrets,) if isinstance(secrets, str) else secrets:
        if isinstance(secret, str) and secret:
            known_values.update((secret, quote(secret, safe=""), quote_plus(secret, safe="")))
    for secret in sorted(known_values, key=len, reverse=True):
        rendered = rendered.replace(secret, "***")

    if hide_urls:
        rendered = _NETWORK_URL.sub("<链接已隐藏>", rendered)

    # URL values must be removed before generic field matching, whose
    # separators intentionally preserve nearby HTTP/parameter diagnostics.
    rendered = _URL_USERINFO.sub(r"\1***@", rendered)
    rendered = _QUERY_VALUE.sub(_redact_query, rendered)
    rendered = _FIELD_VALUE.sub(_redact_field, rendered)
    rendered = _AUTH_VALUE.sub(r"\1***", rendered)
    rendered = _KEY_PREFIX.sub(lambda match: match[0][:3] + "***", rendered)
    rendered = _JWT.sub("***", rendered)
    return " ".join(rendered.split())[: max(0, int(limit))]
