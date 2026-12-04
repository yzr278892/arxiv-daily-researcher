"""Shared request identity for every outbound HTTP client.

API providers (arXiv, OpenAlex, Semantic Scholar) ask automated clients to
identify themselves with a contactable User-Agent instead of arriving as
anonymous traffic.  All sources, agents and configuration probes should build
their User-Agent through :func:`build_project_user_agent` so the whole project
presents one identity, with the operator's contact email appended when one is
configured.  The email is never written to logs or reports.
"""

from pathlib import Path

# 标识中的仓库地址保持与各运行环境一致；联系邮箱来自配置，不在此处硬编码。
PROJECT_REPOSITORY_URL = "https://github.com/Link-Z-233/arxiv-daily-researcher"


def project_version() -> str:
    """Read the release version for the request identity, never raising."""
    try:
        version_file = Path(__file__).resolve().parents[2] / "VERSION"
        return version_file.read_text(encoding="utf-8").strip() or "unknown"
    except OSError:
        return "unknown"


def build_project_user_agent(contact_email: str = "") -> str:
    """Return the User-Agent identifying this project to API providers.

    ``contact_email`` is optional: without it the agent still names the
    project and its repository, which is what providers ask for, but an
    address gives them a way to contact a misbehaving client before blocking
    it.
    """
    agent = f"ArxivDailyResearcher/{project_version()} (+{PROJECT_REPOSITORY_URL})"
    email = str(contact_email or "").strip()
    if email:
        agent = f"{agent} mailto:{email}"
    return agent


def configured_user_agent() -> str:
    """Build the User-Agent with the configured arXiv contact email.

    Safe to call before or outside a full settings load (for example from
    configuration probes that run while ``config`` is still importing): any
    failure falls back to the email-less project identity.
    """
    try:
        from config import settings as _settings

        email = getattr(_settings, "ARXIV_CONTACT_EMAIL", "")
    except Exception:
        email = ""
    return build_project_user_agent(email)
