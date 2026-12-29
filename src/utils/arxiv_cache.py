"""Persistent, validated Atom pages for arXiv query retries.

This is a disposable HTTP-response cache. The research SQLite store remains
the authority for papers, processing and delivery. No network calls happen in
this module, and a corrupted cache can be discarded independently.
"""

from __future__ import annotations

try:
    import fcntl
except ImportError:  # pragma: no cover - Windows native fallback
    fcntl = None
import hashlib
import json
import logging
import re
import sqlite3
import time
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Callable, Mapping
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
from xml.etree import ElementTree
from zoneinfo import ZoneInfo


logger = logging.getLogger(__name__)

MAX_ARXIV_PAGE_BYTES = 8 * 1024 * 1024
_ATOM = "{http://www.w3.org/2005/Atom}"
_OPEN_SEARCH = "{http://a9.com/-/spec/opensearch/1.1/}"
_ARXIV = "{http://arxiv.org/schemas/atom}"
_ID = re.compile(r"(?:\d{4}\.\d{4,5}|[A-Za-z][A-Za-z0-9.-]*/\d{7})(?:v[1-9]\d*)?\Z")
_PARAMETER_ORDER = (
    "search_query", "id_list", "start", "max_results", "sortBy", "sortOrder"
)
_DEFAULTS = {
    "search_query": "", "id_list": "", "start": "0", "max_results": "10",
    "sortBy": "relevance", "sortOrder": "descending",
}
_CACHED_HEADERS = frozenset({
    "content-type", "date", "etag", "last-modified", "cache-control", "content-language"
})


class ArxivCacheValidationError(ValueError):
    """A query or response is unsuitable for the successful-page cache."""


class ArxivPaginationConflict(ArxivCacheValidationError):
    """Individually valid pages disagree on the query snapshot."""


@dataclass(frozen=True)
class CachedArxivPage:
    status_code: int
    content: bytes
    headers: dict[str, str]
    url: str


def announcement_cycle_id(now: float | None = None) -> str:
    """Invalidate around the documented announcement and indexing boundaries.

    Announcements are scheduled at 20:00 ET, OAI metadata is normally ready
    around 22:30 ET, and the query manual describes a midnight update. These
    are conservative cache boundaries, rather than an assertion that all
    interfaces publish at precisely the same time. ZoneInfo handles DST.
    """
    current = datetime.fromtimestamp(time.time() if now is None else now, ZoneInfo("America/New_York"))
    minute = current.hour * 60 + current.minute
    phase = "day" if minute < 20 * 60 else "announcement" if minute < 22 * 60 + 30 else "indexing"
    return f"{current.date().isoformat()}:{phase}"


def arxiv_paging_signature(total: str, updated: str) -> tuple[int, str]:
    """Compare result counts and the arXiv publication cycle for Atom pages."""
    # Live responses may stamp each page at render time. The full timestamp
    # is retained in the cache, while paging compares its publication cycle.
    timestamp = datetime.fromisoformat(updated.replace("Z", "+00:00"))
    if timestamp.utcoffset() is None:
        raise ValueError("arXiv feed timestamp must include a time zone")
    return int(total), announcement_cycle_id(timestamp.timestamp())


def _cycle(value: str | None, now: float) -> str:
    if value is None:
        return announcement_cycle_id(now)
    if not isinstance(value, str) or not value or len(value) > 256 or any(ord(c) < 32 for c in value):
        raise ArxivCacheValidationError("arXiv 缓存批次标识无效")
    return value


def canonical_arxiv_query_url(url: str) -> str:
    """Canonicalize supported query parameters without rewriting expressions."""
    if not isinstance(url, str) or not url or len(url) > 65536 or any(ord(c) < 32 for c in url):
        raise ArxivCacheValidationError("arXiv 查询地址无效")
    try:
        parsed = urlsplit(url)
        if (parsed.scheme != "https" or parsed.hostname != "export.arxiv.org"
                or parsed.port not in (None, 443) or parsed.username is not None
                or parsed.password is not None or parsed.path != "/api/query" or parsed.fragment):
            raise ValueError
        pairs = parse_qsl(parsed.query, keep_blank_values=True, strict_parsing=True, max_num_fields=12)
    except ValueError as exc:
        raise ArxivCacheValidationError("仅支持官方 HTTPS arXiv 查询地址") from exc
    values = dict(_DEFAULTS)
    seen: set[str] = set()
    for key, value in pairs:
        if key not in _DEFAULTS or key in seen:
            raise ArxivCacheValidationError("arXiv 查询参数重复或不受支持")
        if any(ord(c) < 32 or ord(c) == 127 for c in value):
            raise ArxivCacheValidationError("arXiv 查询参数包含控制字符")
        seen.add(key)
        values[key] = value
    if not values["search_query"].strip() and not values["id_list"].strip():
        raise ArxivCacheValidationError("arXiv 查询条件为空")
    if len(values["search_query"]) > 32768:
        raise ArxivCacheValidationError("arXiv 搜索表达式过长")
    if values["id_list"]:
        ids = [value.strip() for value in values["id_list"].split(",")]
        if len(ids) > 2000 or any(not _ID.fullmatch(value) for value in ids):
            raise ArxivCacheValidationError("arXiv 论文 ID 列表无效")
        # Keep the caller's ordering; only insignificant surrounding ID space
        # is removed. Reordering identifiers could change result ordering.
        values["id_list"] = ",".join(ids)
    for key, maximum, minimum in (("start", 30000, 0), ("max_results", 2000, 1)):
        raw = values[key]
        if not re.fullmatch(r"[0-9]{1,8}", raw):
            raise ArxivCacheValidationError("arXiv 分页参数无效")
        number = int(raw)
        if not minimum <= number <= maximum:
            raise ArxivCacheValidationError("arXiv 分页参数超出范围")
        values[key] = str(number)
    if values["sortBy"] not in {"relevance", "submittedDate", "lastUpdatedDate"}:
        raise ArxivCacheValidationError("arXiv 排序字段无效")
    if values["sortOrder"] not in {"ascending", "descending"}:
        raise ArxivCacheValidationError("arXiv 排序方向无效")
    query = urlencode([(key, values[key]) for key in _PARAMETER_ORDER])
    return urlunsplit(("https", "export.arxiv.org", "/api/query", query, ""))


def _text(node: ElementTree.Element, name: str, *, allow_empty: bool = False) -> str:
    elements = node.findall(name)
    if len(elements) != 1:
        raise ArxivCacheValidationError("arXiv Atom 必需字段缺失或重复")
    value = "".join(elements[0].itertext()).strip()
    if not value and not allow_empty:
        raise ArxivCacheValidationError("arXiv Atom 必需字段为空")
    return value


def _timestamp(node: ElementTree.Element, name: str) -> None:
    value = _text(node, name)
    try:
        timestamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ArxivCacheValidationError("arXiv Atom 时间格式无效") from exc
    if timestamp.tzinfo is None:
        raise ArxivCacheValidationError("arXiv Atom 时间缺少时区")


def atom_page_paper_ids(feed: ElementTree.Element) -> set[str]:
    """Read versioned paper IDs from an already validated feed."""
    return {
        urlsplit(entry.findtext(_ATOM + "id", "").strip()).path.removeprefix("/abs/")
        for entry in feed.findall(_ATOM + "entry")
    }


def validate_arxiv_atom_page(url: str, content: bytes, headers: Mapping[str, object] | None = None) -> str:
    """Validate a successful page before SDK parsing or cache reuse.

    ``itemsPerPage`` may describe the requested page size or the actual final
    page size. Both forms are accepted, including a valid empty result feed.
    """
    canonical = canonical_arxiv_query_url(url)
    if not isinstance(content, bytes) or not content or len(content) > MAX_ARXIV_PAGE_BYTES:
        raise ArxivCacheValidationError("arXiv 响应为空或超过缓存页大小上限")
    try:
        xml_text = content.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise ArxivCacheValidationError("arXiv Atom 响应不是 UTF-8") from exc
    if "\x00" in xml_text or "<!doctype" in xml_text.lower() or "<!entity" in xml_text.lower():
        raise ArxivCacheValidationError("arXiv Atom 响应包含不受支持的 XML 声明")
    for key, value in (headers or {}).items():
        if str(key).lower() == "content-type":
            media_type = str(value).split(";", 1)[0].strip().lower()
            if media_type not in {"application/atom+xml", "application/xml", "text/xml"}:
                raise ArxivCacheValidationError("arXiv 响应不是 Atom/XML")
    try:
        feed = ElementTree.fromstring(content)
    except ElementTree.ParseError as exc:
        raise ArxivCacheValidationError("arXiv Atom XML 无效") from exc
    if feed.tag != _ATOM + "feed":
        raise ArxivCacheValidationError("arXiv 响应缺少 Atom feed")
    feed_id = _text(feed, _ATOM + "id")
    _text(feed, _ATOM + "title")
    _timestamp(feed, _ATOM + "updated")
    if "/api/errors" in feed_id:
        raise ArxivCacheValidationError("arXiv 返回错误 feed")
    counts = {}
    for name in ("totalResults", "startIndex", "itemsPerPage"):
        raw = _text(feed, _OPEN_SEARCH + name)
        if not re.fullmatch(r"[0-9]{1,18}", raw):
            raise ArxivCacheValidationError("arXiv Atom 分页计数无效")
        counts[name] = int(raw)
    parameters = dict(parse_qsl(urlsplit(canonical).query, keep_blank_values=True))
    requested_start, requested_size = int(parameters["start"]), int(parameters["max_results"])
    entries = feed.findall(_ATOM + "entry")
    count = len(entries)
    if counts["startIndex"] != requested_start:
        raise ArxivCacheValidationError("arXiv Atom 页码与请求不一致")
    if count > requested_size or not count <= counts["itemsPerPage"] <= requested_size:
        raise ArxivCacheValidationError("arXiv Atom 页大小与请求不一致")
    total = counts["totalResults"]
    if (count and requested_start + count > total) or (not count and total > requested_start):
        raise ArxivCacheValidationError("arXiv Atom 条目数量与总数不一致")
    if count < counts["itemsPerPage"] and requested_start + count < total:
        raise ArxivCacheValidationError("arXiv Atom 分页内容不完整")
    identities: set[str] = set()
    for entry in entries:
        identity = _text(entry, _ATOM + "id")
        try:
            parsed = urlsplit(identity)
            paper_id = parsed.path.removeprefix("/abs/")
            valid_identity = (parsed.scheme in {"http", "https"} and parsed.hostname in {"arxiv.org", "www.arxiv.org"}
                              and parsed.path.startswith("/abs/") and _ID.fullmatch(paper_id)
                              and not parsed.query and not parsed.fragment and parsed.username is None and parsed.password is None)
        except ValueError:
            valid_identity = False
        if not valid_identity or paper_id in identities:
            raise ArxivCacheValidationError("arXiv Atom 包含错误或重复论文 ID")
        identities.add(paper_id)
        _text(entry, _ATOM + "title")
        _text(entry, _ATOM + "summary", allow_empty=True)
        _timestamp(entry, _ATOM + "published")
        _timestamp(entry, _ATOM + "updated")
        authors = entry.findall(_ATOM + "author")
        if not authors:
            raise ArxivCacheValidationError("arXiv Atom 论文缺少作者")
        for author in authors:
            _text(author, _ATOM + "name")
        primary = entry.findall(_ARXIV + "primary_category")
        categories = entry.findall(_ATOM + "category")
        links = entry.findall(_ATOM + "link")
        if len(primary) != 1 or not primary[0].get("term") or not categories or not links:
            raise ArxivCacheValidationError("arXiv Atom 论文缺少分类或链接")
        if any(not category.get("term") for category in categories):
            raise ArxivCacheValidationError("arXiv Atom 论文分类为空")
        for link in links:
            try:
                target = urlsplit(link.get("href", ""))
                if (target.scheme not in {"http", "https"} or not target.hostname
                        or target.username is not None or target.password is not None):
                    raise ValueError
            except ValueError as exc:
                raise ArxivCacheValidationError("arXiv Atom 论文链接无效") from exc
    return canonical


def _safe_headers(headers: Mapping[str, object] | None) -> dict[str, str]:
    values: dict[str, str] = {}
    for key, value in (headers or {}).items():
        name = str(key).lower()
        if name in _CACHED_HEADERS and isinstance(value, str) and len(value) <= 4096 and "\r" not in value and "\n" not in value:
            values[name] = value
    return values


class ArxivPageCache:
    """A bounded, process-safe SQLite cache of validated successful pages."""

    def __init__(
        self, data_dir: Path, *, clock: Callable[[], float] | None = None,
        max_entries: int = 1000, max_bytes: int = 128 * 1024 * 1024,
        retention_seconds: float = 3 * 24 * 60 * 60,
    ) -> None:
        if max_entries < 1 or max_bytes < 1 or retention_seconds <= 0:
            raise ValueError("arXiv 缓存容量和保留时间必须为正数")
        self.directory = Path(data_dir) / "arxiv"
        self.path = self.directory / "query_cache.sqlite"
        self._repair_gate = self.directory / ".query_cache_repair.gate"
        self.clock = clock or time.time
        self.max_entries, self.max_bytes = int(max_entries), int(max_bytes)
        self.retention_seconds = float(retention_seconds)

    @contextmanager
    def _connection(self):
        self.directory.mkdir(parents=True, exist_ok=True)
        with self._repair_gate.open("a+b") as gate:
            if fcntl is not None:
                fcntl.flock(gate.fileno(), fcntl.LOCK_SH)
            connection = None
            try:
                connection = sqlite3.connect(self.path, timeout=30)
                connection.row_factory = sqlite3.Row
                connection.execute("PRAGMA busy_timeout=30000")
                connection.execute("PRAGMA foreign_keys=ON")
                connection.execute("""CREATE TABLE IF NOT EXISTS cached_pages (
                    cache_key TEXT PRIMARY KEY, cycle_id TEXT NOT NULL,
                    url TEXT NOT NULL, content BLOB NOT NULL, headers TEXT NOT NULL,
                    sha256 TEXT NOT NULL, created_at REAL NOT NULL,
                    accessed_at REAL NOT NULL, byte_size INTEGER NOT NULL
                )""")
                connection.execute("""CREATE TABLE IF NOT EXISTS query_revisions (
                    query_key TEXT PRIMARY KEY, cycle_id TEXT NOT NULL,
                    signature TEXT NOT NULL, updated_at REAL NOT NULL
                )""")
                connection.execute("""CREATE TABLE IF NOT EXISTS cached_page_identities (
                    cache_key TEXT PRIMARY KEY REFERENCES cached_pages(cache_key) ON DELETE CASCADE,
                    revision_key TEXT NOT NULL, paper_ids TEXT NOT NULL
                )""")
                connection.execute("""CREATE INDEX IF NOT EXISTS cached_page_identities_revision
                    ON cached_page_identities(revision_key)""")
                yield connection
                connection.commit()
            except BaseException:
                if connection is not None:
                    connection.rollback()
                raise
            finally:
                if connection is not None:
                    connection.close()
                if fcntl is not None:
                    fcntl.flock(gate.fileno(), fcntl.LOCK_UN)

    @staticmethod
    def _is_corruption(exc: sqlite3.DatabaseError) -> bool:
        code = getattr(exc, "sqlite_errorcode", 0) & 0xFF
        return code in {sqlite3.SQLITE_CORRUPT, sqlite3.SQLITE_NOTADB}

    def _repair(self, exc: sqlite3.DatabaseError) -> None:
        if not self._is_corruption(exc):
            logger.warning("[ArXiv] 查询页缓存暂不可用，后续请求将重新检查")
            return
        self.directory.mkdir(parents=True, exist_ok=True)
        with self._repair_gate.open("a+b") as gate:
            if fcntl is not None:
                fcntl.flock(gate.fileno(), fcntl.LOCK_EX)
            try:
                try:
                    with sqlite3.connect(self.path, timeout=30) as check:
                        if check.execute("PRAGMA quick_check(1)").fetchone()[0] == "ok":
                            return
                except sqlite3.DatabaseError:
                    pass
                # These are exclusively this module's disposable cache files.
                # The shared repair gate excludes concurrent cache users.
                for suffix in ("", "-journal", "-wal", "-shm"):
                    Path(str(self.path) + suffix).unlink(missing_ok=True)
                logger.warning("[ArXiv] 查询页缓存损坏，已清理并将重新获取有效页面")
            finally:
                if fcntl is not None:
                    fcntl.flock(gate.fileno(), fcntl.LOCK_UN)

    @staticmethod
    def _key(url: str, cycle: str) -> str:
        # Older entries were never checked for overlap with other pages.
        return hashlib.sha256(f"v2\0{cycle}\0{url}".encode()).hexdigest()

    def invalidate_query(self, url: str) -> None:
        """Discard every page of a query after an observed index transition."""
        canonical = canonical_arxiv_query_url(url)
        query = dict(parse_qsl(urlsplit(canonical).query, keep_blank_values=True))
        query.pop("start", None)
        try:
            with self._connection() as connection:
                for key, stored_url in connection.execute("SELECT cache_key,url FROM cached_pages").fetchall():
                    stored = dict(parse_qsl(urlsplit(stored_url).query, keep_blank_values=True))
                    stored.pop("start", None)
                    if stored == query:
                        connection.execute("DELETE FROM cached_pages WHERE cache_key=?", (key,))
                connection.execute("DELETE FROM query_revisions WHERE query_key LIKE ?",
                                   (self._query_key(canonical) + ":%",))
        except sqlite3.DatabaseError as exc:
            self._repair(exc)

    @staticmethod
    def _query_key(url: str) -> str:
        parameters = dict(parse_qsl(urlsplit(url).query, keep_blank_values=True))
        parameters.pop("start", None)
        query = urlencode(sorted(parameters.items()))
        return hashlib.sha256(f"v2\0{query}".encode()).hexdigest()

    def get(self, url: str, *, cycle_id: str | None = None) -> CachedArxivPage | None:
        canonical = canonical_arxiv_query_url(url)
        now = self.clock()
        cycle = _cycle(cycle_id, now)
        key = self._key(canonical, cycle)
        try:
            with self._connection() as connection:
                row = connection.execute("SELECT * FROM cached_pages WHERE cache_key = ?", (key,)).fetchone()
                if row is None:
                    return None
                try:
                    content = bytes(row["content"])
                    headers = json.loads(row["headers"])
                    if (row["url"] != canonical or row["cycle_id"] != cycle
                            or row["created_at"] < now - self.retention_seconds
                            or row["created_at"] > now + 60
                            or len(content) != row["byte_size"]
                            or hashlib.sha256(content).hexdigest() != row["sha256"]
                            or not isinstance(headers, dict)):
                        raise ArxivCacheValidationError("arXiv 缓存完整性检查失败")
                    validate_arxiv_atom_page(canonical, content, headers)
                    headers = _safe_headers(headers)
                except (TypeError, ValueError, KeyError, ArxivCacheValidationError):
                    connection.execute("DELETE FROM cached_pages WHERE cache_key = ?", (key,))
                    logger.warning("[ArXiv] 已忽略损坏或过期的查询页缓存")
                    return None
                connection.execute("UPDATE cached_pages SET accessed_at = ? WHERE cache_key = ?", (now, key))
                return CachedArxivPage(200, content, headers, canonical)
        except sqlite3.DatabaseError as exc:
            self._repair(exc)
            return None

    def put(
        self, url: str, content: bytes, headers: Mapping[str, object] | None = None,
        *, cycle_id: str | None = None,
    ) -> CachedArxivPage:
        canonical = validate_arxiv_atom_page(url, content, headers)
        now = self.clock()
        cycle = _cycle(cycle_id, now)
        safe_headers = _safe_headers(headers)
        page = CachedArxivPage(200, content, safe_headers, canonical)
        if len(content) > self.max_bytes:
            return page
        key = self._key(canonical, cycle)
        feed = ElementTree.fromstring(content)
        revision = (_text(feed, _OPEN_SEARCH + "totalResults"), _text(feed, _ATOM + "updated"))
        signature = arxiv_paging_signature(*revision)
        paper_ids = atom_page_paper_ids(feed)
        query_key = self._query_key(canonical)
        revision_key = query_key + ":" + cycle
        for attempt in range(2):
            try:
                with self._connection() as connection:
                    connection.execute("BEGIN IMMEDIATE")
                    previous = connection.execute("SELECT signature FROM query_revisions WHERE query_key=?", (revision_key,)).fetchone()
                    problem = ""
                    validation_error = ArxivPaginationConflict
                    if previous is not None:
                        try:
                            prior_signature = arxiv_paging_signature(*json.loads(previous[0]))
                            if prior_signature != signature:
                                problem = "arXiv 分页期间索引已更新"
                        except (AttributeError, OverflowError, TypeError, ValueError):
                            problem = "arXiv 缓存的分页概要无效"
                            validation_error = ArxivCacheValidationError
                    if not problem:
                        other_pages = connection.execute("""
                            SELECT paper_ids FROM cached_page_identities JOIN cached_pages USING (cache_key)
                            WHERE revision_key=? AND cache_key!=? AND created_at BETWEEN ? AND ?
                        """, (revision_key, key, now - self.retention_seconds, now + 60))
                        try:
                            if any(not paper_ids.isdisjoint(json.loads(row[0])) for row in other_pages):
                                problem = "arXiv 同一查询的分页包含重复论文"
                        except (TypeError, ValueError):
                            problem = "arXiv 缓存的分页论文标识无效"
                            validation_error = ArxivCacheValidationError
                    if problem:
                        connection.execute("""DELETE FROM cached_pages WHERE cache_key IN
                            (SELECT cache_key FROM cached_page_identities WHERE revision_key=?)""", (revision_key,))
                        connection.execute("DELETE FROM query_revisions WHERE query_key=?", (revision_key,))
                        # Persist invalidation even though the current caller
                        # must stop its mixed scan and restart from page zero.
                        connection.commit()
                        raise validation_error(f"{problem}，已清理本查询缓存供完整重扫")
                    connection.execute("INSERT OR REPLACE INTO query_revisions VALUES(?,?,?,?)", (revision_key, cycle, json.dumps(revision), now))
                    connection.execute("""INSERT INTO cached_pages
                        (cache_key,cycle_id,url,content,headers,sha256,created_at,accessed_at,byte_size)
                        VALUES (?,?,?,?,?,?,?,?,?)
                        ON CONFLICT(cache_key) DO UPDATE SET content=excluded.content,
                        headers=excluded.headers,sha256=excluded.sha256,
                        created_at=excluded.created_at,accessed_at=excluded.accessed_at,
                        byte_size=excluded.byte_size""",
                        (key, cycle, canonical, content, json.dumps(safe_headers),
                         hashlib.sha256(content).hexdigest(), now, now, len(content)))
                    connection.execute("INSERT OR REPLACE INTO cached_page_identities VALUES(?,?,?)",
                                       (key, revision_key, json.dumps(sorted(paper_ids))))
                    connection.execute("DELETE FROM cached_pages WHERE created_at < ?", (now - self.retention_seconds,))
                    connection.execute("DELETE FROM query_revisions WHERE updated_at < ?", (now - self.retention_seconds,))
                    rows = connection.execute("SELECT cache_key,byte_size FROM cached_pages ORDER BY accessed_at DESC,created_at DESC,cache_key DESC").fetchall()
                    retained_count = retained_bytes = 0
                    expired = []
                    for row in rows:
                        if retained_count + 1 > self.max_entries or retained_bytes + row["byte_size"] > self.max_bytes:
                            expired.append((row["cache_key"],))
                        else:
                            retained_count += 1
                            retained_bytes += row["byte_size"]
                    connection.executemany("DELETE FROM cached_pages WHERE cache_key = ?", expired)
                return page
            except sqlite3.DatabaseError as exc:
                self._repair(exc)
                if attempt or not self._is_corruption(exc):
                    return page
        return page
