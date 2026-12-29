"""One shared, bounded HTTP budget for arXiv query requests.

The lock covers the response body as well as the request headers.  A client,
another process, and a collector all spend the same budget when they share
``data_dir``.  This module intentionally knows nothing about paper delivery.
"""

from __future__ import annotations

try:
    import fcntl
except ImportError:  # pragma: no cover - Windows native fallback
    fcntl = None
import hashlib
import json
import logging
import math
import os
import random
import sqlite3
import time
import xml.etree.ElementTree as ET
from contextlib import contextmanager
from dataclasses import dataclass
from email.utils import parsedate_to_datetime
from datetime import timezone
from pathlib import Path
from typing import Any, Mapping, Optional
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit

import requests
from requests.adapters import HTTPAdapter

from utils.arxiv_cache import ArxivCacheValidationError, ArxivPaginationConflict
from utils.request_identity import PROJECT_USER_AGENT as ARXIV_USER_AGENT, normalize_arxiv_contact_email


ARXIV_MAX_RESPONSE_BYTES = 8 * 1024 * 1024
ARXIV_RETRY_INITIAL_SECONDS = 60
_REDIRECT_STATUSES = {301, 302, 303, 307, 308}
_RETRYABLE_STATUSES = {408, 429, 500, 502, 503, 504}
_QUERY_FIELDS = {"search_query", "id_list", "start", "max_results", "sortBy", "sortOrder"}
_ATOM = "{http://www.w3.org/2005/Atom}"
_OPENSEARCH = "{http://a9.com/-/spec/opensearch/1.1/}"
logger = logging.getLogger(__name__)


class ArxivRequestError(RuntimeError):
    """A bounded request or an upstream response failed validation."""


class ArxivRequestDeferred(ArxivRequestError):
    """The upstream source is cooling down; preserve the caller's progress."""

    def __init__(self, retry_at: float, *, status_code: int = 429,
                 headers: Optional[Mapping] = None,
                 reason: str = "arXiv 请求已延后", now: Optional[float] = None,
                 upstream_status: Optional[int] = None, page_start: Optional[int] = None,
                 pagination_conflict: bool = False):
        self.retry_at = float(retry_at)
        if not math.isfinite(self.retry_at):
            raise ValueError("arXiv 重试时间无效")
        self.status_code = int(status_code)
        self.status = self.status_code
        self.code = self.status_code
        self.headers = dict(headers or {})
        self.reason = reason
        self.upstream_status = upstream_status
        self.page_start = page_start
        self.pagination_conflict = pagination_conflict
        self.submitted_pagination_conflict = False
        self.retry_after_seconds = max(0, math.ceil(self.retry_at - (time.time() if now is None else now)))
        if page_start is None:
            status = f"HTTP {self.status_code}"
        else:
            response = f"上游 HTTP {upstream_status}" if upstream_status is not None else "上游连接失败"
            status = f"{response}，分页起点 {page_start}"
        super().__init__(f"{reason}（{status}，{self.retry_after_seconds} 秒后可重试）")


def retry_after_deadline(headers: Mapping, now: float) -> Optional[float]:
    """Return the server's full deadline for seconds or HTTP-date syntax."""
    raw = next((str(value).strip() for key, value in headers.items() if str(key).lower() == "retry-after"), "")
    if not raw:
        return None
    try:
        if raw.isascii() and raw.isdecimal():
            deadline = now + int(raw)
        else:
            date = parsedate_to_datetime(raw)
            if date.tzinfo is None:
                date = date.replace(tzinfo=timezone.utc)
            deadline = date.timestamp()
        return max(now, deadline) if math.isfinite(deadline) else None
    except (TypeError, ValueError, OverflowError):
        return None


@dataclass(frozen=True)
class ArxivResponse:
    status_code: int
    content: bytes
    headers: dict[str, str]
    url: str


def normalize_arxiv_query_url(url: object) -> str:
    """Accept only the fixed HTTPS query endpoint, with canonical parameters."""
    if not isinstance(url, str) or not url or len(url) > 32768:
        raise ValueError("arXiv 查询地址无效或过长")
    if any(ord(character) < 32 or ord(character) == 127 for character in url):
        raise ValueError("arXiv 查询地址包含控制字符")
    try:
        parts = urlsplit(url)
        allowed_port = parts.port in (None, 443)
    except ValueError as exc:
        raise ValueError("arXiv 查询地址无效") from exc
    if (
        parts.scheme.lower() != "https"
        or parts.hostname != "export.arxiv.org"
        or not allowed_port
        or parts.username is not None
        or parts.password is not None
        or parts.path != "/api/query"
        or parts.fragment
    ):
        raise ValueError("仅允许 arXiv 官方 HTTPS 查询接口")
    try:
        fields = parse_qsl(parts.query, keep_blank_values=True, max_num_fields=6)
    except ValueError as exc:
        raise ValueError("arXiv 查询参数无效") from exc
    parameters: dict[str, str] = {}
    for key, value in fields:
        if key not in _QUERY_FIELDS or key in parameters:
            raise ValueError("arXiv 查询包含未知或重复参数")
        if any(ord(character) < 32 or ord(character) == 127 for character in value):
            raise ValueError("arXiv 查询参数包含控制字符")
        parameters[key] = value
    for key in ("start", "max_results"):
        if key in parameters:
            value = parameters[key]
            if not value.isascii() or not value.isdecimal():
                raise ValueError(f"arXiv {key} 必须为非负整数")
            number = int(value)
            if key == "max_results" and not 1 <= number <= 2000:
                raise ValueError("arXiv 每页数量必须为 1–2000")
            parameters[key] = str(number)
    if parameters.get("sortBy", "relevance") not in {
        "relevance", "lastUpdatedDate", "submittedDate"
    }:
        raise ValueError("arXiv 查询排序字段无效")
    if parameters.get("sortOrder", "descending") not in {"ascending", "descending"}:
        raise ValueError("arXiv 查询排序方向无效")
    return "https://export.arxiv.org/api/query?" + urlencode(sorted(parameters.items()))


def validate_arxiv_atom(content: bytes) -> None:
    """Reject error HTML and invalid feeds before they can become zero papers."""
    if not isinstance(content, bytes) or not content or len(content) > ARXIV_MAX_RESPONSE_BYTES:
        raise ArxivRequestError("arXiv 响应为空或超过大小上限")
    upper = content.upper()
    if b"\x00" in content or b"<!DOCTYPE" in upper or b"<!ENTITY" in upper:
        raise ArxivRequestError("arXiv 响应包含不允许的 XML 声明")
    try:
        feed = ET.fromstring(content)
    except ET.ParseError as exc:
        raise ArxivRequestError("arXiv 返回了无效 XML") from exc
    if feed.tag != _ATOM + "feed":
        raise ArxivRequestError("arXiv 返回的内容不是 Atom feed")
    total_text = feed.findtext(_OPENSEARCH + "totalResults")
    try:
        total = int(total_text or "")
        if total < 0:
            raise ValueError
    except ValueError as exc:
        raise ArxivRequestError("arXiv 响应缺少有效结果总数") from exc
    start_text = feed.findtext(_OPENSEARCH + "startIndex", "0")
    try:
        start = int(start_text)
        if start < 0:
            raise ValueError
    except ValueError as exc:
        raise ArxivRequestError("arXiv 响应分页起点无效") from exc
    if total > start and not feed.findall(_ATOM + "entry"):
        raise ArxivRequestError("arXiv 预期返回论文但页面为空")


class ArxivRequestController:
    """Serialize each physical HTTP operation across all local processes."""

    def __init__(
        self,
        data_dir: Path,
        session: Any = None,
        clock=None,
        sleep=None,
        interval_seconds: float = 6.0,
        jitter=None,
        cache=None,
        *,
        contact_email: str = "",
    ):
        interval = float(interval_seconds)
        if not math.isfinite(interval) or interval < 3.0:
            raise ValueError("arXiv 共享请求间隔至少为 3 秒")
        self.interval_seconds = interval
        contact = normalize_arxiv_contact_email(contact_email)
        self._user_agent = f"{ARXIV_USER_AGENT} (mailto:{contact})" if contact else ARXIV_USER_AGENT
        self.data_dir = Path(data_dir)
        self.database_path = self.data_dir / "arxiv" / "request_state.sqlite3"
        self.gate_path = self.data_dir / "run" / ".arxiv_request.gate"
        self._clock = clock or time.time
        self._sleep = sleep or time.sleep
        self._jitter = jitter if jitter is not None else lambda: random.uniform(0.0, 5.0)
        self.cache = cache
        self._session = session if session is not None else requests.Session()
        mount = getattr(self._session, "mount", None)
        if callable(mount):
            mount("https://", HTTPAdapter(max_retries=0, pool_connections=1, pool_maxsize=1, pool_block=True))

    @contextmanager
    def _slot(self):
        self.gate_path.parent.mkdir(parents=True, exist_ok=True)
        descriptor = os.open(self.gate_path, os.O_CREAT | os.O_RDWR, 0o600)
        with os.fdopen(descriptor, "a+") as gate:
            if fcntl is not None:
                fcntl.flock(gate, fcntl.LOCK_EX)
            try:
                self.database_path.parent.mkdir(parents=True, exist_ok=True)
                with sqlite3.connect(self.database_path, timeout=30) as connection:
                    os.chmod(self.database_path, 0o600)
                    connection.execute(
                        "CREATE TABLE IF NOT EXISTS request_budget ("
                        "id INTEGER PRIMARY KEY CHECK (id = 1), next_allowed REAL NOT NULL)"
                    )
                    connection.execute(
                        "INSERT OR IGNORE INTO request_budget(id, next_allowed) VALUES (1, 0)"
                    )
                    connection.commit()
                    connection.executescript(
                        "CREATE TABLE IF NOT EXISTS source_cooldown ("
                        "id INTEGER PRIMARY KEY CHECK (id=1), retry_at REAL NOT NULL, "
                        "attempt_count INTEGER NOT NULL, status_code INTEGER NOT NULL, "
                        "headers TEXT NOT NULL, reason TEXT NOT NULL);"
                        "INSERT OR IGNORE INTO source_cooldown VALUES (1,0,0,429,'{}','');"
                        "CREATE TABLE IF NOT EXISTS source_cooldown_diagnostics ("
                        "id INTEGER PRIMARY KEY CHECK (id=1), retry_at REAL NOT NULL, "
                        "upstream_status INTEGER, page_start INTEGER NOT NULL);"
                        "CREATE TABLE IF NOT EXISTS deferred_requests ("
                        "fingerprint TEXT PRIMARY KEY, next_retry_at REAL NOT NULL, "
                        "attempt_count INTEGER NOT NULL, status_code INTEGER NOT NULL, "
                        "updated_at REAL NOT NULL);"
                        "CREATE TABLE IF NOT EXISTS request_metrics ("
                        "id INTEGER PRIMARY KEY CHECK (id=1), physical_requests INTEGER NOT NULL, "
                        "successful_requests INTEGER NOT NULL, rate_limited_requests INTEGER NOT NULL);"
                        "INSERT OR IGNORE INTO request_metrics VALUES (1,0,0,0);"
                    )
                    connection.commit()
                    yield connection
            finally:
                if fcntl is not None:
                    fcntl.flock(gate, fcntl.LOCK_UN)

    def _wait_for_budget(self, connection: sqlite3.Connection) -> None:
        next_allowed = float(connection.execute(
            "SELECT next_allowed FROM request_budget WHERE id = 1"
        ).fetchone()[0])
        while (remaining := next_allowed - self._clock()) > 0:
            self._sleep(remaining)

    def _advance_budget(self, connection: sqlite3.Connection) -> None:
        connection.execute(
            "UPDATE request_budget SET next_allowed = MAX(next_allowed, ?) WHERE id = 1",
            (self._clock() + self.interval_seconds,),
        )
        connection.commit()

    def status(self) -> dict[str, Any]:
        """Read timing/counters without creating paths or waiting on HTTP locks."""
        result = {"next_allowed": 0.0, "cooldown_until": 0.0,
                  "consecutive_failures": 0, "pending_requests": 0,
                  "physical_requests": 0, "successful_requests": 0,
                  "rate_limited_requests": 0}
        if not self.database_path.is_file():
            return result
        try:
            uri = self.database_path.resolve().as_uri() + "?mode=ro"
            with sqlite3.connect(uri, uri=True, timeout=0.1) as connection:
                row = connection.execute("SELECT next_allowed FROM request_budget WHERE id=1").fetchone()
                if row:
                    result["next_allowed"] = float(row[0])
                tables = {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                if "source_cooldown" in tables:
                    row = connection.execute("SELECT retry_at,attempt_count FROM source_cooldown WHERE id=1").fetchone()
                    if row:
                        result["cooldown_until"], result["consecutive_failures"] = float(row[0]), int(row[1])
                if "deferred_requests" in tables:
                    result["pending_requests"] = connection.execute("SELECT COUNT(*) FROM deferred_requests").fetchone()[0]
                if "request_metrics" in tables:
                    row = connection.execute("SELECT physical_requests,successful_requests,rate_limited_requests FROM request_metrics WHERE id=1").fetchone()
                    if row:
                        result.update(zip(("physical_requests", "successful_requests", "rate_limited_requests"), map(int, row)))
        except sqlite3.OperationalError:
            # Initialization/migration is brief; diagnostics can be retried
            # without ever waiting for a response-body lock or creating state.
            result["temporarily_unavailable"] = True
        return result

    def state(self) -> dict[str, float]:
        return {"next_allowed": self.status()["next_allowed"]}

    def _check_cooldown(self, connection: sqlite3.Connection) -> None:
        row = connection.execute(
            "SELECT c.retry_at,c.status_code,c.headers,c.reason,"
            "d.upstream_status,d.page_start "
            "FROM source_cooldown c LEFT JOIN source_cooldown_diagnostics d "
            "ON c.id=d.id AND c.retry_at=d.retry_at WHERE c.id=1"
        ).fetchone()
        if row is not None and float(row[0]) > self._clock():
            raise ArxivRequestDeferred(
                float(row[0]), status_code=int(row[1]), headers=json.loads(row[2]),
                reason=row[3], now=self._clock(), upstream_status=row[4],
                page_start=row[5],
            )

    def _defer(self, connection: sqlite3.Connection, url: str, *, status_code: int,
               headers: Optional[Mapping] = None, reason: str,
               upstream_status: Optional[int] = None,
               pagination_conflict: bool = False) -> ArxivRequestDeferred:
        now = self._clock()
        row = connection.execute("SELECT retry_at,attempt_count FROM source_cooldown WHERE id=1").fetchone()
        attempts = int(row[1]) + 1
        backoff = min(3600, ARXIV_RETRY_INITIAL_SECONDS * (2 ** min(attempts - 1, 6)))
        jitter = float(self._jitter())
        if not math.isfinite(jitter) or jitter < 0:
            raise ValueError("arXiv 退避抖动必须为非负有限秒数")
        safe_headers = {str(key): str(value) for key, value in (headers or {}).items()
                        if str(key).lower() in {"retry-after", "date"}}
        retry_at = max(float(row[0]), now + backoff + jitter,
                       retry_after_deadline(safe_headers, now) or now)
        connection.execute(
            "UPDATE source_cooldown SET retry_at=?,attempt_count=?,status_code=?,headers=?,reason=? WHERE id=1",
            (retry_at, attempts, status_code, json.dumps(safe_headers), reason),
        )
        page_start = int(dict(parse_qsl(urlsplit(url).query)).get("start", "0"))
        connection.execute(
            "INSERT OR REPLACE INTO source_cooldown_diagnostics VALUES (1,?,?,?)",
            (retry_at, upstream_status, page_start),
        )
        fingerprint = hashlib.sha256(url.encode("utf-8")).hexdigest()
        connection.execute(
            "INSERT INTO deferred_requests VALUES (?,?,1,?,?) "
            "ON CONFLICT(fingerprint) DO UPDATE SET next_retry_at=excluded.next_retry_at, "
            "attempt_count=deferred_requests.attempt_count+1, status_code=excluded.status_code, updated_at=excluded.updated_at",
            (fingerprint, retry_at, status_code, now),
        )
        if status_code == 429:
            connection.execute("UPDATE request_metrics SET rate_limited_requests=rate_limited_requests+1 WHERE id=1")
        connection.commit()
        return ArxivRequestDeferred(
            retry_at, status_code=status_code, headers=safe_headers, reason=reason,
            now=now, upstream_status=upstream_status, page_start=page_start,
            pagination_conflict=pagination_conflict,
        )

    def _complete(self, connection: sqlite3.Connection, url: str) -> None:
        connection.execute("UPDATE source_cooldown SET retry_at=0,attempt_count=0,status_code=429,headers='{}',reason='' WHERE id=1")
        connection.execute("DELETE FROM source_cooldown_diagnostics WHERE id=1")
        connection.execute("DELETE FROM deferred_requests WHERE fingerprint=?",
                           (hashlib.sha256(url.encode("utf-8")).hexdigest(),))
        connection.execute("UPDATE request_metrics SET successful_requests=successful_requests+1 WHERE id=1")
        connection.commit()

    def _read_response(self, response: Any, url: str) -> ArxivResponse:
        raw_headers = getattr(response, "headers", {})
        headers = {str(key): str(value) for key, value in raw_headers.items()}
        length_text = next((value for key, value in headers.items() if key.lower() == "content-length"), None)
        if length_text is not None:
            try:
                length = int(length_text)
                if not 0 <= length <= ARXIV_MAX_RESPONSE_BYTES:
                    raise ValueError
            except ValueError as exc:
                raise ArxivRequestError("arXiv 响应大小无效或超过上限") from exc
        content = bytearray()
        for chunk in response.iter_content(chunk_size=64 * 1024):
            if not chunk:
                continue
            if not isinstance(chunk, bytes):
                raise ArxivRequestError("arXiv 响应包含无效内容")
            content.extend(chunk)
            if len(content) > ARXIV_MAX_RESPONSE_BYTES:
                raise ArxivRequestError("arXiv 响应超过大小上限")
        return ArxivResponse(int(response.status_code), bytes(content), headers, url)

    def get(self, url: object, *, headers: Optional[Mapping] = None,
            proxies: Optional[Mapping] = None, **kwargs) -> ArxivResponse:
        """Fetch a bounded page once; each redirect spends another shared slot."""
        current = normalize_arxiv_query_url(url)
        if kwargs.get("params"):
            raise ValueError("arXiv 查询参数必须包含在规范化 URL 中")
        requested_timeout = kwargs.get("timeout")
        if requested_timeout is None:
            timeout = (15.0, 90.0)
        else:
            values = requested_timeout if isinstance(requested_timeout, (tuple, list)) else (requested_timeout, requested_timeout)
            try:
                if len(values) != 2 or any(isinstance(value, bool) for value in values):
                    raise ValueError
                numbers = tuple(float(value) for value in values)
                if any(not math.isfinite(value) or value <= 0 for value in numbers):
                    raise ValueError
            except (TypeError, ValueError) as exc:
                raise ValueError("arXiv 请求超时必须为正的有限秒数") from exc
            timeout = (min(numbers[0], 15.0), min(numbers[1], 90.0))
        # SDK-provided User-Agent, credentials and cookies are deliberately not
        # forwarded to the public metadata API.
        safe_headers = {"User-Agent": self._user_agent, "Accept": "application/atom+xml"}
        for redirect_index in range(6):
            # Existing validated pages remain usable while the source cools
            # down. A missing page still obeys the shared cooldown below.
            if self.cache is not None:
                cached = self.cache.get(current)
                if cached is not None:
                    logger.info("[ArXiv] 已复用有效查询页缓存")
                    return cached
            with self._slot() as connection:
                # Another process may have filled this page while we waited
                # for its response-body lock. Do not spend a second request.
                if self.cache is not None:
                    cached = self.cache.get(current)
                    if cached is not None:
                        logger.info("[ArXiv] 已复用有效查询页缓存")
                        return cached
                self._check_cooldown(connection)
                self._wait_for_budget(connection)
                # Persist a reservation before contact, so abrupt death also
                # leaves a conservative spacing rule for the next process.
                self._advance_budget(connection)
                connection.execute("UPDATE request_metrics SET physical_requests=physical_requests+1 WHERE id=1")
                connection.commit()
                logger.info("[ArXiv] 发起串行元数据请求")
                response = None
                try:
                    response = self._session.get(
                        current, headers=safe_headers, proxies=dict(proxies) if proxies else None,
                        timeout=timeout, stream=True, allow_redirects=False,
                    )
                    result = self._read_response(response, current)
                except (requests.ConnectionError, requests.Timeout,
                        requests.exceptions.ChunkedEncodingError, requests.exceptions.ContentDecodingError):
                    upstream_status = int(response.status_code) if response is not None else None
                    status_code = upstream_status if upstream_status in _RETRYABLE_STATUSES else 503
                    raise self._defer(
                        connection, current, status_code=status_code, upstream_status=upstream_status,
                        headers=response.headers if response is not None else None,
                        reason="arXiv 连接暂时不可用，已保存待重试请求",
                    ) from None
                except ArxivRequestError:
                    if response is not None and int(response.status_code) in _RETRYABLE_STATUSES:
                        raise self._defer(connection, current, status_code=int(response.status_code),
                                          headers=response.headers, upstream_status=int(response.status_code),
                                          reason="arXiv 来源冷却中，已保存待重试请求") from None
                    raise
                finally:
                    try:
                        if response is not None:
                            response.close()
                    finally:
                        self._advance_budget(connection)
                if result.status_code in _RETRYABLE_STATUSES:
                    raise self._defer(connection, current, status_code=result.status_code,
                                      headers=result.headers, upstream_status=result.status_code,
                                      reason="arXiv 来源冷却中，已保存待重试请求")
                if result.status_code == 200:
                    try:
                        validate_arxiv_atom(result.content)
                        if self.cache is not None:
                            self.cache.put(current, result.content, result.headers)
                    except ArxivCacheValidationError as exc:
                        raise self._defer(
                            connection, current, status_code=503, headers=result.headers,
                            upstream_status=result.status_code,
                            pagination_conflict=isinstance(exc, ArxivPaginationConflict),
                            reason=f"{exc}，已保存待重试请求",
                        ) from None
                    except ArxivRequestError as exc:
                        prefix = result.content[:65536].lower()
                        limited = any(text in prefix for text in (b"rate exceeded", b"too many requests", b"rate limit"))
                        reason = "arXiv 返回限流页" if limited else str(exc)
                        raise self._defer(
                            connection, current, status_code=429 if limited else 503,
                            headers=result.headers, upstream_status=result.status_code,
                            reason=f"{reason}，已保存待重试请求",
                        ) from None
                    self._complete(connection, current)
            if result.status_code not in _REDIRECT_STATUSES:
                return result
            location = next((value for key, value in result.headers.items() if key.lower() == "location"), "")
            if not location or redirect_index == 5:
                raise ArxivRequestError("arXiv 重定向次数过多或缺少目标")
            current = normalize_arxiv_query_url(urljoin(current, location))
        raise ArxivRequestError("arXiv 查询未完成")

    def close(self) -> None:
        close = getattr(self._session, "close", None)
        if callable(close):
            close()
