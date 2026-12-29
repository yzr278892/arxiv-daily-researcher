"""
WebDAV 同步模块

按需同步配置和数据文件到 WebDAV 服务器。
不常驻运行，只在需要同步时临时调用。
"""

import errno
import hashlib
import json
import logging
import os
import re
import shutil
import sqlite3
import stat
import tempfile
import time
import unicodedata
import uuid
from bisect import bisect_right
from contextlib import ExitStack, closing, contextmanager, nullcontext
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.parse import quote, unquote, urljoin, urlsplit, urlunsplit
from xml.etree import ElementTree

try:  # ``fcntl`` is unavailable on native Windows but WebDAV upload still works there.
    import fcntl
except ImportError:  # pragma: no cover - exercised only on non-POSIX platforms
    fcntl = None

import requests
from requests.auth import HTTPBasicAuth

from utils.report_publication import REPORT_STAGING_DIRECTORY, recover_report_publications
from utils.safe_url import safe_configured_http_url

logger = logging.getLogger(__name__)


DEFAULT_WEBDAV_REQUEST_TIMEOUT_SECONDS = 30
_AUTOMATIC_VERIFY_INTERVAL = 60 * 60
# Remote WebDAV endpoints are user-configured, but a compromised server or an
# incorrectly pointed endpoint must not turn a restore into unbounded local
# disk consumption.  The values are deliberately generous for normal history
# and report archives while still providing a deterministic safety boundary.
MAX_WEBDAV_PROPFIND_RESPONSE_BYTES = 4 * 1024 * 1024
MAX_WEBDAV_FILE_DOWNLOAD_BYTES = 512 * 1024 * 1024
MAX_WEBDAV_TOTAL_DOWNLOAD_BYTES = 2 * 1024 * 1024 * 1024
MAX_WEBDAV_DIRECTORY_DEPTH = 32
MAX_WEBDAV_DIRECTORY_ENTRIES = 100_000
MAX_WEBDAV_MANIFEST_BYTES = 32 * 1024 * 1024
_WEBDAV_NAMESPACE = "DAV:"
_WINDOWS_RESERVED_FILENAMES = {
    "CON",
    "PRN",
    "AUX",
    "NUL",
    *(f"COM{index}" for index in range(1, 10)),
    *(f"LPT{index}" for index in range(1, 10)),
}


@dataclass(frozen=True)
class _WebDAVDirectoryEntry:
    """One validated, direct child returned by a WebDAV PROPFIND response."""

    remote_path: str
    name: str
    is_collection: bool
    content_length: Optional[int]


@dataclass(frozen=True)
class _LocalStoragePaths:
    data_dir: Path
    database: Path
    reports_dir: Path

    def resolved(self) -> "_LocalStoragePaths":
        return _LocalStoragePaths(
            self.data_dir.resolve(), self.database.resolve(), self.reports_dir.resolve(),
        )


_CONFIG_ARTIFACT = "configs/config.json"
_DATABASE_ARTIFACT = "data/daily_research/daily_research.db"
_KEYWORDS_ARTIFACT = "data/keywords/"
_REPORTS_ARTIFACT = "data/reports/"
_SNAPSHOT_ROOT = ".adr-snapshots"
_SNAPSHOT_MANIFEST = f"{_SNAPSHOT_ROOT}/current.json"
_BACKUP_ARTIFACTS = {_CONFIG_ARTIFACT, _DATABASE_ARTIFACT, _KEYWORDS_ARTIFACT, _REPORTS_ARTIFACT}
_OBJECT_DIGEST = re.compile(r"[a-f0-9]{64}")
_STRONG_ETAG = re.compile(r'"[\x21\x23-\x7e]*"')


@dataclass(frozen=True)
class _SnapshotFile:
    path: str
    size: int
    sha256: str


class _WebDAVFileMissing(RuntimeError):
    pass


class _SnapshotChanged(RuntimeError):
    pass


class _SnapshotTooLarge(RuntimeError):
    code = "backup_too_large"


class _SnapshotObjectUnavailable(RuntimeError):
    code = "backup_object_unavailable"


class _SnapshotLockUnavailable(RuntimeError):
    code = "backup_lock_unavailable"


class _SnapshotChecksumError(RuntimeError):
    def __init__(self, digest: str):
        self.digest = digest
        super().__init__("WebDAV 快照内容校验失败")


class _WebDAVDirectoryError(RuntimeError):
    def __init__(self, path: str, status: int):
        self.status = status
        super().__init__(f"WebDAV PROPFIND 目录枚举失败 {path!r}: HTTP {status}")


class _RestoreTransaction:
    """Install staged files and retain prior copies until the restore commits."""

    def __init__(self, cleanup: ExitStack):
        self.cleanup = cleanup
        self.rollback = ExitStack()
        self.destinations: set[Path] = set()

    def ensure_directory(self, target: Path) -> None:
        if target.is_symlink():
            raise ValueError("WebDAV 恢复目录不能是符号链接")
        if target.is_dir():
            return
        self.ensure_directory(target.parent)
        target.mkdir()
        self.rollback.callback(target.rmdir)

    def _reserve_destination(self, target: Path) -> bool:
        if target in self.destinations:
            raise ValueError("WebDAV 恢复目标重叠或指向符号链接")
        self.destinations.add(target)
        try:
            mode = target.lstat().st_mode
        except FileNotFoundError:
            return False
        if stat.S_ISLNK(mode):
            raise ValueError("WebDAV 恢复目标重叠或指向符号链接")
        if not stat.S_ISREG(mode):
            raise ValueError("WebDAV 恢复目标不是普通文件")
        return True

    def _rollback_path(self, target: Path) -> Path:
        with tempfile.NamedTemporaryFile(
            dir=target.parent, prefix=".webdav-rollback-", delete=False
        ) as handle:
            previous = Path(handle.name)
        self.cleanup.callback(previous.unlink, missing_ok=True)
        return previous

    def _save_destination(self, target: Path) -> Optional[Path]:
        if not self._reserve_destination(target):
            return None
        previous = self._rollback_path(target)
        shutil.copy2(target, previous)
        return previous

    def install(self, source: Path, target: Path) -> None:
        self.ensure_directory(target.parent)
        previous = self._save_destination(target)
        try:
            os.replace(source, target)
        except OSError as exc:
            if exc.errno != errno.EXDEV:
                raise
            with tempfile.NamedTemporaryFile(
                dir=target.parent, prefix=".webdav-install-", delete=False
            ) as handle:
                temporary = Path(handle.name)
            try:
                shutil.copyfile(source, temporary)
                os.replace(temporary, target)
            finally:
                temporary.unlink(missing_ok=True)
        if previous is None:
            self.rollback.callback(target.unlink, missing_ok=True)
        else:
            self.rollback.callback(os.replace, previous, target)

    def remove(self, target: Path) -> None:
        if not self._reserve_destination(target):
            return
        previous = self._rollback_path(target)
        try:
            os.replace(target, previous)
        except FileNotFoundError:
            # SQLite can remove a sidecar when its last connection closes.
            return
        self.rollback.callback(os.replace, previous, target)


def _decode_webdav_path_segment(segment: str) -> str:
    """Decode a user-facing path segment before checking traversal semantics."""
    value = segment
    # A single decode catches normal ``%2e%2e``.  Repeating a small bounded
    # number of times also catches accidental/double-encoded traversal without
    # turning path validation into an unbounded parser.
    for _ in range(4):
        decoded = unquote(value)
        if decoded == value:
            break
        value = decoded
    return value


def normalize_webdav_remote_path(value: object) -> str:
    """Normalize a relative WebDAV root and reject traversal/URL syntax.

    WebDAV paths are subsequently handed to a third-party client library.  A
    user normally enters a simple directory such as ``/arxiv-researcher/``;
    treating ``..``, encoded separators or query syntax as ordinary text would
    let that library target a surprising remote location.  The empty value is
    retained as a compatibility spelling for the server's configured root.
    """
    if not isinstance(value, str):
        raise ValueError("WebDAV 远程路径必须是字符串")
    raw_path = value.strip()
    if not raw_path or raw_path == "/":
        return ""
    if any(ord(character) < 0x20 for character in raw_path):
        raise ValueError("WebDAV 远程路径不能包含控制字符")
    if "\\" in raw_path or "?" in raw_path or "#" in raw_path:
        raise ValueError("WebDAV 远程路径不能包含反斜杠、查询参数或片段")

    normalized_parts = []
    for raw_part in raw_path.strip("/").split("/"):
        if not raw_part:
            continue
        part = _decode_webdav_path_segment(raw_part)
        if (
            not part
            or part in {".", ".."}
            or "/" in part
            or "\\" in part
            or any(ord(character) < 0x20 for character in part)
        ):
            raise ValueError(f"WebDAV 远程路径包含不安全的目录段: {raw_part!r}")
        normalized_parts.append(part)
    return "/".join(normalized_parts)


def normalize_webdav_base_url(value: object) -> str:
    """Validate and normalize a WebDAV HTTP(S) endpoint without credentials."""
    url = safe_configured_http_url(value, allow_query=False)
    if not url:
        raise ValueError("WebDAV URL 必须是无内嵌凭据的有效 HTTP(S) 地址")
    parsed = urlsplit(url)
    path = normalize_webdav_remote_path(parsed.path)
    # ``webdavclient3`` expects hostname + optional base path and appends its
    # own remote path.  Preserve a configured DAV endpoint path, but never an
    # ambiguous trailing slash, query or fragment.
    normalized_path = (
        "/" + "/".join(quote(part, safe="@:+,;=()[]") for part in path.split("/"))
        if path
        else ""
    )
    return urlunsplit((parsed.scheme, parsed.netloc, normalized_path, "", ""))


def normalize_webdav_username(value: object) -> str:
    """Validate a Basic-auth username without changing its meaningful bytes."""
    if not isinstance(value, str):
        raise ValueError("WebDAV 用户名必须是字符串")
    username = value.strip()
    if (
        not username
        or ":" in username
        or any(ord(character) < 0x20 for character in username)
    ):
        raise ValueError("WebDAV 用户名不能为空且不能包含冒号或控制字符")
    return username


def validate_webdav_password(value: object) -> str:
    """Keep Basic-auth password input out of header-injection territory."""
    if not isinstance(value, str):
        raise ValueError("WebDAV 密码必须是字符串")
    if any(ord(character) < 0x20 for character in value):
        raise ValueError("WebDAV 密码不能包含控制字符")
    return value


# The WebUI currently writes ordinary five-field crontab expressions.  Keep
# the matcher here instead of adding a dependency just to wake a tiny worker
# once per minute.  It deliberately accepts the useful, standard subset of
# Vixie cron (lists, ranges, and steps) and rejects malformed expressions
# rather than silently running at an unexpected time.
_CRON_NICKNAMES = {
    "@yearly": "0 0 1 1 *",
    "@annually": "0 0 1 1 *",
    "@monthly": "0 0 1 * *",
    "@weekly": "0 0 * * 0",
    "@daily": "0 0 * * *",
    "@midnight": "0 0 * * *",
    "@hourly": "0 * * * *",
}
_CRON_MONTH_NAMES = {
    "jan": 1,
    "feb": 2,
    "mar": 3,
    "apr": 4,
    "may": 5,
    "jun": 6,
    "jul": 7,
    "aug": 8,
    "sep": 9,
    "oct": 10,
    "nov": 11,
    "dec": 12,
}
_CRON_WEEKDAY_NAMES = {
    "sun": 0,
    "mon": 1,
    "tue": 2,
    "wed": 3,
    "thu": 4,
    "fri": 5,
    "sat": 6,
}


def _cron_value(
    raw_value: str,
    minimum: int,
    maximum: int,
    names: Optional[Dict[str, int]],
) -> int:
    """Parse one cron value and keep errors actionable for configuration users."""
    normalized = raw_value.lower()
    if names and normalized in names:
        value = names[normalized]
    elif re.fullmatch(r"\d+", normalized):
        value = int(normalized)
    else:
        raise ValueError(f"无效 cron 字段值: {raw_value!r}")

    if not minimum <= value <= maximum:
        raise ValueError(f"cron 字段值超出范围 {minimum}-{maximum}: {raw_value!r}")
    return value


def _cron_field_values(
    expression: str,
    minimum: int,
    maximum: int,
    names: Optional[Dict[str, int]] = None,
) -> set[int]:
    """Expand one standard cron field into its possible values.

    A field is small (at most 60 possible values), so expanding ranges is both
    clearer and less error-prone than relying on fragile arithmetic shortcuts.
    """
    if not expression or expression.strip() != expression:
        raise ValueError("cron 字段不能为空或包含首尾空格")

    matched_values: set[int] = set()
    for component in expression.lower().split(","):
        if not component:
            raise ValueError(f"无效 cron 列表: {expression!r}")

        if component.count("/") > 1:
            raise ValueError(f"无效 cron 步长: {component!r}")
        if "/" in component:
            base, raw_step = component.split("/", 1)
            if not re.fullmatch(r"\d+", raw_step) or int(raw_step) <= 0:
                raise ValueError(f"无效 cron 步长: {component!r}")
            step = int(raw_step)
        else:
            base = component
            step = 1

        if base == "*":
            start, end = minimum, maximum
        elif "-" in base:
            if base.count("-") != 1:
                raise ValueError(f"无效 cron 范围: {component!r}")
            raw_start, raw_end = base.split("-", 1)
            start = _cron_value(raw_start, minimum, maximum, names)
            end = _cron_value(raw_end, minimum, maximum, names)
            if start > end:
                raise ValueError(f"cron 范围起点不能大于终点: {component!r}")
        else:
            if step != 1:
                raise ValueError(f"cron 步长必须用于 * 或范围: {component!r}")
            start = end = _cron_value(base, minimum, maximum, names)

        matched_values.update(range(start, end + 1, step))

    # In a crontab Sunday may be written as either 0 or 7.  Preserve both
    # spellings without making ranges such as 0-7 behave strangely.
    if minimum == 0 and maximum == 7 and 7 in matched_values:
        matched_values.add(0)
    return matched_values


def _cron_field_matches(expression, value, minimum, maximum, names=None) -> bool:
    return value in _cron_field_values(expression, minimum, maximum, names)


def cron_schedule_matches(schedule: str, now: Optional[datetime] = None) -> bool:
    """Return whether a five-field cron schedule matches the local minute.

    The Docker cron daemon and this helper both use the container's local time
    (controlled by ``TZ``).  Day-of-month/day-of-week follows crontab's OR
    semantics when both fields are restricted.
    """
    if not isinstance(schedule, str):
        raise ValueError("cron 表达式必须是字符串")

    minute, hour, day_of_month, month, day_of_week = _parse_cron_schedule(schedule)
    current = now or datetime.now()
    if not _cron_field_matches(minute, current.minute, 0, 59):
        return False
    if not _cron_field_matches(hour, current.hour, 0, 23):
        return False
    return _cron_date_matches(day_of_month, month, day_of_week, current)


def _cron_date_matches(day_of_month: str, month: str, day_of_week: str, current: datetime) -> bool:
    if not _cron_field_matches(month, current.month, 1, 12, _CRON_MONTH_NAMES):
        return False

    dom_matches = _cron_field_matches(day_of_month, current.day, 1, 31)
    # datetime.weekday() is Monday=0; cron is Sunday=0 (or 7).
    cron_weekday = (current.weekday() + 1) % 7
    dow_matches = _cron_field_matches(
        day_of_week, cron_weekday, 0, 7, _CRON_WEEKDAY_NAMES
    )
    dom_is_wildcard = day_of_month == "*"
    dow_is_wildcard = day_of_week == "*"
    if dom_is_wildcard and dow_is_wildcard:
        return True
    if dom_is_wildcard:
        return dow_matches
    if dow_is_wildcard:
        return dom_matches
    return dom_matches or dow_matches


def latest_cron_schedule_match(schedule: str, start: datetime, until: datetime) -> Optional[datetime]:
    """Find the latest missed local minute without walking every minute."""
    if until < start:
        return None
    minute, hour, day_of_month, month, day_of_week = _parse_cron_schedule(schedule)
    minutes = _cron_field_values(minute, 0, 59)
    clock = sorted(
        hour_value * 60 + minute_value
        for hour_value in _cron_field_values(hour, 0, 23)
        for minute_value in minutes
    )
    midnight = until.replace(hour=0, minute=0, second=0, microsecond=0)
    first_day = start.replace(hour=0, minute=0, second=0, microsecond=0)
    upper = until.hour * 60 + until.minute
    while True:
        if _cron_date_matches(day_of_month, month, day_of_week, midnight):
            position = bisect_right(clock, upper)
            if position:
                candidate = midnight + timedelta(minutes=clock[position - 1])
                return candidate if candidate >= start else None
        if midnight == first_day:
            return None
        midnight -= timedelta(days=1)
        upper = 1439


def _parse_cron_schedule(schedule: str) -> tuple[str, str, str, str, str]:
    """Normalize and fully validate one five-field cron expression."""
    if not isinstance(schedule, str):
        raise ValueError("cron 表达式必须是字符串")

    normalized = _CRON_NICKNAMES.get(schedule.strip().lower(), schedule.strip())
    fields = normalized.split()
    if len(fields) != 5:
        raise ValueError("cron 表达式必须包含 5 个字段（分 时 日 月 周）")

    minute, hour, day_of_month, month, day_of_week = fields
    # _cron_field_matches expands every list component before returning.  The
    # arbitrary values only trigger validation; they are not used for matching.
    _cron_field_matches(minute, 0, 0, 59)
    _cron_field_matches(hour, 0, 0, 23)
    _cron_field_matches(day_of_month, 1, 1, 31)
    _cron_field_matches(month, 1, 1, 12, _CRON_MONTH_NAMES)
    _cron_field_matches(day_of_week, 0, 0, 7, _CRON_WEEKDAY_NAMES)
    return minute, hour, day_of_month, month, day_of_week


def validate_cron_schedule(schedule: str) -> str:
    """Validate a standard WebDAV schedule and return its normalized spelling."""
    _parse_cron_schedule(schedule)
    return _CRON_NICKNAMES.get(schedule.strip().lower(), schedule.strip())


class WebDAVSync:
    """
    WebDAV 文件同步客户端。

    按需启动，执行完立即退出，不占用持续资源。

    注意：坚果云等 WebDAV 服务器不支持 HEAD 请求，因此使用
    disable_check=True 绕过 webdavclient3 内置的 HEAD 检查，
    改用 PROPFIND 进行所有存在性检查。
    """

    def __init__(
        self,
        url: str,
        username: str,
        password: str,
        remote_path: str = "/arxiv-daily-researcher/",
        proxy_url: str = "",
        no_proxy: str = "",
    ):
        try:
            from webdav3.client import Client
        except ImportError:
            raise ImportError(
                "WebDAV 同步需要 webdavclient3 库。请运行: pip install webdavclient3"
            )

        # Validate before constructing the third-party client.  It otherwise
        # accepts traversal-like paths and endpoints with embedded credentials.
        hostname = normalize_webdav_base_url(url)
        username = normalize_webdav_username(username)
        password = validate_webdav_password(password)
        self.remote_root = normalize_webdav_remote_path(remote_path)

        # webdav_hostname 必须去除末尾斜杠，避免 webdavclient3 拼接出 // 导致 403 错误
        options = {
            "webdav_hostname": hostname,
            "webdav_login": username,
            "webdav_password": password,
            "webdav_timeout": DEFAULT_WEBDAV_REQUEST_TIMEOUT_SECONDS,
            # 坚果云等服务器不支持 HEAD 请求，必须禁用 check
            # 后续所有存在性检查改用 _check_remote()（基于 PROPFIND）
            "disable_check": True,
        }
        self.client = Client(options)
        self._project_root = Path(__file__).resolve().parent.parent.parent

        # 用于直接 HTTP 请求的 session（绕过 webdavclient3 的 HEAD check）
        self._http = requests.Session()
        if proxy_url:
            from utils.llm_proxy import requests_proxy_kwargs

            proxy_mapping = requests_proxy_kwargs(
                hostname, proxy_url=proxy_url, no_proxy=no_proxy
            ).get("proxies") or {}
            if proxy_mapping:
                self._http.proxies.update(proxy_mapping)
                # webdavclient3 owns a separate requests.Session for PUT/GET/MKCOL.
                # Its advertised ``proxy_hostname`` option is ignored by the
                # supported 3.x client, so set the real session proxy explicitly.
                client_session = getattr(self.client, "session", None)
                if client_session is None or not hasattr(client_session, "proxies"):
                    raise RuntimeError("WebDAV 客户端不支持配置网络代理")
                client_session.proxies.update(proxy_mapping)
        self._http.auth = HTTPBasicAuth(username, password)
        self._base_url = hostname
        self._username = username

    def _local_storage_paths(
        self, data_dir: Optional[Path] = None, *, config_path: Optional[Path] = None
    ) -> _LocalStoragePaths:
        """Resolve storage using current settings or a validated staged config."""
        from utils.config_io import legacy_config_path, read_config_json, runtime_config_path
        from utils.runtime_settings import load_runtime_settings, load_storage_settings

        if config_path is not None:
            read_config_json(config_path)
            settings = load_runtime_settings(self._project_root, config_path)
        else:
            runtime_path = runtime_config_path(self._project_root)
            live = runtime_path if runtime_path.exists() else legacy_config_path(self._project_root)
            settings = load_storage_settings(self._project_root, read_config_json(live))

        configured_data_dir = settings.DATA_DIR
        database = settings.DAILY_RESEARCH_DB_PATH
        reports_dir = settings.REPORTS_DIR

        # Explicit alternate data trees retain their own database and reports.
        if data_dir is not None and data_dir.resolve() != configured_data_dir.resolve():
            return _LocalStoragePaths(
                data_dir, data_dir / "daily_research" / "daily_research.db", data_dir / "reports"
            )
        return _LocalStoragePaths(configured_data_dir, database, reports_dir)

    def _remote(self, rel_path: str) -> str:
        """将相对路径拼接到 remote_root 下，返回完整远程路径。"""
        rel = normalize_webdav_remote_path(rel_path)
        if self.remote_root:
            return f"{self.remote_root}/{rel}" if rel else self.remote_root
        return rel

    def _url(self, remote_path: str) -> str:
        """构建完整的 WebDAV URL。"""
        path = normalize_webdav_remote_path(remote_path)
        if not path:
            return self._base_url
        # Quote each already-validated segment rather than letting path data
        # reinterpret a query/fragment or a slash at URL construction time.
        encoded_path = "/".join(quote(part, safe="@:+,;=()[]") for part in path.split("/"))
        return f"{self._base_url}/{encoded_path}"

    @staticmethod
    def _safe_download_filename(value: object) -> str:
        """Return one portable local filename, rejecting traversal spellings.

        PROPFIND ``href`` values are remote input.  Even if a WebDAV library
        considers a name valid, it must never become an absolute path, a parent
        traversal, a separator, or a Windows device name when this project is
        restored on another host.
        """
        if not isinstance(value, str):
            raise ValueError("WebDAV 远端文件名必须是字符串")
        name = _decode_webdav_path_segment(value)
        if (
            not name
            or name in {".", ".."}
            or "/" in name
            or "\\" in name
            or any(character in '<>:"|?*' for character in name)
            or name != name.rstrip(". ")
            or name.rstrip(". ").upper() in _WINDOWS_RESERVED_FILENAMES
            or any(ord(character) < 0x20 for character in name)
        ):
            raise ValueError(f"WebDAV 返回了不安全的文件名: {value!r}")
        return name

    def _href_to_remote_path(self, href: object, parent_remote: str) -> str:
        """Resolve a DAV href and map it back below the configured endpoint.

        Servers commonly return an absolute-path href containing the endpoint
        prefix (for example ``/dav/root/project/data``), while others return a
        same-origin absolute URI or a relative child name.  Resolve all three
        forms against the directory we asked for, then require the result to
        remain on the exact configured HTTP origin and below its base path.
        """
        if not isinstance(href, str) or not href.strip():
            raise ValueError("WebDAV PROPFIND 返回了空 href")
        raw_href = href.strip()
        raw_parsed = urlsplit(raw_href)
        if raw_parsed.query or raw_parsed.fragment or raw_parsed.username or raw_parsed.password:
            raise ValueError(f"WebDAV PROPFIND 返回了不安全 href: {href!r}")

        request_url = self._url(parent_remote).rstrip("/") + "/"
        resolved_url = urljoin(request_url, raw_href)
        resolved = urlsplit(resolved_url)
        base = urlsplit(self._base_url)
        try:
            resolved_scheme = resolved.scheme.casefold()
            base_scheme = base.scheme.casefold()
            resolved_port = resolved.port or (443 if resolved_scheme == "https" else 80)
            base_port = base.port or (443 if base_scheme == "https" else 80)
            same_origin = (
                resolved_scheme == base_scheme
                and resolved.hostname is not None
                and base.hostname is not None
                and resolved.hostname.casefold() == base.hostname.casefold()
                and resolved_port == base_port
            )
        except ValueError as exc:
            raise ValueError(f"WebDAV PROPFIND 返回了无效 href: {href!r}") from exc
        if (
            not same_origin
            or resolved.query
            or resolved.fragment
            or resolved.username is not None
            or resolved.password is not None
        ):
            raise ValueError(f"WebDAV PROPFIND 返回了端点外 href: {href!r}")

        base_path = normalize_webdav_remote_path(base.path)
        resolved_path = normalize_webdav_remote_path(resolved.path)
        if not base_path:
            return resolved_path
        if resolved_path == base_path:
            return ""
        prefix = base_path + "/"
        if not resolved_path.startswith(prefix):
            raise ValueError(f"WebDAV PROPFIND 返回了端点路径外 href: {href!r}")
        return resolved_path[len(prefix) :]

    def _remote_child_entry(self, parent_remote: str, href: object) -> tuple[str, str]:
        """Ensure an href is a direct child of the directory that was listed."""
        parent = normalize_webdav_remote_path(parent_remote)
        remote_path = self._href_to_remote_path(href, parent)
        if not parent:
            parts = remote_path.split("/") if remote_path else []
        else:
            prefix = parent + "/"
            if not remote_path.startswith(prefix):
                raise ValueError(
                    f"WebDAV PROPFIND 返回了目录外的条目: {href!r}（目录 {parent!r}）"
                )
            parts = remote_path[len(prefix) :].split("/")
        if len(parts) != 1:
            raise ValueError(
                f"WebDAV PROPFIND 返回了非直接子条目: {href!r}（目录 {parent!r}）"
            )
        name = WebDAVSync._safe_download_filename(parts[0])
        return remote_path, name

    @staticmethod
    def _propfind_content_length(response_element: ElementTree.Element) -> Optional[int]:
        """Read a declared DAV content length, rejecting malformed values."""
        raw_length = response_element.findtext(
            f".//{{{_WEBDAV_NAMESPACE}}}getcontentlength"
        )
        if raw_length is None or not raw_length.strip():
            return None
        try:
            value = int(raw_length.strip())
        except ValueError as exc:
            raise ValueError(f"WebDAV 返回了无效文件长度: {raw_length!r}") from exc
        if value < 0:
            raise ValueError(f"WebDAV 返回了负文件长度: {raw_length!r}")
        return value

    def _list_remote_directory(self, remote_dir: str) -> List[_WebDAVDirectoryEntry]:
        """List a directory with a bounded Depth-1 PROPFIND response.

        ``webdavclient3.pull`` recursively joins remote filenames to a local
        root.  This controlled listing keeps the remote-to-local mapping in
        this module and rejects a malicious response before anything is
        written below (or outside) the configured data directory.
        """
        normalized_dir = normalize_webdav_remote_path(remote_dir)
        response = None
        try:
            response = self._http.request(
                "PROPFIND",
                self._url(normalized_dir),
                headers={"Depth": "1"},
                timeout=DEFAULT_WEBDAV_REQUEST_TIMEOUT_SECONDS,
                allow_redirects=False,
                stream=True,
            )
            if response.status_code != 207:
                raise _WebDAVDirectoryError(normalized_dir, response.status_code)
            chunks: List[bytes] = []
            total_bytes = 0
            for chunk in response.iter_content(chunk_size=64 * 1024):
                if not chunk:
                    continue
                total_bytes += len(chunk)
                if total_bytes > MAX_WEBDAV_PROPFIND_RESPONSE_BYTES:
                    raise _WebDAVDirectoryError(
                        normalized_dir, 413,
                    )
                chunks.append(chunk)
            try:
                root = ElementTree.fromstring(b"".join(chunks))
            except ElementTree.ParseError as exc:
                raise RuntimeError("WebDAV PROPFIND 返回了无效 XML") from exc

            entries: List[_WebDAVDirectoryEntry] = []
            # A remote server may distinguish names that collide on a Windows
            # or case-insensitive/macOS filesystem.  Reject rather than let a
            # restore overwrite an earlier directory entry unpredictably.
            seen_local_names = set()
            self_entry_seen = False
            for response_element in root.findall(f"{{{_WEBDAV_NAMESPACE}}}response"):
                href = response_element.findtext(f"{{{_WEBDAV_NAMESPACE}}}href")
                remote_path = self._href_to_remote_path(href, normalized_dir)
                collection = response_element.find(
                    f".//{{{_WEBDAV_NAMESPACE}}}collection"
                ) is not None
                if remote_path == normalized_dir:
                    if self_entry_seen:
                        raise ValueError("WebDAV PROPFIND 返回了重复目录自身条目")
                    self_entry_seen = True
                    if not collection:
                        raise ValueError("WebDAV PROPFIND 目标不是目录")
                    continue

                child_path, name = self._remote_child_entry(normalized_dir, href)
                local_name_key = unicodedata.normalize("NFC", name).casefold()
                if local_name_key in seen_local_names:
                    raise ValueError(f"WebDAV PROPFIND 返回了重复目录项: {name!r}")
                seen_local_names.add(local_name_key)
                entries.append(
                    _WebDAVDirectoryEntry(
                        remote_path=child_path,
                        name=name,
                        is_collection=collection,
                        content_length=self._propfind_content_length(response_element),
                    )
                )
                if len(entries) > MAX_WEBDAV_DIRECTORY_ENTRIES:
                    raise _WebDAVDirectoryError(normalized_dir, 413)
            if not self_entry_seen:
                raise RuntimeError("WebDAV PROPFIND 响应缺少目标目录自身条目")
            return entries
        finally:
            if response is not None:
                response.close()

    @staticmethod
    def _safe_download_destination(local_dir: Path, child_name: str) -> Path:
        """Return a checked immediate child of ``local_dir`` for a remote item."""
        root = local_dir.resolve()
        candidate = root / WebDAVSync._safe_download_filename(child_name)
        if candidate.is_symlink():
            raise ValueError(f"WebDAV 本地恢复路径不能覆盖符号链接: {child_name!r}")
        destination = candidate.resolve()
        if destination.parent != root:
            raise ValueError(f"WebDAV 本地恢复路径越界: {child_name!r}")
        return destination

    def _download_remote_file_to_path(
        self,
        remote_file: str,
        destination: Path,
        *,
        maximum_bytes: int,
        declared_length: Optional[int] = None,
        response_headers: Optional[dict[str, str]] = None,
    ) -> int:
        """Download one known remote file through the bounded HTTP session.

        The WebDAV library's convenience downloader follows its own request
        policy and writes directly to the caller's pathname.  Direct streaming
        keeps redirects disabled and enforces a byte limit before an unfinished
        server response can consume an unbounded amount of local disk.
        """
        if maximum_bytes < 0:
            raise ValueError("WebDAV 下载大小限制不能为负数")
        if declared_length is not None and declared_length > maximum_bytes:
            raise RuntimeError(
                f"WebDAV 文件 {remote_file!r} 超过 {maximum_bytes} 字节下载限制"
            )

        response = None
        try:
            response = self._http.request(
                "GET",
                self._url(remote_file),
                headers={"Accept-Encoding": "identity"},
                timeout=DEFAULT_WEBDAV_REQUEST_TIMEOUT_SECONDS,
                allow_redirects=False,
                stream=True,
            )
            if response.status_code == 404:
                raise _WebDAVFileMissing(f"WebDAV 远程文件不存在: {remote_file!r}")
            if response.status_code != 200:
                raise RuntimeError(
                    f"WebDAV 文件下载失败 {remote_file!r}: HTTP {response.status_code}"
                )
            header_length = None
            raw_header_length = response.headers.get("Content-Length")
            if raw_header_length:
                try:
                    header_length = int(raw_header_length)
                except ValueError as exc:
                    raise RuntimeError(
                        f"WebDAV 文件 {remote_file!r} 返回了无效 Content-Length"
                    ) from exc
                if header_length < 0 or header_length > maximum_bytes:
                    raise RuntimeError(
                        f"WebDAV 文件 {remote_file!r} 超过 {maximum_bytes} 字节下载限制"
                    )
                if declared_length is not None and header_length != declared_length:
                    raise RuntimeError(
                        f"WebDAV 文件 {remote_file!r} 长度与 PROPFIND 声明不一致"
                    )

            total_bytes = 0
            with destination.open("wb") as handle:
                for chunk in response.iter_content(chunk_size=64 * 1024):
                    if not chunk:
                        continue
                    total_bytes += len(chunk)
                    if total_bytes > maximum_bytes:
                        raise RuntimeError(
                            f"WebDAV 文件 {remote_file!r} 下载后超过 {maximum_bytes} 字节限制"
                        )
                    handle.write(chunk)
            if (
                header_length is not None
                and response.headers.get("Content-Encoding", "identity").lower() == "identity"
                and total_bytes != header_length
            ):
                raise RuntimeError(f"WebDAV 文件 {remote_file!r} 长度与 Content-Length 声明不一致")
            if declared_length is not None and total_bytes != declared_length:
                raise RuntimeError(
                    f"WebDAV 文件 {remote_file!r} 长度与 PROPFIND 声明不一致"
                )
            if response_headers is not None:
                response_headers.update(response.headers)
            return total_bytes
        finally:
            if response is not None:
                response.close()

    def _download_remote_file_atomic(
        self,
        remote_file: str,
        local_file: Path,
        declared_length: Optional[int],
        remaining_total_bytes: int,
    ) -> int:
        """Download one listed file via a bounded temporary file and replace it."""
        if declared_length is not None and declared_length > MAX_WEBDAV_FILE_DOWNLOAD_BYTES:
            raise RuntimeError(
                f"WebDAV 文件 {remote_file!r} 超过单文件 {MAX_WEBDAV_FILE_DOWNLOAD_BYTES} 字节限制"
            )
        if declared_length is not None and declared_length > remaining_total_bytes:
            raise RuntimeError("WebDAV 下载内容超过本次总大小限制")

        local_file.parent.mkdir(parents=True, exist_ok=True)
        temporary_path = None
        try:
            with tempfile.NamedTemporaryFile(
                dir=local_file.parent,
                prefix=f".{local_file.name}.",
                suffix=".download",
                delete=False,
            ) as handle:
                temporary_path = Path(handle.name)
            size = self._download_remote_file_to_path(
                remote_file,
                temporary_path,
                maximum_bytes=min(MAX_WEBDAV_FILE_DOWNLOAD_BYTES, remaining_total_bytes),
                declared_length=declared_length,
            )
            os.replace(temporary_path, local_file)
            temporary_path = None
            return size
        finally:
            if temporary_path is not None:
                temporary_path.unlink(missing_ok=True)

    def _download_directory_safely(
        self,
        remote_dir: str,
        local_dir: Path,
        *,
        maximum_total_bytes: int = MAX_WEBDAV_TOTAL_DOWNLOAD_BYTES,
    ) -> int:
        """Recursively restore one approved remote directory without ``pull``.

        Every remote name is validated before a local path exists.  A failed
        restore leaves already-existing files intact; files that completed
        before a later failure are individually valid, atomically installed
        snapshots rather than partially streamed output.
        """
        local_dir.mkdir(parents=True, exist_ok=True)
        if local_dir.is_symlink():
            raise ValueError(f"WebDAV 本地恢复根目录不能是符号链接: {local_dir}")
        if maximum_total_bytes < 0:
            raise ValueError("WebDAV 下载总大小限制不能为负数")
        local_root = local_dir.resolve()
        pending = [(normalize_webdav_remote_path(remote_dir), local_root, 0)]
        downloaded_bytes = 0
        seen_remote_dirs = set()
        entry_count = 0

        while pending:
            current_remote, current_local, depth = pending.pop()
            if current_remote in seen_remote_dirs:
                raise RuntimeError(f"WebDAV 目录树包含循环: {current_remote!r}")
            seen_remote_dirs.add(current_remote)
            if depth > MAX_WEBDAV_DIRECTORY_DEPTH:
                raise RuntimeError(
                    f"WebDAV 目录深度超过 {MAX_WEBDAV_DIRECTORY_DEPTH} 层限制"
                )
            for entry in self._list_remote_directory(current_remote):
                entry_count += 1
                if entry_count > MAX_WEBDAV_DIRECTORY_ENTRIES:
                    raise RuntimeError(
                        f"WebDAV 目录树条目超过 {MAX_WEBDAV_DIRECTORY_ENTRIES} 项限制"
                    )
                local_path = self._safe_download_destination(current_local, entry.name)
                if entry.is_collection:
                    local_path.mkdir(parents=False, exist_ok=True)
                    pending.append((entry.remote_path, local_path, depth + 1))
                    continue
                downloaded_bytes += self._download_remote_file_atomic(
                    entry.remote_path,
                    local_path,
                    entry.content_length,
                    maximum_total_bytes - downloaded_bytes,
                )
        return downloaded_bytes

    def _check_remote(self, remote_path: str) -> bool:
        """Return false for a missing resource and propagate other probe failures."""
        try:
            response = self._http.request(
                "PROPFIND",
                self._url(remote_path),
                headers={"Depth": "0"},
                timeout=DEFAULT_WEBDAV_REQUEST_TIMEOUT_SECONDS,
                allow_redirects=False,
                stream=True,
            )
        except requests.RequestException as exc:
            raise RuntimeError(f"WebDAV PROPFIND 请求失败: {type(exc).__name__}") from exc
        try:
            if response.status_code == 404:
                return False
            if response.status_code != 207:
                raise RuntimeError(f"WebDAV PROPFIND 失败: HTTP {response.status_code}")
            return True
        finally:
            response.close()

    def test_connection(self) -> bool:
        """测试 WebDAV 连接是否正常，并验证对目标目录的访问权限。"""
        try:
            remote = self._remote("")
            # 使用 PROPFIND 检查目标目录是否存在（支持坚果云等不支持 HEAD 的服务器）
            if not self._check_remote(remote):
                # 如果不存在，尝试创建（以此验证凭据和写入权限）
                if not self._ensure_remote_dir(remote + "/"):
                    raise RuntimeError("无法创建或确认 WebDAV 远程目录")
            return True
        except Exception as e:
            logger.error(f"WebDAV 连接测试失败: {e}")
            return False

    def upload_configs(self) -> Dict[str, bool]:
        """
        上传配置文件到 WebDAV。

        上传: runtime/config.json（远端对象名保持 configs/config.json）
        不上传: .env（安全考虑）

        返回:
            Dict[str, bool]: 各文件上传结果
        """
        results = {}

        # The remote object name is intentionally stable so existing WebDAV
        # archives stay compatible. Locally, all writes now use runtime/;
        # this call copies an old v4.1 config once when an installation first
        # upgrades.
        from utils.config_io import ensure_runtime_config_path

        try:
            config_path = ensure_runtime_config_path(self._project_root)
        except RuntimeError as exc:
            logger.error("准备运行配置同步失败: %s", exc)
            config_path = None

        if config_path and config_path.is_file():
            try:
                remote_file = self._remote("configs/config.json")
                if not self._ensure_remote_dir(self._remote("configs") + "/"):
                    raise RuntimeError("无法创建 WebDAV 配置目录")
                self.client.upload_file(remote_file, str(config_path))
                results["configs/config.json"] = True
                logger.info("已上传 configs/config.json")
            except Exception as e:
                results["configs/config.json"] = False
                logger.error(f"上传 configs/config.json 失败: {e}")
        else:
            results["configs/config.json"] = False
            logger.warning("runtime/config.json 不存在，跳过")

        return results

    def upload_data(
        self,
        include_reports: bool = False,
        include_history: bool = True,
        include_keywords: bool = True,
        *,
        paths: Optional[_LocalStoragePaths] = None,
    ) -> Dict[str, bool]:
        """
        上传数据文件到 WebDAV。

        上传: 新 SQLite 历史、data/keywords/
        可选: data/reports/

        参数:
            include_reports: 是否包含报告文件

        返回:
            Dict[str, bool]: 各目录上传结果
        """
        results = {}
        paths = paths or self._local_storage_paths()

        # ``data/history`` contains only v3.2 JSON import input.  It is never
        # a runtime history authority after the SQLite migration, so WebDAV
        # must not keep uploading it or restore it onto a new installation.
        # The opt-in retained its old config key for compatibility, but now
        # means the authoritative SQLite history below.

        # 上传 keywords 目录
        keywords_dir = paths.data_dir / "keywords"
        if include_keywords and keywords_dir.exists() and any(keywords_dir.iterdir()):
            results["data/keywords/"] = self._upload_directory(
                keywords_dir, self._remote(_KEYWORDS_ARTIFACT), paths.data_dir
            )
        elif include_keywords:
            logger.info("data/keywords/ 为空或不存在，跳过")
            results["data/keywords/"] = True

        if include_history:
            results["data/daily_research/daily_research.db"] = (
                self._upload_daily_research_snapshot(paths.database)
            )

        # 可选：上传报告
        if include_reports:
            reports_dir = paths.reports_dir
            if reports_dir.exists() and any(reports_dir.iterdir()):
                results["data/reports/"] = self._upload_directory(
                    reports_dir, self._remote(_REPORTS_ARTIFACT), paths.data_dir
                )
            else:
                results["data/reports/"] = True

        return results

    def download_configs(self) -> Dict[str, bool]:
        """Read the legacy config path paired with upload_configs."""
        details = self._restore_selected([_CONFIG_ARTIFACT], legacy_backup=True)
        return {_CONFIG_ARTIFACT: details[_CONFIG_ARTIFACT]["status"] == "restored"}

    def download_data(
        self,
        include_reports: bool = False,
        include_history: bool = True,
        include_keywords: bool = True,
    ) -> Dict[str, bool]:
        """Read legacy data paths paired with upload_data."""
        selected = self._selected_artifacts(False, include_history, include_keywords, include_reports)
        details = self._restore_selected(selected, legacy_backup=True)
        return {name: result["status"] in {"restored", "missing"} for name, result in details.items()}

    @staticmethod
    def _selected_artifacts(
        include_configs: bool, include_history: bool, include_keywords: bool, include_reports: bool
    ) -> List[str]:
        return [
            name for name, selected in (
                (_CONFIG_ARTIFACT, include_configs),
                (_KEYWORDS_ARTIFACT, include_keywords),
                (_REPORTS_ARTIFACT, include_reports),
                (_DATABASE_ARTIFACT, include_history),
            )
            if selected
        ]

    @classmethod
    def _manifest_path_parts(cls, relative: str) -> tuple[str, ...]:
        parts = tuple(relative.split("/"))
        if (
            len(parts) > MAX_WEBDAV_DIRECTORY_DEPTH + 1
            or parts[0] == REPORT_STAGING_DIRECTORY
            or any(cls._safe_download_filename(part) != part for part in parts)
        ):
            raise ValueError("WebDAV 快照中包含不安全的文件路径")
        return parts

    @staticmethod
    def _snapshot_path_key(parts: tuple[str, ...]) -> tuple[str, ...]:
        return tuple(unicodedata.normalize("NFC", part).casefold() for part in parts)

    @classmethod
    def _parse_snapshot_manifest(cls, value: object) -> dict[str, list[_SnapshotFile]]:
        if not isinstance(value, dict) or type(value.get("version")) is not int or value["version"] != 1:
            raise ValueError("WebDAV 快照清单版本无法识别")
        artifacts = value.get("artifacts")
        if not isinstance(artifacts, dict) or artifacts.keys() - _BACKUP_ARTIFACTS:
            raise ValueError("WebDAV 快照清单中的备份项目无效")
        manifest = {}
        total_entries = 0
        sizes = {}
        for name, members in artifacts.items():
            if not isinstance(members, list) or (not name.endswith("/") and len(members) > 1):
                raise ValueError("WebDAV 快照清单中的单项备份无效")
            files = set()
            directories = {}
            entries = []
            total_entries += len(members)
            if total_entries > MAX_WEBDAV_DIRECTORY_ENTRIES:
                raise ValueError("WebDAV 快照条目数超过恢复限制")
            for item in members:
                if not isinstance(item, dict):
                    raise ValueError("WebDAV 快照文件记录无效")
                path, size, digest = item.get("path"), item.get("size"), item.get("sha256")
                if (
                    not isinstance(path, str)
                    or type(size) is not int or size < 0
                    or not isinstance(digest, str) or not _OBJECT_DIGEST.fullmatch(digest)
                ):
                    raise ValueError("WebDAV 快照文件路径、长度或校验值无效")
                if sizes.setdefault(digest, size) != size:
                    raise ValueError("WebDAV 快照中相同对象的文件长度不一致")
                if name.endswith("/"):
                    parts = cls._manifest_path_parts(path)
                    canonical = cls._snapshot_path_key(parts)
                    if canonical in files or canonical in directories or any(
                        canonical[:depth] in files for depth in range(1, len(parts))
                    ):
                        raise ValueError("WebDAV 快照文件路径冲突")
                    files.add(canonical)
                    for depth in range(1, len(parts)):
                        prefix = parts[:depth]
                        if directories.setdefault(canonical[:depth], prefix) != prefix:
                            raise ValueError("WebDAV 快照目录名称冲突")
                elif path:
                    raise ValueError("WebDAV 快照中单项备份的文件路径无效")
                entries.append(_SnapshotFile(path, size, digest))
            manifest[name] = entries
        return manifest

    def _read_snapshot_manifest(
        self, directory: Path,
    ) -> tuple[dict[str, list[_SnapshotFile]] | None, str | None]:
        staged = directory / "snapshot-manifest.json"
        headers: dict[str, str] = {}
        try:
            self._download_remote_file_to_path(
                self._remote(_SNAPSHOT_MANIFEST), staged, maximum_bytes=MAX_WEBDAV_MANIFEST_BYTES,
                response_headers=headers,
            )
        except _WebDAVFileMissing:
            return None, None
        etag = next((value for name, value in headers.items() if name.lower() == "etag"), "")
        return self._parse_snapshot_manifest(json.loads(staged.read_bytes())), (
            etag if _STRONG_ETAG.fullmatch(etag) else None
        )

    @staticmethod
    def _validate_snapshot_size(artifacts: dict[str, list[_SnapshotFile]]) -> None:
        total = 0
        for entries in artifacts.values():
            for item in entries:
                if item.size > MAX_WEBDAV_FILE_DOWNLOAD_BYTES:
                    raise _SnapshotTooLarge("WebDAV 快照超过单文件恢复限制")
                total += item.size
                if total > MAX_WEBDAV_TOTAL_DOWNLOAD_BYTES:
                    raise _SnapshotTooLarge("WebDAV 快照超过恢复总量限制")

    @staticmethod
    def _object_path(digest: str) -> str:
        return f"{_SNAPSHOT_ROOT}/files/{digest[0]}/{digest}"

    def _download_snapshot_artifact(
        self, name: str, entries: list[_SnapshotFile], destination: Path, remaining_bytes: int,
    ) -> int:
        is_directory = name.endswith("/")
        if is_directory:
            destination.mkdir()
        downloaded = 0
        for item in entries:
            local = destination
            if is_directory:
                local = destination.joinpath(*self._manifest_path_parts(item.path))
                local.parent.mkdir(parents=True, exist_ok=True)
            size = self._download_remote_file_to_path(
                self._remote(self._object_path(item.sha256)), local,
                maximum_bytes=min(MAX_WEBDAV_FILE_DOWNLOAD_BYTES, remaining_bytes - downloaded),
                declared_length=item.size,
            )
            with local.open("rb") as handle:
                if hashlib.file_digest(handle, "sha256").hexdigest() != item.sha256:
                    raise _SnapshotChecksumError(item.sha256)
            downloaded += size
        return downloaded

    def _snapshot_sources(
        self, selected: list[str], paths: _LocalStoragePaths, directory: Path,
        config: Path | None,
    ) -> dict[str, list[tuple[str, Path]]]:
        def on_walk_error(error):
            raise error

        database = None
        if _DATABASE_ARTIFACT in selected and paths.database.exists():
            if not paths.database.is_file():
                raise ValueError("SQLite 历史库路径不是文件")
            database = directory / "history.sqlite"
            self._write_sqlite_backup(paths.database, database)
        if _REPORTS_ARTIFACT in selected:
            # Publish reports committed in the SQLite snapshot before taking
            # the archive inventory. Later daily runs cannot add a reference
            # to a file that was absent from this backup's report inventory.
            recover_report_publications(paths.reports_dir, database or paths.database)

        index_file = paths.data_dir / "run" / ".webdav-archive-uploads.sqlite3"
        sources: dict[str, list[tuple[str, Path]]] = {}
        for name in selected:
            files = sources[name] = []
            if name == _CONFIG_ARTIFACT:
                if config is not None:
                    files.append(("", config))
            elif name == _DATABASE_ARTIFACT:
                if database is not None:
                    files.append(("", database))
            else:
                local = paths.reports_dir if name == _REPORTS_ARTIFACT else paths.data_dir / "keywords"
                if not local.exists():
                    continue
                if not local.is_dir():
                    raise ValueError(f"WebDAV 项目 {name} 的本地路径不是目录")
                for root, dirs, filenames in os.walk(local, onerror=on_walk_error):
                    folder = Path(root)
                    if folder == local and REPORT_STAGING_DIRECTORY in dirs:
                        dirs.remove(REPORT_STAGING_DIRECTORY)
                    for filename in sorted(filenames):
                        path = folder / filename
                        if path.parent == index_file.parent and path.name.startswith(index_file.name):
                            continue
                        if not path.is_symlink() and path.is_file():
                            relative = path.relative_to(local).as_posix()
                            self._manifest_path_parts(relative)
                            files.append((relative, path))
                files.sort()
        return sources

    def _snapshot_inventory(
        self, state_dir: Path, sources: dict[str, list[tuple[str, Path]]],
    ) -> tuple[dict[str, list[_SnapshotFile]], dict[str, tuple[Path, str]]]:
        index_path = state_dir / "run" / ".webdav-archive-uploads.sqlite3"
        index_path.parent.mkdir(parents=True, exist_ok=True)
        manifest: dict[str, list[_SnapshotFile]] = {}
        objects: dict[str, tuple[Path, str]] = {}
        with closing(sqlite3.connect(index_path, timeout=30)) as index:
            index.execute("""
                CREATE TABLE IF NOT EXISTS snapshot_file_hashes (
                    path TEXT PRIMARY KEY, signature TEXT NOT NULL, sha256 TEXT NOT NULL
                )
            """)
            cached = {
                path: (signature, digest) for path, signature, digest in index.execute(
                    "SELECT path, signature, sha256 FROM snapshot_file_hashes"
                )
            }
            updated = []
            for name, files in sources.items():
                members = manifest[name] = []
                for relative, path in files:
                    metadata = path.stat()
                    if metadata.st_size > MAX_WEBDAV_FILE_DOWNLOAD_BYTES:
                        raise _SnapshotTooLarge("WebDAV 快照超过单文件恢复限制")
                    signature = self._upload_file_signature(metadata)
                    previous = cached.get(str(path)) if name.endswith("/") else None
                    if previous and previous[0] == signature:
                        digest = previous[1]
                    else:
                        with path.open("rb") as handle:
                            digest = hashlib.file_digest(handle, "sha256").hexdigest()
                        if self._upload_file_signature(path.stat()) != signature:
                            raise RuntimeError("WebDAV 快照生成期间本地文件发生变化，请重试")
                        if name.endswith("/"):
                            updated.append((str(path), signature, digest))
                    objects[digest] = (path, signature)
                    members.append(_SnapshotFile(relative, metadata.st_size, digest))
            with index:
                index.executemany(
                    "INSERT OR REPLACE INTO snapshot_file_hashes(path, signature, sha256) VALUES (?, ?, ?)",
                    updated,
                )
        return manifest, objects

    @contextmanager
    def _snapshot_repair_index(self, data_dir: Path):
        index_path = data_dir / "run" / ".webdav-archive-uploads.sqlite3"
        index_path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(index_path, timeout=30)) as index, index:
            index.execute("""
                CREATE TABLE IF NOT EXISTS snapshot_objects_to_repair (
                    target TEXT NOT NULL, digest TEXT NOT NULL, PRIMARY KEY (target, digest)
                )
            """)
            index.execute("""
                CREATE TABLE IF NOT EXISTS snapshot_verifications (
                    target TEXT PRIMARY KEY, revision TEXT NOT NULL, verified_at REAL NOT NULL
                )
            """)
            yield index

    def _record_snapshot_checksum_failure(self, data_dir: Path, digest: str) -> None:
        try:
            with self._snapshot_repair_index(data_dir) as index:
                index.execute(
                    "INSERT OR IGNORE INTO snapshot_objects_to_repair(target, digest) VALUES (?, ?)",
                    (self._snapshot_target_key(), digest),
                )
        except (OSError, sqlite3.Error):
            logger.warning("无法保存 WebDAV 对象的重新上传标记")

    def _publish_snapshot_file(
        self, remote: str, local: Path, signature: str, *,
        overwrite: bool = True, destination_etag: str | None = None,
        destination_lock: str | None = None,
    ) -> None:
        # A failed PUT writes only the candidate. MOVE replaces a single DAV
        # resource after its complete contents are confirmed by the server.
        pending = remote.rpartition("/")[0] + f"/.upload-{uuid.uuid4().hex}.part"
        destination = self._url(remote)
        headers = {"Destination": destination, "Overwrite": "T" if overwrite else "F"}
        if destination_lock:
            headers["If"] = f"<{destination}> ({destination_lock})"
        elif destination_etag:
            # A tagged If condition applies to the destination, which is
            # the manifest the writer read and merged before publishing.
            headers["If"] = f"<{destination}> ([{destination_etag}])"
        try:
            self._put_archive_file(pending, local)
            if self._upload_file_signature(local.stat()) != signature:
                raise RuntimeError("WebDAV 上传期间本地文件发生变化，请重试")
            with closing(self._http.request(
                "MOVE", self._url(pending), headers=headers,
                timeout=DEFAULT_WEBDAV_REQUEST_TIMEOUT_SECONDS, allow_redirects=False, stream=True,
            )) as response:
                if response.status_code in {412, 423} and (destination_etag or destination_lock or not overwrite):
                    raise _SnapshotChanged("WebDAV 备份在上传期间由其他客户端更新，请重试")
                if response.status_code not in {201, 204}:
                    raise RuntimeError(f"WebDAV 快照提交失败: HTTP {response.status_code}")
        except Exception:
            try:
                with closing(self._http.request(
                    "DELETE", self._url(pending), timeout=DEFAULT_WEBDAV_REQUEST_TIMEOUT_SECONDS,
                    allow_redirects=False, stream=True,
                )):
                    pass
            except requests.RequestException:
                pass
            raise

    @contextmanager
    def _lock_snapshot_manifest(self, remote: str):
        """Protect manifest replacement on DAV servers that omit a strong ETag."""
        url = self._url(remote)
        body = (b'<lockinfo xmlns="DAV:"><lockscope><exclusive/></lockscope>'
                b'<locktype><write/></locktype></lockinfo>')
        options = {"timeout": DEFAULT_WEBDAV_REQUEST_TIMEOUT_SECONDS, "allow_redirects": False, "stream": True}
        with closing(self._http.request(
            "LOCK", url, data=body,
            headers={"Depth": "0", "Timeout": "Second-120", "Content-Type": "application/xml; charset=utf-8"},
            **options,
        )) as response:
            if response.status_code in {409, 423}:
                raise _SnapshotChanged("其他客户端正在更新 WebDAV 清单，请重试")
            if response.status_code not in {200, 201}:
                raise _SnapshotLockUnavailable("WebDAV 更新现有备份需要服务器支持强 ETag 或 LOCK")
            token = next((value for name, value in response.headers.items() if name.lower() == "lock-token"), "")
            if not re.fullmatch(r"<[\x21-\x3b\x3d\x3f-\x7e]+>", token):
                raise _SnapshotLockUnavailable("WebDAV 未返回有效的清单锁令牌")
        try:
            yield token
        finally:
            try:
                with closing(self._http.request("UNLOCK", url, headers={"Lock-Token": token}, **options)) as response:
                    if response.status_code != 204:
                        logger.warning("WebDAV 清单锁释放失败，等待锁到期")
            except requests.RequestException:
                logger.warning("WebDAV 清单锁释放失败，等待锁到期")

    def _upload_snapshot_objects(
        self, objects: dict[str, tuple[Path, str]], required: dict[str, int],
        repair: set[str],
    ) -> set[str]:
        groups: dict[str, list[tuple[str, str, int]]] = {}
        for digest, size in required.items():
            remote = self._remote(self._object_path(digest))
            parent = remote.rpartition("/")[0]
            groups.setdefault(parent, []).append((remote, digest, size))
        confirmed: set[str] = set()
        pending: list[tuple[str, str, Path, str]] = []
        for parent, files in groups.items():
            try:
                existing = {
                    entry.remote_path: entry.content_length
                    for entry in self._list_remote_directory(parent) if not entry.is_collection
                }
                confirmed.add(parent)
            except _WebDAVDirectoryError as error:
                if error.status in {405, 413, 501}:
                    existing = {remote: None for remote, *_ in files if self._check_remote(remote)}
                elif error.status == 404:
                    existing = {}
                else:
                    raise
            for remote, digest, size in files:
                if digest not in repair and remote in existing and existing[remote] in {None, size}:
                    continue
                if digest not in objects:
                    raise _SnapshotObjectUnavailable("WebDAV 快照的远程对象丢失或损坏，且本地没有副本")
                local, signature = objects[digest]
                pending.append((remote, digest, local, signature))

        for remote, _, local, signature in pending:
            parent = remote.rpartition("/")[0]
            if not self._ensure_remote_dir(parent, confirmed=confirmed):
                raise RuntimeError("无法创建 WebDAV 快照目录")
            self._publish_snapshot_file(remote, local, signature)
        return {digest for _, digest, _, _ in pending if digest in repair}

    def backup_mirror_target(self) -> str:
        return hashlib.sha256(f"{self._snapshot_target_key()}\0{self._username}".encode()).hexdigest()

    def publish_backup_archive(self, remote: str, local: Path) -> bool:
        """Publish a whole archive, returning False if the name is already used."""
        try:
            self._publish_snapshot_file(remote, local, self._upload_file_signature(local.stat()), overwrite=False)
        except _SnapshotChanged:
            return False
        return True

    def _upload_snapshot_artifacts(
        self, selected: list[str], *, automatic: bool = False,
    ) -> dict[str, bool]:
        if not selected:
            return {}
        from utils.config_io import ensure_runtime_config_path, runtime_config_path, settings_write_lock

        with ExitStack() as locks:
            directory = Path(locks.enter_context(tempfile.TemporaryDirectory(prefix="webdav-upload-")))
            config = None
            if _CONFIG_ARTIFACT in selected:
                config = directory / "config.json"
                config_path = runtime_config_path(self._project_root)
                settings_lock = settings_write_lock(config_path) if fcntl is not None else nullcontext()
                with settings_lock:
                    source = ensure_runtime_config_path(self._project_root)
                    if not source.is_file():
                        raise FileNotFoundError("runtime/config.json 不存在")
                    shutil.copyfile(source, config)
                paths = self._local_storage_paths(config_path=config)
            else:
                paths = self._local_storage_paths()
            if fcntl is not None:
                from utils.run_lock import database_restore_activity_gate

                locks.enter_context(database_restore_activity_gate(nonblocking=True, data_dir=paths.data_dir))
            sources = self._snapshot_sources(selected, paths, directory, config)
            current, objects = self._snapshot_inventory(paths.data_dir, sources)
            target = self._snapshot_target_key()
            verification_target = self.backup_mirror_target()
            with self._snapshot_repair_index(paths.data_dir) as index:
                repair = {
                    digest for digest, in index.execute(
                        "SELECT digest FROM snapshot_objects_to_repair WHERE target = ?", (target,)
                    )
                }
                verification = index.execute(
                    "SELECT revision, verified_at FROM snapshot_verifications WHERE target = ?", (verification_target,),
                ).fetchone() if automatic else None
            path = directory / "publish-manifest.json"
            for attempt in range(3):
                previous, etag = self._read_snapshot_manifest(directory)
                manifest = self._merge_snapshot_artifacts(previous or {}, current)
                self._validate_snapshot_size({name: manifest[name] for name in selected})
                document = {
                    "version": 1,
                    "artifacts": {name: [asdict(item) for item in files] for name, files in manifest.items()},
                }
                self._parse_snapshot_manifest(document)
                encoded = json.dumps(document, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
                if len(encoded) > MAX_WEBDAV_MANIFEST_BYTES:
                    raise ValueError("WebDAV 快照清单超过恢复限制")
                unchanged = previous == manifest
                revision = f"{etag or ''}:{hashlib.sha256(encoded).hexdigest()}"
                if (unchanged and not repair and verification is not None and verification[0] == revision
                        and 0 <= time.time() - verification[1] < _AUTOMATIC_VERIFY_INTERVAL):
                    break
                required = {item.sha256: item.size for files in manifest.values() for item in files}
                repaired = self._upload_snapshot_objects(objects, required, repair)
                if repaired:
                    with self._snapshot_repair_index(paths.data_dir) as index:
                        index.executemany(
                            "DELETE FROM snapshot_objects_to_repair WHERE target = ? AND digest = ?",
                            ((target, digest) for digest in repaired),
                        )
                    repair -= repaired
                if not self._ensure_remote_dir(self._remote(_SNAPSHOT_ROOT)):
                    raise RuntimeError("无法创建 WebDAV 快照目录")
                if unchanged:
                    if automatic:
                        with self._snapshot_repair_index(paths.data_dir) as index:
                            index.execute("""
                                INSERT INTO snapshot_verifications(target, revision, verified_at) VALUES (?, ?, ?)
                                ON CONFLICT(target) DO UPDATE SET revision = excluded.revision, verified_at = excluded.verified_at
                            """, (verification_target, revision, time.time()))
                    break
                path.write_bytes(encoded)
                try:
                    remote = self._remote(_SNAPSHOT_MANIFEST)
                    signature = self._upload_file_signature(path.stat())
                    if previous is not None and etag is None:
                        with self._lock_snapshot_manifest(remote) as token:
                            # Re-read after acquiring the lock. A writer may
                            # have published a new manifest during object upload.
                            locked_previous, _ = self._read_snapshot_manifest(directory)
                            if locked_previous != previous:
                                raise _SnapshotChanged("WebDAV 清单在等待锁时已更新，请重试")
                            self._publish_snapshot_file(remote, path, signature, destination_lock=token)
                    else:
                        self._publish_snapshot_file(
                            remote, path, signature, overwrite=previous is not None, destination_etag=etag,
                        )
                except _SnapshotChanged:
                    if attempt == 2:
                        raise
                else:
                    break
        return dict.fromkeys(selected, True)

    @classmethod
    def _merge_snapshot_artifacts(
        cls, previous: dict[str, list[_SnapshotFile]], current: dict[str, list[_SnapshotFile]],
    ) -> dict[str, list[_SnapshotFile]]:
        merged = {**previous, **current}
        for name, entries in current.items():
            if name not in previous:
                continue
            if name == _DATABASE_ARTIFACT and not entries:
                merged[name] = previous[name]
            elif name.endswith("/"):
                # Keep remote copies of locally removed archive files.
                files = set()
                directories = {}
                for item in entries:
                    parts = tuple(item.path.split("/"))
                    key = cls._snapshot_path_key(parts)
                    files.add(key)
                    for depth in range(1, len(parts)):
                        directories[key[:depth]] = parts[:depth]

                retained = []
                for item in previous[name]:
                    parts = tuple(item.path.split("/"))
                    key = cls._snapshot_path_key(parts)
                    if key in directories or any(key[:depth] in files for depth in range(1, len(parts) + 1)):
                        continue
                    # A directory renamed only by case still keeps old files
                    # under the current spelling of the shared prefix.
                    for depth in range(1, len(parts)):
                        prefix = directories.get(key[:depth])
                        if prefix is not None:
                            parts = prefix + parts[depth:]
                    retained.append(_SnapshotFile("/".join(parts), item.size, item.sha256))
                merged[name] = sorted(retained + entries, key=lambda item: item.path)
        return merged

    def _restore_selected(
        self, selected: List[str], *, current_paths: Optional[_LocalStoragePaths] = None,
        legacy_backup: bool = False,
    ) -> Dict[str, Dict[str, str]]:
        """Stage every selected artifact before replacing any local content."""
        from utils.config_io import runtime_config_path, settings_snapshot_lock, settings_write_lock

        details = {name: {"status": "not_applied"} for name in selected}
        if not selected:
            return details
        target_config = runtime_config_path(self._project_root)
        env_path = self._project_root / ".env"
        with settings_snapshot_lock(target_config, env_path=env_path):
            generation = self._restore_settings_generation(target_config, env_path)
            original_paths = current_paths or self._local_storage_paths()
            original_locations = original_paths.resolved()
        restore_locations = original_locations
        staged: Dict[str, Path] = {}

        with tempfile.TemporaryDirectory(prefix="webdav-restore-") as staging:
            directory = Path(staging)
            try:
                manifest, _ = (None, None) if legacy_backup else self._read_snapshot_manifest(directory)
                if manifest is not None:
                    self._validate_snapshot_size({name: manifest.get(name, []) for name in selected})
            except Exception as exc:
                return self._restore_failed(details, selected[0], exc)
            remaining_bytes = MAX_WEBDAV_TOTAL_DOWNLOAD_BYTES
            for name in selected:
                try:
                    remote = self._remote(name)
                    if manifest is None:
                        available = self._check_remote(remote)
                    else:
                        available = name in manifest and (name.endswith("/") or bool(manifest[name]))
                    if not available:
                        logger.info("WebDAV 远程项目不存在: %s", name)
                        details[name] = {"status": "missing"}
                        if name == _CONFIG_ARTIFACT:
                            return details
                        continue

                    local = directory / Path(name).name
                    if manifest is not None:
                        size = self._download_snapshot_artifact(name, manifest[name], local, remaining_bytes)
                    elif name.endswith("/"):
                        size = self._download_directory_safely(
                            remote, local, maximum_total_bytes=remaining_bytes
                        )
                        if name == _REPORTS_ARTIFACT:
                            reserved = local / REPORT_STAGING_DIRECTORY
                            if reserved.exists():
                                raise ValueError("报告备份包含保留的暂存目录")
                    else:
                        size = self._download_remote_file_to_path(
                            remote, local, maximum_bytes=min(MAX_WEBDAV_FILE_DOWNLOAD_BYTES, remaining_bytes)
                        )
                    remaining_bytes -= size
                    if name == _CONFIG_ARTIFACT:
                        restore_locations = self._local_storage_paths(config_path=local).resolved()
                    elif name == _DATABASE_ARTIFACT:
                        self._validate_sqlite_database(local)
                    staged[name] = local
                    logger.info("WebDAV 已下载并校验: %s (%s 字节)", name, size)
                except Exception as exc:
                    if isinstance(exc, _SnapshotChecksumError):
                        self._record_snapshot_checksum_failure(original_locations.data_dir, exc.digest)
                    return self._restore_failed(details, name, exc)

            if not staged:
                return details

            with settings_write_lock(target_config, env_path=env_path):
                try:
                    if self._restore_settings_generation(target_config, env_path) != generation:
                        raise RuntimeError("本地配置在下载期间发生变化，请重新恢复")
                    current = current_paths or self._local_storage_paths()
                    if current.resolved() != original_locations:
                        raise RuntimeError("本地存储位置在下载期间发生变化，请重新恢复")
                    paths = current
                    if _CONFIG_ARTIFACT in staged:
                        paths = self._local_storage_paths(config_path=staged[_CONFIG_ARTIFACT])
                        if paths.resolved() != restore_locations:
                            raise RuntimeError("恢复目标在下载期间发生变化，请重新恢复")
                except Exception as exc:
                    return self._restore_failed(details, next(iter(staged)), exc)

                # These gates are nonblocking. A worker that took its activity
                # gate before reading settings can finish after this request
                # releases the settings lock on refusal.
                with ExitStack() as locks:
                    for data_dir in sorted({original_locations.data_dir, restore_locations.data_dir}):
                        locks.enter_context(self._daily_research_restore_lock(data_dir))
                    return self._publish_restore(details, staged, paths, original_paths, target_config)

    def _restore_settings_generation(self, target_config: Path, env_path: Path):
        from utils.config_io import legacy_config_path

        runtime = self._config_stamp(target_config)
        legacy = self._config_stamp(legacy_config_path(self._project_root)) if runtime is None else None
        return runtime, legacy, self._config_stamp(env_path)

    @staticmethod
    def _config_stamp(path: Path) -> Optional[tuple[int, int, int, int, int]]:
        try:
            state = path.stat()
        except FileNotFoundError:
            return None
        return state.st_dev, state.st_ino, state.st_size, state.st_mtime_ns, state.st_ctime_ns

    @staticmethod
    def _restore_failed(
        details: Dict[str, Dict[str, str]], name: str, exc: Exception
    ) -> Dict[str, Dict[str, str]]:
        message = type(exc).__name__ if isinstance(exc, requests.RequestException) else str(exc)
        logger.error("WebDAV 恢复失败 (%s): %s", name, message)
        details[name] = {"status": "failed", "error": message}
        if isinstance(exc, _SnapshotTooLarge):
            details[name]["error_code"] = "backup_too_large"
        return details

    def _publish_restore(
        self, details: Dict[str, Dict[str, str]], staged: Dict[str, Path],
        paths: _LocalStoragePaths, original_paths: _LocalStoragePaths, target_config: Path,
    ) -> Dict[str, Dict[str, str]]:
        from utils.config_io import _atomic_write_text, rollback_settings_on_error
        from utils.run_lock import DATABASE_RESTORE_ACTIVITY_GATE

        targets = {
            _KEYWORDS_ARTIFACT: paths.data_dir / "keywords",
            _REPORTS_ARTIFACT: paths.reports_dir,
            _DATABASE_ARTIFACT: paths.database,
        }
        # Configuration is published once its new paths contain the restored data.
        with ExitStack() as cleanup:
            transaction = _RestoreTransaction(cleanup)
            transaction.destinations.update({
                target_config.resolve(),
                target_config.parent.resolve() / ".settings-write.lock",
                paths.data_dir.resolve() / "run" / DATABASE_RESTORE_ACTIVITY_GATE,
                original_paths.data_dir.resolve() / "run" / DATABASE_RESTORE_ACTIVITY_GATE,
            })
            try:
                for name, source in staged.items():
                    if name.endswith("/"):
                        self._merge_restored_directory(source, targets[name], transaction)
                    elif name == _DATABASE_ARTIFACT:
                        self._install_daily_research_snapshot(source, paths.database, transaction)

                if _CONFIG_ARTIFACT in staged:
                    name = _CONFIG_ARTIFACT
                    content = staged[name].read_text(encoding="utf-8")
                    with rollback_settings_on_error(target_config):
                        _atomic_write_text(target_config, content, mode=0o644, preserve_existing_mode=True)
            except Exception as exc:
                try:
                    transaction.rollback.close()
                except Exception as rollback_error:
                    # Retain recovery copies if their targets cannot be restored.
                    cleanup.pop_all()
                    logger.error("WebDAV 本地恢复回滚失败: %s", rollback_error)
                    exc = RuntimeError(f"{exc}；WebDAV 本地回滚未完成，请检查恢复日志")
                return self._restore_failed(details, name, exc)

        for name in staged:
            details[name] = {"status": "restored"}
        return details

    def _merge_restored_directory(
        self, source: Path, target: Path, transaction: _RestoreTransaction
    ) -> None:
        """Merge staged files while preserving unrelated local archives."""
        transaction.ensure_directory(target)
        for item in source.iterdir():
            destination = self._safe_download_destination(target, item.name)
            if item.is_dir():
                self._merge_restored_directory(item, destination, transaction)
            else:
                transaction.install(item, destination)

    def _snapshot_target_key(self) -> str:
        # Use the final DAV target so equivalent base path/remote root splits
        # share a lock, across manual overrides and scheduled uploads alike.
        target = urlsplit(self._base_url)
        port = target.port or (443 if target.scheme == "https" else 80)
        remote_path = "/".join(
            part for part in (normalize_webdav_remote_path(target.path), self.remote_root) if part
        )
        return hashlib.sha256(
            f"{target.scheme} {target.hostname} {port} /{remote_path}".encode()
        ).hexdigest()

    @contextmanager
    def _upload_target_lock(self):
        """Serialize snapshot creation and publication across local containers."""
        if fcntl is None:  # Native Windows cannot run the POSIX worker.
            yield
            return
        from utils.config_io import runtime_config_path

        lock_dir = runtime_config_path(self._project_root).parent / ".webdav-upload-locks"
        lock_dir.mkdir(parents=True, exist_ok=True)
        with (lock_dir / self._snapshot_target_key()).open("a+b") as handle:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
            yield

    def sync_all(
        self,
        direction: str = "upload",
        include_reports: bool = False,
        include_configs: bool = True,
        include_history: bool = True,
        include_keywords: bool = True,
        *,
        legacy_backup: bool = False,
        automatic: bool = False,
    ) -> Dict:
        """
        执行完整同步。

        参数:
            direction: "upload" 或 "download"
            include_reports: 是否包含报告
            include_configs: 是否同步 config.json
            include_history: 是否同步新的 SQLite 历史状态（兼容旧配置键名）
            include_keywords: 是否同步关键词数据

        返回:
            dict: 同步结果摘要
        """
        start = time.time()
        results = {}
        error_code = None

        if direction == "upload":
            selected = self._selected_artifacts(
                include_configs, include_history, include_keywords, include_reports
            )
            with self._upload_target_lock():
                try:
                    results = self._upload_snapshot_artifacts(selected, automatic=automatic)
                except Exception as exc:
                    error = type(exc).__name__ if isinstance(exc, requests.RequestException) else str(exc)
                    logger.error("WebDAV 快照未提交: %s", error)
                    results = dict.fromkeys(selected, False)
                    if isinstance(exc, (_SnapshotTooLarge, _SnapshotObjectUnavailable, _SnapshotLockUnavailable)):
                        error_code = exc.code
        elif direction == "download":
            selected = self._selected_artifacts(
                include_configs, include_history, include_keywords, include_reports
            )
            details = self._restore_selected(selected, legacy_backup=legacy_backup)
            results = {name: result["status"] == "restored" for name, result in details.items()}
        else:
            raise ValueError(f"不支持的 WebDAV 同步方向: {direction}")

        elapsed = time.time() - start
        success_count = sum(1 for v in results.values() if v)
        total_count = len(results)

        summary = {
            "direction": direction,
            "results": results,
            "success": success_count,
            "total": total_count,
            "elapsed_seconds": round(elapsed, 1),
            "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        }

        if direction == "download":
            summary["details"] = details
            if any(result.get("error_code") == "backup_too_large" for result in details.values()):
                error_code = "backup_too_large"
            summary["ok"] = all(
                result["status"] == "restored" or (
                    result["status"] == "missing" and name != _CONFIG_ARTIFACT
                )
                for name, result in details.items()
            )
        else:
            summary["ok"] = success_count == total_count
        if error_code:
            summary["error_code"] = error_code

        logger.info(
            f"WebDAV {direction} 完成: {success_count}/{total_count} 成功，"
            f"耗时 {elapsed:.1f}s"
        )
        return summary

    def _upload_daily_research_snapshot(self, database_path: Path) -> bool:
        """Upload a consistent SQLite backup instead of copying WAL files.

        The daily delivery ledger contains the canonical version de-duplication,
        analysis state and notification outbox.  Copying a live WAL database
        directly can produce an unusable restore, so SQLite's backup API writes
        a point-in-time standalone snapshot first.
        """
        if not database_path.exists():
            logger.info("SQLite 新历史数据库不存在，跳过 WebDAV 同步: %s", database_path)
            return True

        temporary_path = None
        source_conn = None
        snapshot_conn = None
        try:
            database_path.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(
                dir=database_path.parent,
                prefix=".daily_research.",
                suffix=".sqlite",
                delete=False,
            ) as handle:
                temporary_path = Path(handle.name)

            source_conn = sqlite3.connect(database_path)
            snapshot_conn = sqlite3.connect(temporary_path)
            source_conn.backup(snapshot_conn)
            snapshot_conn.close()
            snapshot_conn = None
            source_conn.close()
            source_conn = None

            remote_file = self._remote("data/daily_research/daily_research.db")
            if not self._ensure_remote_dir(self._remote("data/daily_research") + "/"):
                raise RuntimeError("无法创建 WebDAV SQLite 快照目录")
            self.client.upload_file(remote_file, str(temporary_path))
            logger.info("已上传一致性 SQLite 快照: data/daily_research/daily_research.db")
            return True
        except Exception as exc:
            logger.error("上传 daily_research SQLite 快照失败: %s", exc)
            return False
        finally:
            if snapshot_conn is not None:
                snapshot_conn.close()
            if source_conn is not None:
                source_conn.close()
            if temporary_path is not None:
                try:
                    temporary_path.unlink(missing_ok=True)
                except OSError:
                    logger.warning("无法清理 SQLite 快照临时文件: %s", temporary_path)

    @contextmanager
    def _daily_research_restore_lock(self, data_dir: Path):
        """Use the same restore gate as browser imports and every worker mode."""
        if fcntl is None:
            raise RuntimeError("当前平台无法安全检查任务锁，不能恢复 daily_research 数据库")
        from utils.run_lock import DatabaseRestoreBusyError, database_restore_activity_gate

        try:
            with database_restore_activity_gate(
                exclusive=True, nonblocking=True, data_dir=data_dir
            ):
                yield
        except DatabaseRestoreBusyError as exc:
            raise RuntimeError("有运行中的任务，不能恢复 daily_research 数据库") from exc

    @staticmethod
    def _validate_sqlite_database(database_path: Path) -> None:
        """Validate the daily ledger before accepting a downloaded snapshot."""
        from utils.backup import _validate_research_schema

        uri = f"{database_path.resolve().as_uri()}?mode=ro"
        conn = sqlite3.connect(uri, uri=True)
        try:
            result = conn.execute("PRAGMA quick_check").fetchone()
            if result is None or result[0] != "ok":
                detail = result[0] if result else "no quick_check result"
                raise RuntimeError(f"SQLite 完整性校验失败: {detail}")
            _validate_research_schema(conn)
        finally:
            conn.close()

    @staticmethod
    def _write_sqlite_backup(source_path: Path, target_path: Path) -> None:
        """Write a standalone SQLite snapshot atomically via the backup API."""
        target_path.parent.mkdir(parents=True, exist_ok=True)
        temporary_path = None
        source_conn = None
        snapshot_conn = None
        try:
            with tempfile.NamedTemporaryFile(
                dir=target_path.parent,
                prefix=f".{target_path.name}.",
                suffix=".tmp",
                delete=False,
            ) as handle:
                temporary_path = Path(handle.name)
            source_conn = sqlite3.connect(source_path)
            snapshot_conn = sqlite3.connect(temporary_path)
            source_conn.backup(snapshot_conn)
            snapshot_conn.close()
            snapshot_conn = None
            source_conn.close()
            source_conn = None
            os.replace(temporary_path, target_path)
            temporary_path = None
        finally:
            if snapshot_conn is not None:
                snapshot_conn.close()
            if source_conn is not None:
                source_conn.close()
            if temporary_path is not None:
                temporary_path.unlink(missing_ok=True)

    def _install_daily_research_snapshot(
        self, staged: Path, database: Path, transaction: _RestoreTransaction
    ) -> None:
        """Keep a consistent copy of the prior ledger and discard its old WAL."""
        database = database.parent.resolve() / database.name
        if database.is_symlink():
            raise ValueError("WebDAV SQLite 恢复目标不能是符号链接")
        if database.exists():
            backup = database.with_name(database.name + ".before_webdav_restore")
            previous = staged.with_suffix(".before_webdav_restore")
            self._write_sqlite_backup(database, previous)
            transaction.install(previous, backup)

        # Remove these before publishing the new main file so they cannot be
        # replayed against a different ledger. Rollback restores them as well.
        for suffix in ("-wal", "-shm"):
            transaction.remove(database.with_name(database.name + suffix))
        transaction.install(staged, database)

    def _ensure_remote_dir(
        self, remote_dir: str, *, confirmed: Optional[set[str]] = None
    ) -> bool:
        """Ensure a validated remote directory exists and confirm every level.

        The previous best-effort implementation swallowed all ``mkdir``
        failures, so ``test_connection`` could report success while no usable
        directory had been created.  A race where another client creates the
        same directory remains fine, provided a subsequent PROPFIND confirms
        it exists.
        """
        normalized = normalize_webdav_remote_path(remote_dir)
        known = confirmed if confirmed is not None else set()
        if not normalized:
            return self._check_remote("")
        if normalized in known:
            return True
        current = ""
        for part in normalized.split("/"):
            current = f"{current}/{part}" if current else part
            if current in known:
                continue
            if not self._check_remote(current):
                try:
                    self.client.mkdir(current + "/")
                except Exception as exc:
                    # A concurrent writer may have created the directory.
                    logger.debug("创建 WebDAV 远程目录时遇到错误 %s: %s", current, exc)
                if not self._check_remote(current):
                    logger.warning("WebDAV 远程目录创建后仍不可确认: %s", current)
                    return False
            known.add(current)
        return True

    @staticmethod
    def _upload_file_signature(stat: os.stat_result) -> str:
        return f"{stat.st_dev}:{stat.st_ino}:{stat.st_size}:{stat.st_mtime_ns}:{stat.st_ctime_ns}"

    def _put_archive_file(self, remote_file: str, local_file: Path) -> None:
        """Send one file and record success only after WebDAV confirms the write."""
        with local_file.open("rb") as handle:
            response = self._http.request(
                "PUT",
                self._url(remote_file),
                data=handle if os.fstat(handle.fileno()).st_size else b"",
                timeout=DEFAULT_WEBDAV_REQUEST_TIMEOUT_SECONDS,
                allow_redirects=False,
                stream=True,
            )
            with closing(response):
                if response.status_code not in {200, 201, 204}:
                    raise RuntimeError(f"WebDAV 文件上传失败 {remote_file!r}: HTTP {response.status_code}")

    def _upload_directory(self, local_dir: Path, remote_dir: str, data_dir: Path) -> bool:
        """Send new or changed files, keeping the remote archive and repairing missing copies."""
        try:
            remote_dir = normalize_webdav_remote_path(remote_dir)
            state_path = data_dir / "run" / ".webdav-archive-uploads.sqlite3"
            state_path.parent.mkdir(parents=True, exist_ok=True)
            archive = hashlib.sha256(
                "\0".join((self._base_url, self._username, remote_dir)).encode("utf-8")
            ).hexdigest()

            directories: dict[str, list[tuple[Path, str]]] = {}
            paths = set()
            for item in local_dir.rglob("*"):
                if item.relative_to(local_dir).parts[0] == REPORT_STAGING_DIRECTORY:
                    continue
                if item.parent == state_path.parent and item.name.startswith(state_path.name):
                    continue
                if item.is_file():
                    relative = item.relative_to(local_dir).as_posix()
                    remote = normalize_webdav_remote_path(f"{remote_dir}/{relative}")
                    if remote in paths:
                        raise ValueError("多个本地文件对应同一个 WebDAV 路径")
                    paths.add(remote)
                    parent = remote.rpartition("/")[0]
                    directories.setdefault(parent, []).append((item, remote))
            if not directories:
                return self._ensure_remote_dir(remote_dir)

            with closing(sqlite3.connect(state_path, timeout=30)) as index:
                index.execute("""
                    CREATE TABLE IF NOT EXISTS uploaded_files (
                        archive TEXT NOT NULL,
                        path TEXT NOT NULL,
                        signature TEXT NOT NULL,
                        PRIMARY KEY (archive, path)
                    )
                """)
                # Only one sync can update this index at a time. Recheck
                # successful uploads after waiting for another sync to finish.
                index.execute("BEGIN IMMEDIATE")
                try:
                    uploaded = dict(index.execute(
                        "SELECT path, signature FROM uploaded_files WHERE archive = ?", (archive,)
                    ))
                    count = self._upload_directory_files(index, archive, directories, uploaded)
                finally:
                    # Preserve confirmed PUTs when a later transfer in the
                    # same directory failed and will be retried.
                    index.commit()

            logger.info("WebDAV 目录 %s/ 已同步（上传 %s 个文件）", local_dir.name, count)
            return True
        except Exception as exc:
            error = type(exc).__name__ if isinstance(exc, requests.RequestException) else str(exc)
            logger.error("上传目录 %s/ 失败: %s", local_dir.name, error)
            return False

    def _upload_directory_files(
        self,
        index: sqlite3.Connection,
        archive: str,
        directories: dict[str, list[tuple[Path, str]]],
        uploaded: dict[str, str],
    ) -> int:
        confirmed: set[str] = set()
        count = 0
        for parent, files in directories.items():
            local_files = [(local, remote, local.stat()) for local, remote in files]
            unchanged = {
                remote for _, remote, stat in local_files
                if uploaded.get(remote) == self._upload_file_signature(stat)
            }
            remote_files: dict[str, Optional[int]] = {}
            if unchanged:
                try:
                    entries = self._list_remote_directory(parent)
                    remote_files = {
                        item.remote_path: item.content_length for item in entries if not item.is_collection
                    }
                    confirmed.add(parent)
                except _WebDAVDirectoryError as exc:
                    if exc.status in {405, 501}:
                        # Some providers can probe a file but cannot list collections.
                        remote_files = {remote: None for remote in unchanged if self._check_remote(remote)}
                    elif exc.status != 404:
                        raise

            if not self._ensure_remote_dir(parent, confirmed=confirmed):
                raise RuntimeError(f"无法创建 WebDAV 目标目录: {parent}")
            for local, remote, stat in local_files:
                signature = self._upload_file_signature(stat)
                if (
                    remote in unchanged and remote in remote_files
                    and remote_files[remote] in {None, stat.st_size}
                ):
                    continue
                if remote in uploaded:
                    # A failed replacement can leave an incomplete new remote file.
                    index.execute(
                        "DELETE FROM uploaded_files WHERE archive = ? AND path = ?", (archive, remote)
                    )
                self._put_archive_file(remote, local)
                if self._upload_file_signature(local.stat()) != signature:
                    raise RuntimeError(f"上传期间本地文件发生变化: {remote}")
                index.execute(
                    "INSERT OR REPLACE INTO uploaded_files(archive, path, signature) VALUES (?, ?, ?)",
                    (archive, remote, signature),
                )
                count += 1

        existing = {remote for files in directories.values() for _, remote in files}
        index.executemany(
            "DELETE FROM uploaded_files WHERE archive = ? AND path = ?",
            ((archive, remote) for remote in uploaded.keys() - existing),
        )
        return count


def create_sync_client(
    url: str = "",
    username: str = "",
    password: str = "",
    remote_path: str = "",
) -> Optional[WebDAVSync]:
    """
    创建 WebDAVSync 实例。

    优先使用传入的参数（用于 WebUI 面板直接传值），
    参数为空时回退到 config.settings。

    返回:
        WebDAVSync 实例，配置不完整时返回 None
    """
    try:
        from config import settings

        # 如果未传入参数，从 settings 读取
        if not url:
            url = getattr(settings, "WEBDAV_URL", "")
        if not username:
            username = getattr(settings, "WEBDAV_USERNAME", "")
        if not password:
            password = getattr(settings, "WEBDAV_PASSWORD", "")
        if not remote_path:
            remote_path = getattr(settings, "WEBDAV_REMOTE_PATH", "/arxiv-daily-researcher/")

        if not url or not username:
            logger.warning("WebDAV URL 或用户名未配置")
            return None

        # WebDAV is a backup service, not a reason to route unexpectedly
        # through a global proxy.  Keep its prior behavior only when the
        # notification/network scope has explicitly opted in; older settings
        # objects without ``get_proxy_dict`` safely retain no proxy.
        proxy_url = ""
        try:
            proxy_config = settings.get_proxy_dict("webdav")
        except (AttributeError, TypeError):
            proxy_config = None
        if proxy_config:
            proxy_url = proxy_config.get("https") or proxy_config.get("http") or ""

        no_proxy = str(getattr(settings, "PROXY_NO_PROXY", "") or "").strip()
        extra = {"no_proxy": no_proxy} if proxy_url and no_proxy else {}
        return WebDAVSync(
            url=url,
            username=username,
            password=password,
            remote_path=remote_path,
            proxy_url=proxy_url,
            **extra,
        )
    except Exception as e:
        logger.error(f"创建 WebDAV 客户端失败: {e}")
        return None


def sync_after_report(logger_instance=None) -> Optional[Dict[str, Any]]:
    """
    报告生成后的同步钩子。
    仅在 sync_mode 为 'after_report' 时执行。
    """
    try:
        from config import settings

        if not getattr(settings, "WEBDAV_ENABLED", False):
            return None

        sync_mode = getattr(settings, "WEBDAV_SYNC_MODE", "manual")
        if sync_mode != "after_report":
            return None

        return _sync_with_current_settings(logger_instance, reason="报告后")
    except Exception as e:
        if logger_instance:
            logger_instance.warning(f"[WebDAV] 报告后同步失败: {e}")
        else:
            logger.warning(f"[WebDAV] 报告后同步失败: {e}")
        raise


def _sync_with_current_settings(logger_instance=None, *, reason: str) -> Dict[str, Any]:
    """Upload the selected WebDAV scope and fail on a partial result.

    The WebDAV scheduler can use this path for both automatic upload modes.
    """
    from config import settings

    log = logger_instance or logger
    client = create_sync_client()
    if not client:
        raise RuntimeError("WebDAV 已启用但 URL、用户名或密码不完整")

    include_reports = getattr(settings, "WEBDAV_SYNC_REPORTS", False)
    include_configs = getattr(settings, "WEBDAV_SYNC_CONFIGS", True)
    include_history = getattr(settings, "WEBDAV_SYNC_HISTORY", True)
    include_keywords = getattr(settings, "WEBDAV_SYNC_KEYWORDS", True)
    log.info("[WebDAV] %s同步开始...", reason)
    result = client.sync_all(
        direction="upload",
        include_reports=include_reports,
        include_configs=include_configs,
        include_history=include_history,
        include_keywords=include_keywords,
        automatic=True,
    )
    failed = [path for path, succeeded in result["results"].items() if not succeeded]
    if failed:
        raise RuntimeError("WebDAV 同步不完整: " + ", ".join(failed))
    log.info(
        "[WebDAV] %s同步完成: %s/%s 成功，耗时 %ss",
        reason,
        result["success"],
        result["total"],
        result["elapsed_seconds"],
    )
    return result


def sync_scheduled(logger_instance=None) -> Optional[Dict[str, Any]]:
    """Run the configured scheduled upload without invoking paper processing."""
    from config import settings

    if not getattr(settings, "WEBDAV_ENABLED", False):
        return None
    if getattr(settings, "WEBDAV_SYNC_MODE", "manual") != "scheduled":
        return None
    return _sync_with_current_settings(logger_instance, reason="定时")


def after_report_sync_maintenance_entry(run_id: str) -> Optional[Dict[str, Any]]:
    """Build the durable task that must be committed with report delivery."""
    from config import settings

    if not getattr(settings, "WEBDAV_ENABLED", False):
        return None
    if getattr(settings, "WEBDAV_SYNC_MODE", "manual") != "after_report":
        return None
    return {
        "task_key": f"webdav_after_report:{run_id}",
        "payload": {"run_id": run_id, "task_type": "webdav_after_report"},
    }


def enqueue_after_report_sync(store, run_id: str) -> bool:
    """Compatibility helper for callers that are not in report finalization."""
    entry = after_report_sync_maintenance_entry(run_id)
    if entry is None:
        return False
    return store.enqueue_maintenance_task(entry["task_key"], entry["payload"])
