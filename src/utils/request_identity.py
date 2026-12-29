"""Identity sent by outbound paper and metadata requests."""

import re

from utils.updater import REPO_URL, _get_local_version

_VERSION = _get_local_version().lstrip("vV") or "unknown"
PROJECT_USER_AGENT = f"arxiv-daily-researcher/{_VERSION} (+{REPO_URL})"

_EMAIL_ATOM = r"[A-Z0-9!#$%&'*+/=?^_`{|}~-]+"
_DOMAIN_LABEL = r"[A-Z0-9](?:[A-Z0-9-]{0,61}[A-Z0-9])?"
_CONTACT_EMAIL = re.compile(
    rf"{_EMAIL_ATOM}(?:\.{_EMAIL_ATOM})*@{_DOMAIN_LABEL}(?:\.{_DOMAIN_LABEL})+",
    re.ASCII | re.IGNORECASE,
)


def normalize_arxiv_contact_email(value: object) -> str:
    if isinstance(value, str):
        address = value.strip(" \t")
        if not address:
            return ""
        if len(address) <= 254 and _CONTACT_EMAIL.fullmatch(address):
            if len(address.partition("@")[0]) <= 64:
                return address
    raise ValueError("arXiv 联系邮箱格式无效。")
