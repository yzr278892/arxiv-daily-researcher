"""Best-effort, privacy-safe observability for real LLM calls.

The health panel deliberately does *not* send a synthetic completion request:
it only summarizes the final outcome of calls the user has already asked the
application to make.  This module keeps the recording callback optional so
agents remain usable in isolated tools and tests without writing to a user's
database.
"""

from __future__ import annotations

import hashlib
import json
import logging
import threading
from pathlib import Path
from typing import Callable, Optional, Protocol

from httpx import InvalidURL, URL

from utils.llm_providers import provider_secret_key
from utils.secret_redaction import redact_credentials


logger = logging.getLogger(__name__)


class _LLMHealthStore(Protocol):
    """The small store surface needed by a health recorder callback."""

    def record_llm_health_event(
        self,
        role: str,
        model: str,
        success: bool,
        error_summary: Optional[str] = None,
        *,
        auth_mode: str = "",
        provider_id: str = "",
        connection_fingerprint: str = "",
    ) -> None: ...


LLMHealthRecorder = Callable[[str, str, bool, Optional[BaseException]], None]


def safe_llm_error_summary(
    error: Optional[BaseException | str], *, limit: int = 360
) -> Optional[str]:
    """Return a compact error explanation without credentials or URL secrets.

    Provider SDKs can put useful DNS/HTTP details on a chained exception, but
    occasionally include an API key in a header or URL.  The result is safe to
    persist and display in the local WebUI; it is not intended to be a full
    traceback.
    """
    if error is None:
        return None

    details: list[str] = []
    if isinstance(error, BaseException):
        current: Optional[BaseException] = error
        seen: set[int] = set()
        while current is not None and id(current) not in seen and len(details) < 4:
            seen.add(id(current))
            detail = str(current).strip()
            if detail and detail not in details:
                details.append(detail)
            current = current.__cause__ or current.__context__
    else:
        detail = str(error).strip()
        if detail:
            details.append(detail)

    rendered = " -> ".join(details)
    if not rendered:
        return None
    return redact_credentials(rendered, limit=max(40, int(limit)))


def _endpoint_identity(base_url: object) -> tuple[str, str, int, str] | None:
    """Use the same URL normalization as the OpenAI-compatible client."""
    try:
        url = URL(str(base_url or "").strip())
    except (InvalidURL, ValueError):
        return None
    if url.scheme not in {"http", "https"} or not url.raw_host:
        return None
    port = url.port if url.port is not None else (443 if url.scheme == "https" else 80)
    path = url.raw_path.partition(b"?")[0].rstrip(b"/").decode("ascii")
    return url.scheme, url.raw_host.decode("ascii"), port, path


def llm_health_connection_fingerprint(
    auth_mode: str,
    provider_id: str,
    *,
    base_url: object = None,
    subscription_account_id: str | None = None,
) -> str:
    """Match call and settings identities without storing endpoints or registrations."""
    if auth_mode == "subscription":
        identity = subscription_account_id
    elif auth_mode == "api_key":
        identity = _endpoint_identity(base_url)
    else:
        return ""
    if not identity:
        return ""
    value = json.dumps([auth_mode, provider_id, identity], ensure_ascii=True)
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _connection_identity(model_config: object, client: object) -> tuple[str, str, str]:
    """Identify the connection used by a call without persisting connection details."""
    mode = getattr(model_config, "auth_mode", "api_key")
    account_id = None
    base_url = None
    if mode == "subscription":
        provider_id = (getattr(client, "subscription_provider", None)
                       or getattr(model_config, "subscription_provider", ""))
        account_id = (getattr(client, "subscription_account_id", None)
                      or getattr(model_config, "subscription_account_id", None))
    else:
        provider_id = getattr(model_config, "provider_id", "")
        base_url = getattr(client, "base_url", None) or getattr(model_config, "base_url", "")

    try:
        provider_secret_key(provider_id)
    except ValueError:
        provider_id = ""
    fingerprint = llm_health_connection_fingerprint(
        mode, provider_id, base_url=base_url,
        subscription_account_id=account_id if isinstance(account_id, str) else None,
    )
    return mode, provider_id, fingerprint


class _StoreRecorder:
    def __init__(self, *, store: _LLMHealthStore | None = None, db_path: Path | None = None):
        self._store = store
        self._owns_store = store is None
        self._db_path = db_path
        self._lock = threading.Lock()

    def close(self) -> None:
        if not self._owns_store:
            return
        with self._lock:
            store = self._store
            self._store = None
        if store is not None and hasattr(store, "close"):
            try:
                store.close()
            except Exception:
                pass

    def __call__(
        self,
        role: str,
        model: str,
        success: bool,
        error: Optional[BaseException] = None,
    ) -> None:
        self.record(role, model, success, error)

    def record(
        self,
        role: str,
        model: str,
        success: bool,
        error: Optional[BaseException] = None,
        *,
        model_config: object = None,
        client: object = None,
    ) -> None:
        try:
            if self._store is None:
                with self._lock:
                    if self._store is None:
                        from utils.daily_research_store import DailyResearchStore

                        self._store = DailyResearchStore(self._db_path)
            detail = safe_llm_error_summary(error)
            if model_config is None:
                self._store.record_llm_health_event(role, model, success, detail)
            else:
                mode, provider_id, fingerprint = _connection_identity(model_config, client)
                self._store.record_llm_health_event(
                    role, model, success, detail,
                    auth_mode=mode, provider_id=provider_id, connection_fingerprint=fingerprint,
                )
        except Exception:
            # Observability must never make a completed analysis/retry fail.
            logger.debug("LLM 健康事件写入失败", exc_info=True)


def record_llm_health(
    recorder: LLMHealthRecorder | None,
    role: str,
    model: str,
    success: bool,
    error: Optional[BaseException] = None,
    *,
    model_config: object = None,
    client: object = None,
) -> None:
    """Supply connection details to the store recorder and keep custom callbacks usable."""
    if isinstance(recorder, _StoreRecorder):
        recorder.record(role, model, success, error, model_config=model_config, client=client)
    elif recorder is not None:
        recorder(role, model, success, error)


def make_llm_health_recorder(store: _LLMHealthStore) -> LLMHealthRecorder:
    """Build a non-fatal recorder bound to one authoritative SQLite store."""
    return _StoreRecorder(store=store)


def make_database_llm_health_recorder(db_path: Path) -> LLMHealthRecorder:
    """Build a recorder that opens SQLite only if a real call actually occurs.

    This is useful for maintenance/trend entry points where LLM work may be
    disabled or a request may finish before it reaches an LLM stage.  The
    lazy construction also keeps dry-run and unit-test paths read-only.
    """
    return _StoreRecorder(db_path=Path(db_path))
