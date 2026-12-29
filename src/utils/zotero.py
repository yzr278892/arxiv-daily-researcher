"""Bounded Zotero library access and safe bibliographic metadata parsing."""

from __future__ import annotations

import hashlib
import json
import math
import re
from contextlib import contextmanager
from dataclasses import dataclass
import os
from pathlib import Path
import secrets
import tempfile
import time
from collections import OrderedDict
from copy import deepcopy
from datetime import timezone
from email.utils import parsedate_to_datetime
from threading import Lock, RLock
from typing import Any, Callable
from urllib.parse import quote, urlparse

import requests


API_ROOT = "https://api.zotero.org"
PAGE_SIZE = 100
MAX_COLLECTIONS = 500
MAX_SELECTED_COLLECTIONS = 20
MAX_INCLUDED_COLLECTIONS = 50
MAX_ITEMS = 2000
MAX_GROUPS = 200
MAX_PDF_BYTES = 25 * 1024 * 1024
MAX_BACKOFF_WAIT_SECONDS = 30
METADATA_CACHE_TTL_SECONDS = 60.0
_MAX_METADATA_CACHE_ENTRIES = 128
_RUNTIME_STATE_LOCK = RLock()
_METADATA_CACHE: OrderedDict[tuple[str, ...], tuple[float, list[dict[str, Any]]]] = OrderedDict()
_METADATA_FETCH_LOCKS = tuple(RLock() for _ in range(16))
_METADATA_INVALIDATION_SERIAL = 0
_SERVER_BACKOFFS: OrderedDict[tuple[str, ...], float] = OrderedDict()
_PDF_REDIRECT_HOSTS = frozenset({"arxiv.org", "export.arxiv.org"})
_UPLOAD_HOST_RE = re.compile(
    r"(?:[a-z0-9][a-z0-9.-]*\.)?s3(?:[.-][a-z0-9-]+)?\.amazonaws\.com\Z",
    re.IGNORECASE,
)
_ARXIV_ID = re.compile(r"(?:\d{4}\.\d{4,5}|[a-z.-]+/\d{7})(?:v\d+)?\Z", re.IGNORECASE)
_ZOTERO_SAVE_LOCK = RLock()
_ZOTERO_ITEM_LOCKS_GUARD = Lock()
_ZOTERO_ITEM_LOCKS: dict[tuple[str, str, str], tuple[Lock, int]] = {}


@contextmanager
def _zotero_item_pdf_lock(kind: str, library_id: str, item_key: str):
    """Serialize PDF attachment checks/uploads per Zotero item without blocking other papers."""
    key = (kind, library_id, item_key)
    with _ZOTERO_ITEM_LOCKS_GUARD:
        lock, waiters = _ZOTERO_ITEM_LOCKS.get(key, (Lock(), 0))
        _ZOTERO_ITEM_LOCKS[key] = (lock, waiters + 1)
    try:
        with lock:
            yield
    finally:
        with _ZOTERO_ITEM_LOCKS_GUARD:
            current_lock, current_waiters = _ZOTERO_ITEM_LOCKS[key]
            if current_waiters <= 1:
                _ZOTERO_ITEM_LOCKS.pop(key, None)
            else:
                _ZOTERO_ITEM_LOCKS[key] = (current_lock, current_waiters - 1)


@dataclass
class _DownloadedPdf:
    path: Path
    size: int
    md5: str

    def close(self) -> None:
        try:
            self.path.unlink(missing_ok=True)
        except OSError:
            pass


class _MultipartFileStream:
    """Stream prefix + PDF file + suffix to object storage without 3x RAM copies."""

    def __init__(self, prefix: bytes, path: Path, suffix: bytes, file_size: int) -> None:
        self._prefix = prefix
        self._suffix = suffix
        self._path = path
        self._total = len(prefix) + file_size + len(suffix)
        self._prefix_pos = 0
        self._suffix_pos = 0
        self._handle = path.open("rb")
        self._file_done = False

    def __len__(self) -> int:
        return self._total

    def __enter__(self) -> "_MultipartFileStream":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()

    def read(self, size: int = -1) -> bytes:
        if size is None or size < 0:
            chunks = []
            while True:
                part = self.read(65536)
                if not part:
                    break
                chunks.append(part)
            return b"".join(chunks)
        remaining = size
        out = bytearray()
        if remaining > 0 and self._prefix_pos < len(self._prefix):
            take = self._prefix[self._prefix_pos : self._prefix_pos + remaining]
            self._prefix_pos += len(take)
            out.extend(take)
            remaining -= len(take)
        if remaining > 0 and not self._file_done:
            chunk = self._handle.read(remaining)
            if chunk:
                out.extend(chunk)
                remaining -= len(chunk)
            else:
                self._file_done = True
        if remaining > 0 and self._file_done and self._suffix_pos < len(self._suffix):
            take = self._suffix[self._suffix_pos : self._suffix_pos + remaining]
            self._suffix_pos += len(take)
            out.extend(take)
            remaining -= len(take)
        return bytes(out)

    def close(self) -> None:
        try:
            self._handle.close()
        except OSError:
            pass
_COLLECTION_KEY = re.compile(r"[A-Z0-9]{8}\Z")
_DOI = re.compile(r"10\.\d{4,9}/\S+", re.IGNORECASE)
_ARXIV = re.compile(
    r"(?:arxiv(?:\.org/(?:abs|pdf)/|\s*:\s*|\s+))"
    r"((?:\d{4}\.\d{4,5}|[a-z.-]+/\d{7})(?:v\d+)?)",
    re.IGNORECASE,
)
_HTTP_ERROR_CODES = {
    "401": "permission_denied",
    "403": "permission_denied",
    "404": "not_found",
    "409": "write_conflict",
    "412": "write_conflict",
    "413": "storage_quota",
    "429": "rate_limited",
}
_PDF_FAILURE_REASONS = {
    "storage_quota": "Zotero 存储空间不足，请释放空间后重试。",
    "permission_denied": "Zotero 没有授予所需的附件访问权限，请检查 API Key 和文库权限。",
    "network_error": "附件传输连接失败，请检查网络和代理后重试。",
    "rate_limited": "Zotero 请求受限，请等待后重试。",
    "not_found": "Zotero 文库或附件已不存在，请重新检查文库。",
    "write_conflict": "Zotero 文库被锁定或附件已更新，请稍后重试。",
}


class ZoteroError(ValueError):
    """A safe, user-facing Zotero configuration or API failure."""

    def __init__(self, message: str, *, code: str = "") -> None:
        super().__init__(message)
        self.code = code


class SelectedZoteroItems(list[dict[str, Any]]):
    """Keep the existing list contract while describing a bounded read."""

    def __init__(
        self, items=(), *, truncated: bool = False, read_count: int = 0
    ) -> None:
        super().__init__(items)
        self.truncated = truncated
        self.read_count = read_count


def _pdf_failure_details(error: ZoteroError, *, status: str) -> tuple[str, str]:
    if status == "unknown":
        summary = "文献条目已保存，暂时无法确认 PDF 附件状态。"
        fallback = "status_unknown"
    else:
        summary = "PDF 上传失败，文献条目已保存。"
        fallback = "upload_failed"
    # Never return a raw response or transport exception. Codes select a
    # fixed reason whose wording still makes the saved parent item explicit.
    code = error.code if error.code in _PDF_FAILURE_REASONS else fallback
    return code, summary + _PDF_FAILURE_REASONS.get(code, "")


def validate_scope(kind: object, library_id: object, collection_keys: object) -> tuple[str, str, list[str]]:
    kind = str(kind or "").strip().lower()
    library_id = str(library_id or "").strip()
    if kind not in {"user", "group"}:
        raise ZoteroError("Zotero 文库类型必须是个人或群组。")
    if not library_id.isascii() or not library_id.isdecimal() or not 1 <= len(library_id) <= 20 or int(library_id) == 0:
        raise ZoteroError("Zotero 文库 ID 必须是数字。")
    if not isinstance(collection_keys, list) or len(collection_keys) > MAX_SELECTED_COLLECTIONS:
        raise ZoteroError("最多可选择 20 个 Zotero 集合。")
    normalized: list[str] = []
    for value in collection_keys:
        if not isinstance(value, str) or not _COLLECTION_KEY.fullmatch(value.strip().upper()):
            raise ZoteroError("Zotero 集合 Key 必须是 8 位字母或数字。")
        key = value.strip().upper()
        if key not in normalized:
            normalized.append(key)
    return kind, library_id, normalized


def validate_saved_scope(
    kind: object, library_id: object, collection_keys: object
) -> tuple[str, str, list[str]]:
    """Allow a blank, not-yet-configured library without masking bad values."""
    empty = library_id is None or library_id == ""
    normalized_kind, normalized_id, normalized_keys = validate_scope(
        kind, "1" if empty else library_id, collection_keys
    )
    if empty and normalized_keys:
        raise ZoteroError("请先填写 Zotero 文库 ID，再选择集合。")
    return normalized_kind, "" if empty else normalized_id, normalized_keys


def _safe_wait(value: object, *, default: float = 0) -> float:
    try:
        delay = float(str(value))
    except (TypeError, ValueError):
        try:
            retry_at = parsedate_to_datetime(str(value))
            if retry_at.tzinfo is None:
                retry_at = retry_at.replace(tzinfo=timezone.utc)
            delay = max(0.0, retry_at.timestamp() - time.time())
        except (TypeError, ValueError, OverflowError):
            delay = default
    return max(0.0, delay) if math.isfinite(delay) else default


def _normalize_match(value: object) -> str:
    return " ".join(str(value or "").split()).casefold()


class ZoteroClient:
    """Use fixed Zotero API paths; never accept a caller-supplied URL."""

    def __init__(self, api_key: str, *, proxy_url: str = "", session: requests.Session | None = None):
        if not isinstance(api_key, str) or not api_key.strip():
            raise ZoteroError("请先保存 Zotero API Key。")
        self.session = session or requests.Session()
        self.session.trust_env = False
        if proxy_url:
            self.session.proxies.update({"http": proxy_url, "https": proxy_url})
        self.api_key = api_key.strip()
        self.headers = {
            "Zotero-API-Key": self.api_key,
            "Zotero-API-Version": "3",
            "Accept": "application/json",
        }
        proxy_settings = json.dumps(
            getattr(self.session, "proxies", {}) or {}, sort_keys=True, default=str
        )
        self._request_scope = (
            hashlib.sha256(self.api_key.encode()).hexdigest(),
            hashlib.sha256(proxy_settings.encode()).hexdigest(),
        )
        self._next_request_at = 0.0

    def invalidate_metadata_cache(self, kind: str | None = None, library_id: str | None = None) -> None:
        """Forget metadata for these credentials without bypassing server backoff.

        An omitted library clears its library list and all collection lists.
        The serial prevents an in-flight fetch from reinstating invalidated
        data after a settings change or an authorization failure.
        """
        global _METADATA_INVALIDATION_SERIAL
        suffix = None
        if kind is not None or library_id is not None:
            kind, library_id, _ = validate_scope(kind, library_id, [])
            suffix = ("collections", kind, library_id)
        with _RUNTIME_STATE_LOCK:
            for key in list(_METADATA_CACHE):
                if key[:2] == self._request_scope and (suffix is None or key[2:] == suffix):
                    del _METADATA_CACHE[key]
            _METADATA_INVALIDATION_SERIAL += 1

    def _cached_metadata(
        self,
        suffix: tuple[str, ...],
        loader: Callable[[], list[dict[str, Any]]],
        *,
        force_refresh: bool,
    ) -> list[dict[str, Any]]:
        key = (*self._request_scope, *suffix)
        # A fixed lock pool bounds memory while coalescing concurrent reads
        # of the same metadata, including requests from newly created clients.
        with _METADATA_FETCH_LOCKS[hash(key) % len(_METADATA_FETCH_LOCKS)]:
            with _RUNTIME_STATE_LOCK:
                cached = _METADATA_CACHE.get(key)
                if not force_refresh and cached and cached[0] > time.monotonic():
                    _METADATA_CACHE.move_to_end(key)
                    return deepcopy(cached[1])
                _METADATA_CACHE.pop(key, None)
                serial = _METADATA_INVALIDATION_SERIAL
            items = loader()
            with _RUNTIME_STATE_LOCK:
                if serial == _METADATA_INVALIDATION_SERIAL:
                    _METADATA_CACHE[key] = (
                        time.monotonic() + METADATA_CACHE_TTL_SECONDS, deepcopy(items)
                    )
                    _METADATA_CACHE.move_to_end(key)
                    while len(_METADATA_CACHE) > _MAX_METADATA_CACHE_ENTRIES:
                        _METADATA_CACHE.popitem(last=False)
            return deepcopy(items)

    def _wait_for_api(self) -> None:
        """Honor a server deadline without holding a WebUI request for minutes."""
        started = time.monotonic()
        while True:
            now = time.monotonic()
            with _RUNTIME_STATE_LOCK:
                deadline = max(self._next_request_at, _SERVER_BACKOFFS.get(self._request_scope, 0))
                if deadline <= now:
                    _SERVER_BACKOFFS.pop(self._request_scope, None)
                    return
            if deadline - started > MAX_BACKOFF_WAIT_SECONDS:
                raise ZoteroError("Zotero 要求稍后重试，请等待后再同步。", code="rate_limited")
            time.sleep(deadline - now)
            # Another response may have extended the shared deadline while
            # this client slept. Recheck within the same total wait budget.

    def _record_backoff(self, response: Any, *, retry_default: float = 2.0) -> None:
        """Successful responses remain usable; their delay applies to the next call."""
        headers = response.headers
        retry_after = _safe_wait(
            headers.get("Retry-After"),
            default=retry_default if response.status_code == 429 else 0,
        )
        delay = max(_safe_wait(headers.get("Backoff")), retry_after)
        if delay:
            with _RUNTIME_STATE_LOCK:
                self._next_request_at = max(
                    self._next_request_at,
                    _SERVER_BACKOFFS.get(self._request_scope, 0),
                    time.monotonic() + delay,
                )
                _SERVER_BACKOFFS[self._request_scope] = self._next_request_at
                _SERVER_BACKOFFS.move_to_end(self._request_scope)
                now = time.monotonic()
                for scope, deadline in list(_SERVER_BACKOFFS.items()):
                    if deadline <= now:
                        del _SERVER_BACKOFFS[scope]
                while len(_SERVER_BACKOFFS) > _MAX_METADATA_CACHE_ENTRIES:
                    _SERVER_BACKOFFS.popitem(last=False)

    def _request_json(
        self, path: str, params: dict[str, Any], *,
        result_metadata: dict[str, int] | None = None,
    ) -> Any:
        if not path.startswith("/") or ".." in path or "?" in path:
            raise ZoteroError("Zotero 请求路径无效。")
        for attempt in range(3):
            self._wait_for_api()
            try:
                response = self.session.get(
                    API_ROOT + path,
                    headers=self.headers,
                    params=params,
                    timeout=(5, 20),
                    allow_redirects=False,
                    stream=True,
                )
            except requests.RequestException:
                # The key-info route contains the API key in its path.  Do not
                # chain a requests exception that could expose the full URL.
                raise ZoteroError("连接 Zotero 失败，请检查网络和文库设置。", code="network_error") from None
            try:
                self._record_backoff(response, retry_default=2.0 * (attempt + 1))
                error_code = _HTTP_ERROR_CODES.get(str(response.status_code), "")
                if response.status_code in {401, 403, 404}:
                    self.invalidate_metadata_cache()
                if response.status_code == 429:
                    if attempt == 2:
                        raise ZoteroError("Zotero 请求过于频繁，请稍后重试。", code=error_code)
                    continue
                if response.status_code in {401, 403}:
                    raise ZoteroError("Zotero API Key 无效或没有该文库的读取权限。", code=error_code)
                if response.status_code == 404:
                    raise ZoteroError("Zotero 文库或集合不存在，或当前密钥无权读取。", code=error_code)
                if response.status_code != 200:
                    raise ZoteroError(f"Zotero 返回 HTTP {response.status_code}，请稍后重试。")
                chunks: list[bytes] = []
                size = 0
                for chunk in response.iter_content(chunk_size=65536):
                    size += len(chunk)
                    if size > 8 * 1024 * 1024:
                        raise ZoteroError("Zotero 单页结果过大，请缩小集合范围。")
                    chunks.append(chunk)
                payload = json.loads(b"".join(chunks))
                if result_metadata is not None:
                    result_metadata.clear()
                    for header, name in (
                        ("Total-Results", "total_results"),
                        ("Last-Modified-Version", "library_version"),
                    ):
                        value = str(response.headers.get(header, ""))
                        if value.isascii() and value.isdecimal() and len(value) <= 20:
                            result_metadata[name] = int(value)
            except requests.RequestException:
                raise ZoteroError("读取 Zotero 数据中断，请稍后重试。", code="network_error") from None
            except (ValueError, UnicodeError) as exc:
                if isinstance(exc, ZoteroError):
                    raise
                raise ZoteroError("Zotero 返回的数据不是有效 JSON。") from exc
            finally:
                response.close()
            return payload
        raise ZoteroError("Zotero 请求未完成。")

    @staticmethod
    def _scope_path(kind: str, library_id: str, suffix: str) -> str:
        kind, library_id, _ = validate_scope(kind, library_id, [])
        if not suffix or suffix.startswith("/") or ".." in suffix or "?" in suffix:
            raise ZoteroError("Zotero 请求路径无效。")
        return f"/{kind}s/{library_id}/{suffix}"

    def _write_request(
        self,
        method: str,
        path: str,
        *,
        payload: Any = None,
        form: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
        expected: tuple[int, ...] = (200, 201, 204),
    ) -> Any:
        if not path.startswith("/") or ".." in path or "?" in path:
            raise ZoteroError("Zotero 请求路径无效。")
        request_headers = dict(self.headers)
        if form is None:
            request_headers["Content-Type"] = "application/json"
        if headers:
            request_headers.update(headers)
        self._wait_for_api()
        try:
            response = self.session.request(
                method,
                API_ROOT + path,
                headers=request_headers,
                json=payload if form is None else None,
                data=form,
                timeout=(5, 30),
                allow_redirects=False,
            )
        except requests.RequestException:
            raise ZoteroError("连接 Zotero 失败，文献尚未确认写入。", code="network_error") from None
        try:
            self._record_backoff(response)
            error_code = _HTTP_ERROR_CODES.get(str(response.status_code), "")
            if response.status_code in {401, 403, 404}:
                self.invalidate_metadata_cache()
            if response.status_code in {401, 403}:
                raise ZoteroError("Zotero API Key 没有该文库的写入权限。", code=error_code)
            if response.status_code == 404:
                raise ZoteroError("Zotero 文库、集合或条目已不存在。", code=error_code)
            if response.status_code == 409:
                raise ZoteroError("Zotero 文库当前被锁定，请稍后重试。", code=error_code)
            if response.status_code == 412:
                raise ZoteroError("Zotero 文献刚刚发生变化，请重新点击保存。", code=error_code)
            if response.status_code == 413:
                raise ZoteroError("Zotero 存储空间不足，文献条目未能完整写入。", code=error_code)
            if response.status_code == 429:
                raise ZoteroError("Zotero 请求过于频繁，请稍后重试。", code=error_code)
            if response.status_code not in expected:
                raise ZoteroError(f"Zotero 返回 HTTP {response.status_code}，请稍后重试。")
            if response.status_code == 204 or not response.content:
                return None
            if len(response.content) > 2 * 1024 * 1024:
                raise ZoteroError("Zotero 返回的数据过大。")
            try:
                return response.json()
            except (ValueError, json.JSONDecodeError):
                raise ZoteroError("Zotero 返回的数据格式无效。") from None
        finally:
            response.close()

    def _library_write_access(self, kind: str, library_id: str) -> None:
        libraries = self.libraries()
        library = next(
            (row for row in libraries if row.get("kind") == kind and row.get("id") == library_id),
            None,
        )
        if library is None:
            raise ZoteroError("当前 Zotero API Key 无法访问所选文库。")
        if not library.get("can_write"):
            raise ZoteroError("Zotero API Key 没有该文库的写入权限。")

    @staticmethod
    def _item_key(row: Any) -> str:
        if not isinstance(row, dict):
            return ""
        data = row.get("data") if isinstance(row.get("data"), dict) else {}
        key = str(row.get("key") or data.get("key") or "").upper()
        return key if _COLLECTION_KEY.fullmatch(key) else ""

    def _find_existing(
        self,
        kind: str,
        library_id: str,
        item: dict[str, Any],
        *,
        query: str,
    ) -> dict[str, Any] | None:
        path = self._scope_path(kind, library_id, "items")
        aliases = {str(item.get("identity") or "")}
        arxiv_id = str(item.get("archiveLocation") or "")
        if _ARXIV_ID.fullmatch(arxiv_id):
            aliases.add(
                "arxiv:" + re.sub(r"v\d+\Z", "", arxiv_id, flags=re.IGNORECASE).lower()
            )
        aliases.discard("")
        start = 0
        for _ in range(5):
            page = self._request_json(path, {
                "format": "json", "limit": PAGE_SIZE, "start": start,
                "q": query[:200], "qmode": "everything",
            })
            if not isinstance(page, list):
                raise ZoteroError("Zotero 返回的数据格式无效。")
            for row in page:
                if not isinstance(row, dict) or not self._item_key(row):
                    continue
                normalized = normalize_item(row)
                if aliases and normalized and aliases.intersection(normalized.get("aliases") or []):
                    return row
                data = row.get("data") if isinstance(row.get("data"), dict) else {}
                if not aliases:
                    same_title = _normalize_match(data.get("title")) == _normalize_match(item.get("title"))
                    same_url = str(data.get("url") or "").rstrip("/") == str(item.get("url") or "").rstrip("/")
                    candidate_creators = item.get("creators") if isinstance(item.get("creators"), list) else []
                    existing_creators = data.get("creators") if isinstance(data.get("creators"), list) else []
                    candidate_author = _normalize_match(candidate_creators[0].get("name")) if candidate_creators and isinstance(candidate_creators[0], dict) else ""
                    existing_author = _normalize_match(existing_creators[0].get("name")) if existing_creators and isinstance(existing_creators[0], dict) else ""
                    same_bibliography = bool(
                        candidate_author and existing_author and candidate_author == existing_author
                        and item.get("date") and item.get("date") == data.get("date")
                    )
                    if same_title and ((bool(item.get("url")) and same_url) or (not item.get("url") and same_bibliography)):
                        return row
            if len(page) < PAGE_SIZE:
                return None
            start += len(page)
        return None

    @staticmethod
    def _item_write_result(payload: Any) -> str:
        if not isinstance(payload, dict):
            raise ZoteroError("Zotero 未确认文献条目写入结果。")
        successful = payload.get("successful") or payload.get("success")
        if isinstance(successful, dict):
            row = successful.get("0")
            key = ZoteroClient._item_key(row)
            if not key and isinstance(row, str):
                key = row.upper()
            if key and _COLLECTION_KEY.fullmatch(key):
                return key
        failed = payload.get("failed")
        failure = failed.get("0") if isinstance(failed, dict) else None
        code = _HTTP_ERROR_CODES.get(str(failure.get("code")), "") if isinstance(failure, dict) else ""
        raise ZoteroError("Zotero 未确认文献条目写入结果，请检查文库后再重试。", code=code)

    def _attach_existing_to_collection(
        self, kind: str, library_id: str, row: dict[str, Any], collection_key: str
    ) -> dict[str, Any]:
        key = self._item_key(row)
        data = row.get("data") if isinstance(row.get("data"), dict) else {}
        collections = data.get("collections") if isinstance(data.get("collections"), list) else []
        normalized = [
            value.upper() for value in collections
            if isinstance(value, str) and _COLLECTION_KEY.fullmatch(value.upper())
        ]
        if collection_key not in normalized:
            version = row.get("version") or data.get("version")
            try:
                version = int(version)
            except (TypeError, ValueError):
                raise ZoteroError("无法确认 Zotero 文献版本，请稍后重试。") from None
            self._write_request(
                "PATCH",
                self._scope_path(kind, library_id, f"items/{key}"),
                payload={"collections": [*normalized, collection_key]},
                headers={"If-Unmodified-Since-Version": str(version)},
            )
            normalized.append(collection_key)
        return {**row, "data": {**data, "collections": normalized}}

    def _download_arxiv_pdf(self, arxiv_id: str) -> bytes | None:
        arxiv_id = str(arxiv_id or "").strip()
        if not _ARXIV_ID.fullmatch(arxiv_id):
            return None
        canonical_id = re.sub(r"v\d+\Z", "", arxiv_id, flags=re.IGNORECASE)
        url = f"https://arxiv.org/pdf/{quote(canonical_id, safe='/')}.pdf"
        for redirect_count in range(4):
            parsed = urlparse(url)
            try:
                valid_port = parsed.port in (None, 443)
            except ValueError:
                return None
            if (
                parsed.scheme != "https" or parsed.hostname not in _PDF_REDIRECT_HOSTS
                or parsed.username or parsed.password or not valid_port
            ):
                return None
            try:
                response = self.session.get(
                    url,
                    headers={"Accept": "application/pdf"},
                    timeout=(8, 45),
                    allow_redirects=False,
                    stream=True,
                )
            except requests.RequestException:
                return None
            try:
                if response.status_code in {301, 302, 303, 307, 308}:
                    if redirect_count >= 3:
                        return None
                    location = response.headers.get("Location") or ""
                    next_url = requests.compat.urljoin(url, location)
                    next_parsed = urlparse(next_url)
                    try:
                        valid_port = next_parsed.port in (None, 443)
                    except ValueError:
                        return None
                    if (
                        next_parsed.scheme != "https"
                        or next_parsed.hostname not in _PDF_REDIRECT_HOSTS
                        or next_parsed.username
                        or next_parsed.password
                        or not valid_port
                    ):
                        return None
                    url = next_url
                    continue
                if response.status_code != 200:
                    return None
                content_type = str(response.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
                if content_type not in {"application/pdf", "application/octet-stream"}:
                    return None
                length = response.headers.get("Content-Length")
                if length:
                    try:
                        if int(length) > MAX_PDF_BYTES:
                            return None
                    except ValueError:
                        return None
                fd, tmp_name = tempfile.mkstemp(prefix="adr-zotero-pdf-", suffix=".pdf")
                tmp_path = Path(tmp_name)
                os.chmod(tmp_path, 0o600)
                hasher = hashlib.md5(usedforsecurity=False)  # Protocol checksum.
                total = 0
                header = bytearray()
                keep = False
                try:
                    with os.fdopen(fd, "wb") as handle:
                        for chunk in response.iter_content(chunk_size=65536):
                            if not chunk:
                                continue
                            if len(header) < 5:
                                header.extend(chunk[: 5 - len(header)])
                            total += len(chunk)
                            if total > MAX_PDF_BYTES:
                                return None
                            hasher.update(chunk)
                            handle.write(chunk)
                    if not header.startswith(b"%PDF-"):
                        return None
                    keep = True
                    return _DownloadedPdf(path=tmp_path, size=total, md5=hasher.hexdigest())
                finally:
                    if not keep:
                        tmp_path.unlink(missing_ok=True)
            except requests.RequestException:
                return None
            finally:
                response.close()
        return None

    def _upload_pdf(
        self,
        kind: str,
        library_id: str,
        parent_key: str,
        title: str,
        pdf: bytes | _DownloadedPdf,
        *,
        attachment_key: str = "",
    ) -> None:
        filename = f"{parent_key}.pdf"
        if isinstance(pdf, _DownloadedPdf):
            digest = pdf.md5
            filesize = pdf.size
        else:
            digest = hashlib.md5(pdf, usedforsecurity=False).hexdigest()  # Protocol checksum.
            filesize = len(pdf)
        mtime = int(time.time() * 1000)
        attachment_template = {
            "itemType": "attachment",
            "parentItem": parent_key,
            "linkMode": "imported_file",
            "title": f"{title[:180]} (PDF)",
            "contentType": "application/pdf",
            "charset": "",
            "filename": filename,
            "md5": None,
            "mtime": None,
            "collections": [],
            "tags": [],
            "relations": {},
        }
        if not attachment_key:
            created = self._write_request(
                "POST",
                self._scope_path(kind, library_id, "items"),
                payload=[attachment_template],
                headers={"Zotero-Write-Token": secrets.token_urlsafe(24)},
            )
            attachment_key = self._item_write_result(created)
        elif not _COLLECTION_KEY.fullmatch(attachment_key):
            raise ZoteroError("Zotero 返回了无效的 PDF 附件标识。")
        attachment_path = self._scope_path(kind, library_id, f"items/{attachment_key}/file")
        auth = self._write_request(
            "POST",
            attachment_path,
            form={"md5": digest, "filename": filename, "filesize": str(filesize), "mtime": str(mtime)},
            headers={
                "Content-Type": "application/x-www-form-urlencoded",
                "If-None-Match": "*",
            },
        )
        if isinstance(auth, dict) and auth.get("exists"):
            return
        if not isinstance(auth, dict):
            raise ZoteroError("Zotero 未返回 PDF 上传授权。")
        upload_url = str(auth.get("url") or "")
        upload_key = str(auth.get("uploadKey") or "")
        content_type = str(auth.get("contentType") or "")
        prefix = auth.get("prefix")
        suffix = auth.get("suffix")
        if (
            not upload_key
            or len(upload_key) > 500
            or not upload_url
            or len(upload_url) > 8192
            or not content_type.startswith("multipart/form-data;")
            or any(char in content_type for char in "\r\n")
            or len(content_type) > 300
            or not isinstance(prefix, str)
            or not isinstance(suffix, str)
            or len(prefix) > 128 * 1024
            or len(suffix) > 128 * 1024
        ):
            raise ZoteroError("Zotero 返回的 PDF 上传授权不完整。")
        parsed = urlparse(upload_url)
        upload_host = parsed.hostname or ""
        try:
            valid_upload_port = parsed.port in (None, 443)
        except ValueError:
            valid_upload_port = False
        if (
            parsed.scheme != "https"
            or parsed.username
            or parsed.password
            or not valid_upload_port
            or not _UPLOAD_HOST_RE.fullmatch(upload_host)
        ):
            raise ZoteroError("Zotero 返回了无效的 PDF 上传地址。")
        # The returned URL points to Zotero's object storage. Never forward the
        # Zotero API key to that host.
        prefix_bytes = prefix.encode("utf-8")
        suffix_bytes = suffix.encode("utf-8")
        total_upload_bytes = len(prefix_bytes) + filesize + len(suffix_bytes)
        if total_upload_bytes > MAX_PDF_BYTES + 256 * 1024:
            raise ZoteroError("PDF 上传内容超过限制。")
        try:
            if isinstance(pdf, _DownloadedPdf):
                with _MultipartFileStream(prefix_bytes, pdf.path, suffix_bytes, filesize) as stream:
                    response = self.session.post(
                        upload_url,
                        data=stream,
                        headers={
                            "Content-Type": content_type,
                            "Content-Length": str(total_upload_bytes),
                        },
                        timeout=(8, 60),
                        allow_redirects=False,
                    )
            else:
                upload_body = prefix_bytes + pdf + suffix_bytes
                response = self.session.post(
                    upload_url,
                    data=upload_body,
                    headers={"Content-Type": content_type},
                    timeout=(8, 60),
                    allow_redirects=False,
                )
        except requests.RequestException:
            raise ZoteroError("PDF 上传中断，请重试。", code="network_error") from None
        try:
            if response.status_code != 201:
                error_code = _HTTP_ERROR_CODES.get(str(response.status_code), "")
                if response.status_code == 413:
                    raise ZoteroError("Zotero 存储空间不足，PDF 未能上传。", code=error_code)
                raise ZoteroError("PDF 上传未完成，请稍后重试。", code=error_code)
        finally:
            response.close()
        self._write_request(
            "POST",
            attachment_path,
            form={"upload": upload_key},
            headers={"Content-Type": "application/x-www-form-urlencoded", "If-None-Match": "*"},
            expected=(204,),
        )

    def save_paper(
        self,
        kind: str,
        library_id: str,
        collection_key: str,
        paper: dict[str, Any],
    ) -> dict[str, Any]:
        """Save one explicitly requested report paper, deduplicating by identity."""
        kind, library_id, _ = validate_scope(kind, library_id, [])
        collection_key = str(collection_key or "").strip().upper()
        if not _COLLECTION_KEY.fullmatch(collection_key):
            raise ZoteroError("请选择有效的 Zotero 文件夹。")
        title = str(paper.get("title") or "").strip()[:500]
        if not title:
            raise ZoteroError("论文标题为空，无法保存到 Zotero。")
        arxiv_id = str(paper.get("arxiv_id") or "").strip()
        doi = str(paper.get("doi") or "").strip().lower()
        url = str(paper.get("url") or "").strip()
        if arxiv_id and not _ARXIV_ID.fullmatch(arxiv_id):
            raise ZoteroError("论文的 arXiv 标识无效，无法安全获取 PDF。")
        if doi and not _DOI.fullmatch(doi):
            raise ZoteroError("论文 DOI 格式无效。")
        if len(url) > 2000 or any(char in url for char in "\r\n\x00"):
            raise ZoteroError("论文链接格式无效。")
        if url:
            parsed_url = urlparse(url)
            if parsed_url.scheme not in {"http", "https"} or not parsed_url.hostname or parsed_url.username or parsed_url.password:
                raise ZoteroError("论文链接格式无效。")
        if not doi and not arxiv_id:
            identity = ""
            query = title
        elif doi:
            identity = f"doi:{doi}"
            query = doi
        else:
            canonical_arxiv = re.sub(r"v\d+\Z", "", arxiv_id, flags=re.IGNORECASE).lower()
            identity = f"arxiv:{canonical_arxiv}"
            query = canonical_arxiv
        author_values = paper.get("authors")
        if not isinstance(author_values, (list, tuple)):
            author_values = []
        item = {
            "itemType": "preprint" if arxiv_id else "journalArticle",
            "title": title,
            "creators": [
                {"creatorType": "author", "name": str(author).strip()[:200]}
                for author in author_values
                if isinstance(author, str) and author.strip()
            ][:100],
            "abstractNote": str(paper.get("abstract") or "").strip()[:100000],
            "date": str(paper.get("published") or "").strip()[:80],
            "DOI": doi,
            "url": url[:2000],
            "archive": "arXiv" if arxiv_id else "",
            "archiveLocation": arxiv_id,
            "repository": "arXiv" if arxiv_id else "",
            "collections": [collection_key],
            "tags": [],
            "relations": {},
        }
        item["identity"] = identity

        with _ZOTERO_SAVE_LOCK:
            self._library_write_access(kind, library_id)
            collections = self.collections(kind, library_id)
            collection = next((row for row in collections if row.get("key") == collection_key), None)
            if collection is None:
                raise ZoteroError("所选 Zotero 文件夹已不存在，请重新加载文件夹列表。")

            existing = self._find_existing(kind, library_id, item, query=query)
            if existing is None and doi and arxiv_id:
                # A paper already saved by its arXiv identity may not carry a
                # DOI in Zotero. Search the second stable identifier before
                # creating another parent item.
                canonical_arxiv = re.sub(r"v\d+\Z", "", arxiv_id, flags=re.IGNORECASE).lower()
                existing = self._find_existing(
                    kind, library_id, item, query=canonical_arxiv
                )
            duplicate = existing is not None
            if existing is not None:
                existing = self._attach_existing_to_collection(kind, library_id, existing, collection_key)
                item_key = self._item_key(existing)
            else:
                payload = dict(item)
                payload.pop("identity", None)
                created = self._write_request(
                    "POST",
                    self._scope_path(kind, library_id, "items"),
                    payload=[payload],
                    headers={"Zotero-Write-Token": secrets.token_urlsafe(24)},
                )
                item_key = self._item_write_result(created)
                existing = {"key": item_key, "data": {"collections": [collection_key]}}
            collection_name = str(collection.get("name") or collection_key)

        pdf_attached = False
        pdf_message = ""
        pdf_status = "unavailable"
        pdf_error_code = ""
        if arxiv_id:
            with _zotero_item_pdf_lock(kind, library_id, item_key):
                children_path = self._scope_path(kind, library_id, f"items/{item_key}/children")
                try:
                    children = self._request_json(
                        children_path,
                        {"format": "json", "itemType": "attachment", "limit": PAGE_SIZE},
                    )
                    if not isinstance(children, list):
                        raise ZoteroError("Zotero 返回的数据格式无效。")
                except ZoteroError as exc:
                    children = None
                    pdf_status = "unknown"
                    pdf_error_code, pdf_message = _pdf_failure_details(exc, status=pdf_status)
                pending_attachment = ""
                if isinstance(children, list):
                    for row in children:
                        if not isinstance(row, dict) or not isinstance(row.get("data"), dict):
                            continue
                        attachment_data = row["data"]
                        if attachment_data.get("contentType") != "application/pdf":
                            continue
                        attachment_key = self._item_key(row)
                        digest = str(attachment_data.get("md5") or "")
                        if re.fullmatch(r"[a-fA-F0-9]{32}", digest):
                            pdf_attached = True
                            break
                        if attachment_key and not pending_attachment:
                            pending_attachment = attachment_key
                if not pdf_attached and not pdf_message:
                    pdf = self._download_arxiv_pdf(arxiv_id)
                    try:
                        if pdf is None:
                            pdf_error_code = "download_unavailable"
                            pdf_message = "PDF 暂时无法获取，文献条目已保存。"
                        else:
                            try:
                                self._upload_pdf(
                                    kind, library_id, item_key, title, pdf,
                                    attachment_key=pending_attachment,
                                )
                                pdf_attached = True
                            except ZoteroError as exc:
                                pdf_status = "failed"
                                pdf_error_code, pdf_message = _pdf_failure_details(exc, status=pdf_status)
                    finally:
                        if isinstance(pdf, _DownloadedPdf):
                            pdf.close()
        else:
            pdf_error_code = "missing_pdf_source"
            pdf_message = "报告未包含可安全获取的 PDF 地址，文献条目已保存。"
        return {
            "ok": True,
            "item_key": item_key,
            "duplicate": duplicate,
            "collection_key": collection_key,
            "collection_name": collection_name,
            "pdf_attached": pdf_attached,
            "pdf_status": "attached" if pdf_attached else pdf_status,
            "pdf_error_code": pdf_error_code,
            "pdf_message": pdf_message,
        }

    def _request_page(self, path: str, start: int) -> list[dict[str, Any]]:
        payload = self._request_json(path, {"format": "json", "start": start, "limit": PAGE_SIZE})
        if not isinstance(payload, list):
            raise ZoteroError("Zotero 返回的数据格式无效。")
        return [row for row in payload if isinstance(row, dict)]

    def _pages(self, path: str, *, max_rows: int) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        start = 0
        while True:
            page = self._request_page(path, start)
            if len(rows) + len(page) > max_rows:
                raise ZoteroError(f"Zotero 结果超过 {max_rows} 条，请缩小集合范围。")
            rows.extend(page)
            if len(page) < PAGE_SIZE:
                return rows
            start += PAGE_SIZE

    def collections(
        self, kind: str, library_id: str, *, force_refresh: bool = False
    ) -> list[dict[str, str]]:
        kind, library_id, _ = validate_scope(kind, library_id, [])
        return self._cached_metadata(
            ("collections", kind, library_id),
            lambda: self._load_collections(kind, library_id),
            force_refresh=force_refresh,
        )

    def _load_collections(self, kind: str, library_id: str) -> list[dict[str, str]]:
        rows = self._pages(f"/{kind}s/{library_id}/collections", max_rows=MAX_COLLECTIONS)
        result: list[dict[str, str]] = []
        for row in rows:
            data = row.get("data")
            if not isinstance(data, dict):
                continue
            key = str(row.get("key") or data.get("key") or "").upper()
            if not _COLLECTION_KEY.fullmatch(key):
                continue
            parent = str(data.get("parentCollection") or "").upper()
            result.append({
                "key": key,
                "name": str(data.get("name") or key)[:300],
                "parent": parent if _COLLECTION_KEY.fullmatch(parent) else "",
            })
        return result

    def libraries(self, *, force_refresh: bool = False) -> list[dict[str, Any]]:
        """Discover readable personal/group libraries without asking for IDs."""
        return self._cached_metadata(
            ("libraries",), self._load_libraries, force_refresh=force_refresh
        )

    def _load_libraries(self) -> list[dict[str, Any]]:
        # Zotero's documented key-info route includes the key in the path.
        # Never return that URL, the key, or a raw response to the WebUI.
        encoded_key = quote(self.api_key, safe="")
        if not encoded_key or len(encoded_key) > 300:
            raise ZoteroError("Zotero API Key 格式无效。")
        info = self._request_json(f"/keys/{encoded_key}", {"format": "json"})
        if not isinstance(info, dict):
            raise ZoteroError("Zotero 返回的数据格式无效。")
        user_id = str(info.get("userID") or "")
        try:
            _, user_id, _ = validate_scope("user", user_id, [])
        except ZoteroError as exc:
            raise ZoteroError("Zotero API Key 未关联有效的用户文库。") from exc
        access = info.get("access") if isinstance(info.get("access"), dict) else {}
        user_access = access.get("user")
        personal_read = user_access is True or (isinstance(user_access, dict) and bool(user_access.get("library")))
        libraries: list[dict[str, Any]] = []
        if personal_read:
            libraries.append({
                "kind": "user", "id": user_id, "name": "My Library",
                "can_write": isinstance(user_access, dict) and bool(user_access.get("write")),
            })
        group_access = access.get("groups")
        try:
            group_rows = self._pages(f"/users/{user_id}/groups", max_rows=MAX_GROUPS)
        except ZoteroError:
            if not libraries:
                raise
            group_rows = []
        seen: set[str] = set()
        for row in group_rows:
            group_id = str(row.get("id") or (row.get("data") or {}).get("id") or "")
            if not group_id.isascii() or not group_id.isdecimal() or not 1 <= len(group_id) <= 20:
                continue
            permissions = group_access.get(group_id) if isinstance(group_access, dict) else None
            if permissions is None and isinstance(group_access, dict):
                permissions = group_access.get("all")
            name_data = row.get("data") if isinstance(row.get("data"), dict) else {}
            libraries.append({
                "kind": "group", "id": group_id,
                "name": str(name_data.get("name") or f"Group {group_id}")[:300],
                "can_write": isinstance(permissions, dict) and bool(permissions.get("write")),
            })
            seen.add(group_id)
        # A key may grant a group without that group appearing in the user's
        # membership listing. Keep it selectable with an ID-only fallback.
        if isinstance(group_access, dict):
            for group_id, permissions in group_access.items():
                if group_id in seen or not group_id.isascii() or not group_id.isdecimal():
                    continue
                if not 1 <= len(group_id) <= 20:
                    continue
                libraries.append({
                    "kind": "group", "id": group_id, "name": f"Group {group_id}",
                    "can_write": isinstance(permissions, dict) and bool(permissions.get("write")),
                })
        if not libraries:
            raise ZoteroError("Zotero API Key 没有可读取的文库。")
        return libraries

    def selected_items(
        self, kind: str, library_id: str, selected_keys: list[str],
        collections: list[dict[str, str]],
        max_papers: int = MAX_ITEMS,
    ) -> tuple[list[dict[str, Any]], int]:
        """Read newest-first within each collection without exceeding the cap.

        Collections use stable key order. The cap bounds fetched records,
        including duplicates that are merged below, across the whole scope.
        A bounded result must never be treated as a complete scope snapshot.
        """
        if isinstance(max_papers, bool) or not isinstance(max_papers, int) or not 1 <= max_papers <= MAX_ITEMS:
            raise ZoteroError("Zotero 最大读取论文数量必须是 1–2000 之间的整数。")
        if not selected_keys:
            raise ZoteroError("请至少选择一个 Zotero 集合。")
        by_key = {row["key"]: row for row in collections}
        missing = set(selected_keys) - set(by_key)
        if missing:
            raise ZoteroError("选定集合已不存在或当前密钥无权读取；请重新获取集合列表。")
        # A selected parent includes descendants. Traverse the already-fetched
        # collection tree once; overlapping selections cannot double-count.
        included = set(selected_keys)
        changed = True
        while changed:
            changed = False
            for row in collections:
                if row["parent"] in included and row["key"] not in included:
                    included.add(row["key"])
                    changed = True
        if len(included) > MAX_INCLUDED_COLLECTIONS:
            raise ZoteroError("选定范围超过 50 个集合，请缩小范围。")
        records: dict[str, dict[str, Any]] = {}
        aliases: dict[str, str] = {}
        total = 0
        ordered_keys = sorted(included)
        library_version = None
        for index, key in enumerate(ordered_keys):
            start = 0
            while True:
                limit = min(PAGE_SIZE, max_papers - total)
                metadata: dict[str, int] = {}
                page = self._request_json(
                    f"/{kind}s/{library_id}/collections/{key}/items/top",
                    {"format": "json", "start": start, "limit": limit,
                     "sort": "dateModified", "direction": "desc"},
                    result_metadata=metadata,
                )
                if not isinstance(page, list) or any(not isinstance(row, dict) for row in page):
                    raise ZoteroError("Zotero 返回的数据格式无效。")
                if len(page) > limit:
                    raise ZoteroError("Zotero 返回的文献数量超过本次请求上限。")
                version = metadata.get("library_version")
                if version is not None:
                    if library_version is not None and version != library_version:
                        raise ZoteroError("Zotero 文库在读取过程中发生变化，请重新同步。")
                    library_version = version
                total += len(page)
                for row in page:
                    parsed = normalize_item(row)
                    if parsed:
                        # One item may appear in several selected collections.
                        # DOI/arXiv aliases also recognize imported copies.
                        matches = {aliases[alias] for alias in parsed["aliases"] if alias in aliases}
                        if not matches:
                            records[parsed["identity"]] = parsed
                            match = parsed["identity"]
                        else:
                            match = min(matches)
                            existing = records[match]
                            merged = [parsed]
                            for duplicate in matches - {match}:
                                merged.append(records.pop(duplicate))
                            for field in ("tags", "authors"):
                                known = {term.casefold() for term in existing[field]}
                                for term in (term for record in merged for term in record[field]):
                                    if term.casefold() not in known:
                                        existing[field].append(term)
                                        known.add(term.casefold())
                                    if len(existing[field]) >= 30:
                                        break
                            if len(matches) > 1:
                                for alias, old in list(aliases.items()):
                                    if old in matches:
                                        aliases[alias] = match
                        for alias in parsed["aliases"]:
                            aliases[alias] = match
                collection_total = metadata.get("total_results")
                complete = (
                    start + len(page) == collection_total
                    if collection_total is not None else len(page) < limit
                )
                if collection_total is not None and collection_total < start + len(page):
                    raise ZoteroError("Zotero 文献列表在读取时发生变化，请重新同步。")
                if total == max_papers:
                    truncated = not complete or index < len(ordered_keys) - 1
                    return SelectedZoteroItems(
                        records.values(), truncated=truncated, read_count=total
                    ), len(included)
                if complete:
                    break
                if not page:
                    raise ZoteroError("Zotero 文献列表读取不完整，请重新同步。")
                start += len(page)
        return SelectedZoteroItems(records.values(), read_count=total), len(included)


def normalize_item(row: dict[str, Any]) -> dict[str, Any] | None:
    data = row.get("data")
    if not isinstance(data, dict) or str(data.get("itemType") or "") in {"attachment", "note", "annotation"}:
        return None
    key = str(row.get("key") or data.get("key") or "").upper()
    if not _COLLECTION_KEY.fullmatch(key):
        return None
    doi_text = str(data.get("DOI") or "").strip()
    doi_match = _DOI.search(doi_text)
    doi = doi_match.group(0).rstrip(".,);]").lower() if doi_match else ""
    arxiv_text = " ".join(str(data.get(name) or "") for name in ("url", "extra", "archiveLocation"))
    archive_location = str(data.get("archiveLocation") or "").strip()
    arxiv_match = _ARXIV.search(arxiv_text)
    raw_arxiv_id = archive_location if _ARXIV_ID.fullmatch(archive_location) else (
        arxiv_match.group(1) if arxiv_match else ""
    )
    arxiv_id = re.sub(r"v\d+\Z", "", raw_arxiv_id, flags=re.IGNORECASE).lower() if raw_arxiv_id else ""
    identity = f"doi:{doi}" if doi else (f"arxiv:{arxiv_id}" if arxiv_id else f"item:{key}")
    aliases = [f"item:{key}"]
    if doi:
        aliases.append(f"doi:{doi}")
    if arxiv_id:
        aliases.append(f"arxiv:{arxiv_id}")
    tags: list[str] = []
    for entry in data.get("tags") or []:
        if not isinstance(entry, dict) or entry.get("type", 0) not in {0, "0"}:
            continue
        tag = str(entry.get("tag") or "").strip()[:120]
        if tag and tag.casefold() not in {value.casefold() for value in tags}:
            tags.append(tag)
        if len(tags) >= 30:
            break
    authors: list[str] = []
    for creator in data.get("creators") or []:
        if not isinstance(creator, dict) or str(creator.get("creatorType") or "author") != "author":
            continue
        name = str(creator.get("name") or "").strip() or " ".join(
            str(creator.get(part) or "").strip() for part in ("firstName", "lastName")
        ).strip()
        name = name[:160]
        if name and name.casefold() not in {value.casefold() for value in authors}:
            authors.append(name)
        if len(authors) >= 30:
            break
    return {
        "identity": identity,
        "aliases": aliases,
        "key": key,
        "title": str(data.get("title") or key).strip()[:500],
        "abstract": str(data.get("abstractNote") or "").strip()[:100000],
        "date_added": str(data.get("dateAdded") or "").strip()[:40],
        "date": str(data.get("date") or "").strip()[:80],
        "doi": doi,
        "arxiv_id": arxiv_id,
        "tags": tags,
        "authors": authors,
    }
