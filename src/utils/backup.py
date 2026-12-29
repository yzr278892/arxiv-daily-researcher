"""gzip-compressed SQLite backups with local rotation and WebDAV mirroring.

The daily-research database is the sole durable authority for the pending
queue, reader preferences and usage statistics. A backup takes a consistent
snapshot through SQLite's backup API (never a raw copy of a live WAL file)
and compresses it before any network transfer. Local copies can cap the
number of snapshots made today (zero keeps all of them), then compact each
earlier calendar day to its newest snapshot before applying the configured
age window (seven days by default; zero keeps the compacted daily history
forever).
The WebDAV mirror is
incremental: an archive is uploaded only when the database content actually
changed since the last upload, and remote copies are never deleted, so the
remote directory is a permanent archive of every content state.
"""

from __future__ import annotations

import errno
import gzip
import hashlib
import io
import json
import os
import re
import shutil
import sqlite3
import tempfile
import threading
import zipfile
import zlib
from contextlib import contextmanager, nullcontext
from datetime import date, datetime, timedelta
from pathlib import Path
from stat import S_ISREG
from typing import Any, BinaryIO, Dict, List, Optional

BACKUP_PREFIX = "daily_research_"
BACKUP_SUFFIX = ".db.gz"
LOCAL_BACKUP_RETENTION_DAYS = 7
MIN_LOCAL_BACKUP_RETENTION_DAYS = 0
LOCAL_BACKUP_SAME_DAY_MAX_COUNT = 0
MIN_LOCAL_BACKUP_SAME_DAY_MAX_COUNT = 0
MAX_BACKUP_UPLOAD_BYTES = 1024 * 1024 * 1024
_DB_SUFFIXES = (".db", ".sqlite", ".sqlite3")
_ARCHIVE_SUFFIXES = (".db.gz", ".sqlite.gz", ".sqlite3.gz", ".zip", ".gz", *_DB_SUFFIXES)
_GZIP_CHUNK_BYTES = 1024 * 1024
_HASH_CHUNK_BYTES = 1024 * 1024
_BACKUP_NAME_RE = re.compile(r"^daily_research_(\d{8}_\d{6})(?:_(\d+))?\.db\.gz$")
_INVALID_BASENAME_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f\x7f-\x9f\ud800-\udfff]')
_WINDOWS_DEVICE_NAMES = re.compile(r"CON|PRN|AUX|NUL|(?:COM|LPT)[1-9¹²³]", re.IGNORECASE)
_UPLOAD_STATE_FILENAME = "webdav_upload_state.json"
_MAX_RESTORED_DATABASE_BYTES = 4 * 1024 * 1024 * 1024

_backup_lock = threading.Lock()


class LocalBackupBusyError(RuntimeError):
    """A backup writer already owns the local backup directory lock."""


@contextmanager
def _backup_directory_lock(directory: Path):
    """Keep archive changes, rotation and upload state exclusive across processes.

    The lock file is a stable anchor, never a PID receipt to delete. Closing
    it releases the OS lock even when the owner exits unexpectedly. Native
    Windows uses its standard byte-range lock; Docker, Linux and macOS use
    flock against the same mounted backup directory.
    """
    with (directory / ".backup.lock").open("a+b") as handle:
        if os.name == "nt":  # pragma: no cover - native Windows only
            import msvcrt

            if handle.seek(0, os.SEEK_END) == 0:
                handle.write(b"\0")
                handle.flush()
            handle.seek(0)
            try:
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError as exc:
                if exc.errno not in {errno.EACCES, errno.EAGAIN}:
                    raise
                yield False
                return
            try:
                yield True
            finally:
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            try:
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                yield False
                return
            try:
                yield True
            finally:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def validate_local_backup_retention_days(value: Any) -> int:
    """Return a safe local-backup retention window in whole days.

    ``0`` explicitly disables age expiry; dated archives from earlier days
    still compact to one newest copy per day. Positive values are age windows
    in days; no artificial upper bound is imposed. WebDAV retention remains
    intentionally unlimited and is unaffected.
    """
    if (
        isinstance(value, bool)
        or not isinstance(value, int)
        or value < MIN_LOCAL_BACKUP_RETENTION_DAYS
    ):
        raise ValueError(
            "backup.local_retention_days 必须是 "
            f"大于或等于 {MIN_LOCAL_BACKUP_RETENTION_DAYS} 的整数（0 表示不按天数过期）"
        )
    return value


def validate_local_backup_same_day_max_count(value: Any) -> int:
    """Return a valid cap for snapshots created during the current day.

    ``0`` deliberately means unlimited, preserving the existing default
    behaviour. Positive values retain the newest N current-day snapshots.
    Earlier days are always compacted to one archive independently of this
    setting, and there is no artificial maximum for an operator-provided cap.
    """
    if (
        isinstance(value, bool)
        or not isinstance(value, int)
        or value < MIN_LOCAL_BACKUP_SAME_DAY_MAX_COUNT
    ):
        raise ValueError(
            "backup.same_day_max_count 必须是 "
            f"大于或等于 {MIN_LOCAL_BACKUP_SAME_DAY_MAX_COUNT} 的整数"
            "（0 表示保留当天全部备份）"
        )
    return value


def backups_directory(data_dir: Path) -> Path:
    """Return the backup directory under the given data directory."""
    return Path(data_dir) / "backups"


def database_path(data_dir: Path) -> Path:
    """Return the canonical daily-research database path."""
    return Path(data_dir) / "daily_research" / "daily_research.db"


def _backup_database_path(data_dir: Path, database: Optional[Path]) -> Path:
    """Resolve an explicit configured SQLite path or the legacy default."""
    return Path(database) if database is not None else database_path(data_dir)


def _archive_suffix(name: str) -> str:
    lower_name = name.lower()
    for suffix in _ARCHIVE_SUFFIXES:
        if lower_name.endswith(suffix):
            return name[-len(suffix):]
    return ""


def _validate_backup_basename(name: str) -> None:
    if (
        not isinstance(name, str)
        or not name
        or name != name.strip()
        or name.startswith(".")
        or name.endswith(".")
        or _INVALID_BASENAME_CHARS.search(name)
        or _WINDOWS_DEVICE_NAMES.fullmatch(name.split(".", 1)[0])
        or len(name.encode("utf-8")) > 255
    ):
        raise ValueError("备份文件名无效。")


def _archive_path(directory: Path, name: str) -> Path:
    _validate_backup_basename(name)
    if not _archive_suffix(name):
        raise ValueError("仅支持 .zip、.gz、.db、.sqlite 或 .sqlite3 备份文件。")
    return directory / name


def _regular_archive_stat(path: Path) -> os.stat_result:
    stat = path.lstat()
    if not S_ISREG(stat.st_mode):
        raise FileNotFoundError(path.name)
    return stat


def _archive_item(path: Path, stat: os.stat_result) -> Dict[str, Any]:
    return {
        "name": path.name,
        "path": str(path),
        "size_bytes": stat.st_size,
        "modified_at": datetime.fromtimestamp(stat.st_mtime).isoformat(timespec="seconds"),
    }


def list_local_backups(data_dir: Path) -> List[Dict[str, Any]]:
    """List local snapshots newest first, including manually named archives."""
    directory = backups_directory(data_dir)
    if not directory.is_dir():
        return []
    entries = []
    for item in directory.iterdir():
        try:
            _archive_path(directory, item.name)
            stat = _regular_archive_stat(item)
        except (OSError, ValueError):
            continue
        entries.append((stat.st_mtime_ns, item.name, _archive_item(item, stat)))
    entries.sort(reverse=True)
    return [entry for _, _, entry in entries]


def open_backup_archive(data_dir: Path, name: str) -> BinaryIO:
    """Pin the chosen regular file while its contents are downloaded or restored."""
    path = _archive_path(backups_directory(data_dir), name)
    expected = _regular_archive_stat(path)
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NONBLOCK", 0)
    fd = os.open(path, flags | getattr(os, "O_NOFOLLOW", 0))
    try:
        current = os.fstat(fd)
        if not S_ISREG(current.st_mode) or not os.path.samestat(expected, current):
            raise FileNotFoundError(path.name)
        return os.fdopen(fd, "rb")
    except BaseException:
        os.close(fd)
        raise


@contextmanager
def _local_archive_write(directory: Path):
    with _backup_directory_lock(directory) as acquired:
        if not acquired:
            raise LocalBackupBusyError("正在处理本地备份，请稍后重试。")
        yield


def _move_new_archive(source: Path, target: Path) -> None:
    """Publish a complete file under the backup directory's writer lock."""
    try:
        os.link(source, target, follow_symlinks=False)
    except OSError as exc:
        if exc.errno not in {errno.ENOSYS, errno.ENOTSUP, errno.EPERM}:
            raise
        # Some filesystems lack hard links. The directory lock still excludes
        # the Worker and other WebUI writers during the existence check and move.
        if os.path.lexists(target):
            raise FileExistsError(target.name) from None
        source.rename(target)
        return
    try:
        source.unlink()
    except OSError:
        target.unlink()
        raise


def rename_backup_archive(data_dir: Path, name: str, new_name: str) -> Dict[str, Any]:
    """Rename one local archive while preserving its format."""
    directory = backups_directory(data_dir)
    source = _archive_path(directory, name)
    _validate_backup_basename(new_name)
    suffix = _archive_suffix(name)
    new_suffix = _archive_suffix(new_name)
    if new_suffix and new_suffix.lower() != suffix.lower():
        raise ValueError("重命名时请保留原备份文件扩展名。")
    target = _archive_path(directory, new_name if new_suffix else new_name + suffix)
    with _local_archive_write(directory):
        stat = _regular_archive_stat(source)
        if source.name != target.name:
            _move_new_archive(source, target)
        return _archive_item(target, stat)


def delete_backup_archive(data_dir: Path, name: str) -> None:
    """Remove only the selected local archive."""
    directory = backups_directory(data_dir)
    path = _archive_path(directory, name)
    with _local_archive_write(directory):
        _regular_archive_stat(path)
        path.unlink()


def _create_consistent_snapshot(database: Path, target: Path) -> None:
    source_conn = sqlite3.connect(str(database))
    snapshot_conn = sqlite3.connect(str(target))
    try:
        source_conn.backup(snapshot_conn)
    finally:
        snapshot_conn.close()
        source_conn.close()


@contextmanager
def _backup_database_activity(data_dir: Path, *, exclusive: bool = False):
    if os.name == "nt":  # The Worker activity gate uses flock.
        yield
        return
    from utils.run_lock import DatabaseRestoreBusyError, database_restore_activity_gate

    try:
        with database_restore_activity_gate(exclusive=exclusive, nonblocking=True, data_dir=data_dir):
            yield
    except (BlockingIOError, DatabaseRestoreBusyError) as exc:
        if exclusive:
            raise
        raise LocalBackupBusyError("数据库正在恢复或维护，请稍后重试备份。") from exc


def _compress_file(source: Path, target: Path) -> None:
    with open(source, "rb") as raw, gzip.open(target, "wb", compresslevel=6) as packed:
        while True:
            chunk = raw.read(_GZIP_CHUNK_BYTES)
            if not chunk:
                break
            packed.write(chunk)


def _backup_timestamp(name: str) -> Optional[datetime]:
    """Return the creation timestamp encoded in a backup file name."""
    match = _BACKUP_NAME_RE.match(name)
    if not match:
        return None
    try:
        return datetime.strptime(match.group(1), "%Y%m%d_%H%M%S")
    except ValueError:
        return None


def _backup_order_key(name: str) -> Optional[tuple[datetime, int, str]]:
    """Return filename order for choosing the newest same-day snapshot."""
    match = _BACKUP_NAME_RE.match(name)
    stamp = _backup_timestamp(name)
    if match is None or stamp is None:
        return None
    # A suffixed file is created after the base name in the same second.
    sequence = int(match.group(2) or 1)
    return stamp, sequence, name


def _rotate_local(
    directory: Path,
    retention_days: int,
    same_day_max_count: int = LOCAL_BACKUP_SAME_DAY_MAX_COUNT,
    *,
    now: Optional[datetime] = None,
) -> List[str]:
    """Prune expired archives and compact local snapshots by calendar day.

    The current calendar day keeps every snapshot by default; when
    ``same_day_max_count`` is positive, it instead keeps only its newest N
    archives. For yesterday and earlier, only the most recent dated archive
    of each calendar day remains. The configured age window is applied first;
    ``retention_days=0`` disables only age expiry, not per-day compaction.
    Files without a parseable timestamp (and future-dated files) are left
    untouched rather than guessed at or deleted.
    """
    retention_days = validate_local_backup_retention_days(retention_days)
    same_day_max_count = validate_local_backup_same_day_max_count(
        same_day_max_count
    )
    rotation_now = now or datetime.now()
    cutoff = (
        rotation_now - timedelta(days=retention_days)
        if retention_days > 0
        else None
    )
    removed = []
    current_day_entries: List[tuple[tuple[datetime, int, str], Path]] = []
    prior_day_entries: Dict[date, List[tuple[tuple[datetime, int, str], Path]]] = {}

    for item in directory.iterdir():
        if not item.is_file() or not item.name.endswith(BACKUP_SUFFIX):
            continue
        stamp = _backup_timestamp(item.name)
        if stamp is None:
            continue
        if cutoff is not None and stamp < cutoff:
            try:
                os.remove(item)
                removed.append(item.name)
            except OSError:
                continue
            continue
        if stamp.date() == rotation_now.date():
            key = _backup_order_key(item.name)
            if key is not None:
                current_day_entries.append((key, item))
            continue
        if stamp.date() > rotation_now.date():
            continue
        key = _backup_order_key(item.name)
        if key is not None:
            prior_day_entries.setdefault(stamp.date(), []).append((key, item))

    if same_day_max_count > 0:
        current_day_entries.sort(key=lambda entry: entry[0], reverse=True)
        for _key, item in current_day_entries[same_day_max_count:]:
            try:
                os.remove(item)
                removed.append(item.name)
            except OSError:
                continue

    for entries in prior_day_entries.values():
        entries.sort(key=lambda entry: entry[0], reverse=True)
        for _key, item in entries[1:]:
            try:
                os.remove(item)
                removed.append(item.name)
            except OSError:
                continue

    removed.sort()
    return removed


def _file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as raw:
        while True:
            chunk = raw.read(_HASH_CHUNK_BYTES)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def _upload_state_path(directory: Path) -> Path:
    return directory / _UPLOAD_STATE_FILENAME


def _load_upload_state(directory: Path) -> Dict[str, str]:
    try:
        data = json.loads(_upload_state_path(directory).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _save_upload_state(directory: Path, state: Dict[str, str]) -> None:
    from utils.config_io import _atomic_write_text

    _atomic_write_text(_upload_state_path(directory), json.dumps(state, ensure_ascii=False, indent=2))


def _remote_backup_names(webdav_sync: Any, remote_dir: str) -> Optional[List[str]]:
    """Return remote backup names, or ``None`` when the directory cannot be read."""
    try:
        entries = webdav_sync.client.list(remote_dir)
    except Exception:
        return None
    names = []
    for entry in entries or []:
        if isinstance(entry, dict):
            name = str(entry.get("name") or "")
        else:
            name = str(entry or "")
        name = name.strip().strip("/").rsplit("/", 1)[-1]
        if name.startswith(BACKUP_PREFIX) and name.endswith(BACKUP_SUFFIX):
            names.append(name)
    return sorted(names, reverse=True)


def _upload_incremental_remote(
    webdav_sync: Any,
    local_path: Path,
    snapshot_hash: str,
    state_directory: Path,
    logger: Any = None,
) -> Dict[str, Any]:
    """Mirror one backup to WebDAV incrementally; best-effort.

    The upload is skipped when the remote already holds the last uploaded
    content hash. Remote files are retained permanently, and a reused local
    filename can be uploaded under another remote name.
    """
    result: Dict[str, Any] = {
        "uploaded": False,
        "remote_path": None,
        "skipped_reason": None,
    }
    remote_dir = webdav_sync._remote("data/backups")
    if not webdav_sync._ensure_remote_dir(remote_dir + "/"):
        raise RuntimeError("无法创建 WebDAV 备份目录")
    remote_names = _remote_backup_names(webdav_sync, remote_dir)
    target = webdav_sync.backup_mirror_target()
    state = _load_upload_state(state_directory)
    if state.get("target") != target:
        state = {}
    recorded_remote_name = state.get("remote_name")
    if (
        state.get("hash") == snapshot_hash
        and recorded_remote_name
        # A temporary list failure must not turn a healthy incremental backup
        # into a duplicate upload.  When listing succeeds, however, verify
        # that the last recorded remote archive still exists; otherwise a
        # manually deleted/lost WebDAV file must be repaired.
        and (remote_names is None or recorded_remote_name in remote_names)
    ):
        result["skipped_reason"] = "content_unchanged"
        result["remote_path"] = recorded_remote_name
        return result

    remote_name = local_path.name
    stamp, sequence = _BACKUP_NAME_RE.fullmatch(remote_name).groups()
    next_sequence = int(sequence or 1) + 1
    occupied = set(remote_names or ())
    if remote_names is None and isinstance(recorded_remote_name, str):
        occupied.add(recorded_remote_name)
    for _ in range(5):
        while remote_name in occupied:
            remote_name = f"{BACKUP_PREFIX}{stamp}_{next_sequence}{BACKUP_SUFFIX}"
            next_sequence += 1
        remote_file = f"{remote_dir}/{remote_name}"
        if webdav_sync.publish_backup_archive(remote_file, local_path):
            break
        occupied.add(remote_name)
    else:
        raise RuntimeError("多个备份同时上传，未找到可用的远端文件名，请重试")
    _save_upload_state(
        state_directory,
        {"hash": snapshot_hash, "remote_name": remote_name, "target": target},
    )
    result["uploaded"] = True
    result["remote_path"] = remote_file
    return result


def create_backup(
    data_dir: Path,
    *,
    database: Optional[Path] = None,
    retention_days: int = LOCAL_BACKUP_RETENTION_DAYS,
    same_day_max_count: int = LOCAL_BACKUP_SAME_DAY_MAX_COUNT,
    webdav_sync: Any = None,
    logger: Any = None,
) -> Dict[str, Any]:
    """Create one compressed backup and compact/rotate local copies.

    Pass a WebDAVSync for atomic remote publication or ``None`` for a local-only
    backup. An upload failure never
    discards the local snapshot. ``database`` lets installations that keep
    their SQLite file outside the conventional ``data_dir/daily_research``
    location snapshot the exact configured database while still storing local
    archives under ``data_dir/backups``. ``same_day_max_count`` caps only the
    current day's local snapshots; ``0`` retains all of them.
    """
    retention_days = validate_local_backup_retention_days(retention_days)
    same_day_max_count = validate_local_backup_same_day_max_count(
        same_day_max_count
    )
    if _backup_lock.locked():
        return {"created": False, "reason": "backup_already_running"}

    selected_database = _backup_database_path(data_dir, database)
    if not selected_database.exists():
        return {"created": False, "reason": "database_missing"}

    directory = backups_directory(data_dir)
    directory.mkdir(parents=True, exist_ok=True)
    with _backup_lock, _backup_directory_lock(directory) as acquired:
        if not acquired:
            return {"created": False, "reason": "backup_already_running"}
        created_at = datetime.now()
        stamp = created_at.strftime("%Y%m%d_%H%M%S")
        archive_path = directory / f"{BACKUP_PREFIX}{stamp}{BACKUP_SUFFIX}"
        sequence = 1
        while os.path.lexists(archive_path):
            sequence += 1
            archive_path = directory / (
                f"{BACKUP_PREFIX}{stamp}_{sequence}{BACKUP_SUFFIX}"
            )
        # Readers see only complete gzip files. A failed compression must not
        # leave a partial archive that looks like a usable recovery point.
        with tempfile.TemporaryDirectory(dir=directory, prefix=".backup_") as staging:
            snapshot_path = Path(staging) / "snapshot.sqlite"
            compressed_path = Path(staging) / "archive.db.gz"
            with _backup_database_activity(data_dir):
                if not selected_database.is_file():
                    return {"created": False, "reason": "database_missing"}
                _create_consistent_snapshot(selected_database, snapshot_path)
            snapshot_hash = _file_sha256(snapshot_path) if webdav_sync is not None else None
            _compress_file(snapshot_path, compressed_path)
            os.replace(compressed_path, archive_path)

        result: Dict[str, Any] = {
            "created": True,
            "path": str(archive_path),
            "name": archive_path.name,
            "size_bytes": archive_path.stat().st_size,
            "local_rotated": _rotate_local(
                directory,
                retention_days,
                same_day_max_count,
                now=created_at,
            ),
            "uploaded": False,
            "remote_path": None,
        }

        if snapshot_hash is not None:
            try:
                result.update(
                    _upload_incremental_remote(
                        webdav_sync,
                        archive_path,
                        snapshot_hash,
                        directory,
                        logger=logger,
                    )
                )
            except Exception as exc:
                result["upload_error"] = str(exc)
                if logger:
                    logger.warning("[Backup] WebDAV 上传失败（本地备份已保留）: %s", exc)
        return result


def run_scheduled_backup(logger: Any = None) -> Optional[Dict[str, Any]]:
    """Worker hook after a daily run; honours the ``backup`` config section.

    备份始终先压缩再上传；只要 WebDAV 已启用并配置了凭据就镜像上传
    （增量：内容未变化时跳过），本地按当天数量上限和旧日期每日最新副本
    后再按配置的保留天数轮转。
    """
    from config import settings

    if not getattr(settings, "BACKUP_ENABLED", False):
        return None

    webdav_sync = None
    if getattr(settings, "WEBDAV_ENABLED", False):
        from utils.webdav_sync import create_sync_client

        webdav_sync = create_sync_client()

    retention_days = validate_local_backup_retention_days(
        getattr(
            settings,
            "BACKUP_LOCAL_RETENTION_DAYS",
            LOCAL_BACKUP_RETENTION_DAYS,
        )
    )
    try:
        configured_same_day_max_count = getattr(
            settings, "BACKUP_LOCAL_SAME_DAY_MAX_COUNT"
        )
    except (AttributeError, KeyError):
        # Third-party integrations and old test doubles may not yet expose
        # the new setting; preserve the historical unlimited-current-day
        # behaviour until their configuration is refreshed.
        configured_same_day_max_count = LOCAL_BACKUP_SAME_DAY_MAX_COUNT
    same_day_max_count = validate_local_backup_same_day_max_count(
        configured_same_day_max_count
    )
    return create_backup(
        Path(settings.DATA_DIR),
        database=Path(settings.DAILY_RESEARCH_DB_PATH),
        retention_days=retention_days,
        same_day_max_count=same_day_max_count,
        webdav_sync=webdav_sync,
        logger=logger,
    )


# ─── 手动导入 / 导出（都是压缩包，自动识别内容）─────────────────────────────

_SQLITE_HEADER = b"SQLite format 3\x00"
# These columns and keys have existed since the first daily-research ledger.
# Do not require later migration tables: supported older backups gain those
# through DailyResearchStore after restore, while unrelated SQLite files must
# never replace the active ledger merely because quick_check succeeds.
_RESEARCH_SCHEMA = {
    "daily_runs": (
        {
            "run_id", "started_at", "completed_at", "status", "total_papers",
            "error", "report_paths_json",
        },
        ("run_id",),
    ),
    "daily_papers": (
        {
            "source", "paper_id", "first_seen_at", "last_seen_at", "run_id",
            "paper_json", "score_json", "abstract_cn", "analysis_json",
            "scored_at", "translated_at", "analyzed_at", "completed_at",
            "last_error",
        },
        ("source", "paper_id"),
    ),
}


def export_backup_zip_to_file(
    data_dir: Path, *, database: Optional[Path] = None
) -> tuple[Path, str]:
    """把当前数据库的一致性快照打包为临时 zip 文件，返回 (路径, 文件名)。

    数据库可达数百 MB；内存版导出会把整个压缩包再持有一份字节拷贝。
    面板改用流式响应发送该临时文件，结束后由调用方删除。
    """
    selected_database = _backup_database_path(data_dir, database)
    if not selected_database.exists():
        raise FileNotFoundError("数据库不存在，无法导出")

    zip_fd, zip_name = tempfile.mkstemp(suffix=".zip")
    os.close(zip_fd)
    zip_path = Path(zip_name)
    snapshot_path: Path | None = None
    try:
        snapshot_fd, snapshot_name = tempfile.mkstemp(suffix=".sqlite")
        os.close(snapshot_fd)
        snapshot_path = Path(snapshot_name)
        with _backup_database_activity(data_dir):
            if not selected_database.is_file():
                raise FileNotFoundError("数据库不存在，无法导出")
            _create_consistent_snapshot(selected_database, snapshot_path)
        with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as archive:
            archive.write(snapshot_path, arcname="daily_research.db")
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        return zip_path, f"daily_research_export_{stamp}.zip"
    except BaseException:
        zip_path.unlink(missing_ok=True)
        raise
    finally:
        if snapshot_path is not None:
            snapshot_path.unlink(missing_ok=True)


def export_backup_zip(
    data_dir: Path, *, database: Optional[Path] = None
) -> tuple[bytes, str]:
    """把当前数据库的一致性快照打包为 zip，返回 (压缩包字节, 文件名)。"""
    zip_path, filename = export_backup_zip_to_file(data_dir, database=database)
    try:
        return zip_path.read_bytes(), filename
    finally:
        zip_path.unlink(missing_ok=True)


def _copy_restored_database(source, destination) -> int:
    """Copy an extracted SQLite image without allowing decompression bombs."""
    total = 0
    while chunk := source.read(_GZIP_CHUNK_BYTES):
        total += len(chunk)
        if total > _MAX_RESTORED_DATABASE_BYTES:
            raise ValueError("解压后的数据库超过 4 GB 限制。")
        destination.write(chunk)
    return total


def _extract_database_to_path(data: bytes | Path | BinaryIO, filename: str, target: Path) -> str:
    """Stream the selected zip/gzip/raw SQLite member to a staging file."""
    if isinstance(data, Path):
        input_file = data.open("rb")
    elif isinstance(data, bytes):
        input_file = io.BytesIO(data)
    else:
        input_file = nullcontext(data)
    with input_file as source, target.open("wb") as destination:
        if zipfile.is_zipfile(source):
            with zipfile.ZipFile(source) as archive:
                members = [info for info in archive.infolist() if not info.is_dir()]
                candidates = [
                    info for info in members
                    if Path(info.filename).suffix.lower() in _DB_SUFFIXES
                ]
                preferred = [
                    info for info in candidates
                    if Path(info.filename).name.lower() == "daily_research.db"
                ]
                pool = preferred or candidates
                if not pool:
                    raise ValueError("压缩包里没有找到数据库文件（.db/.sqlite/.sqlite3）")
                if len(pool) != 1:
                    raise ValueError("压缩包包含多个候选数据库，请只保留要恢复的每日研究数据库。")
                member = pool[0]
                if member.file_size > _MAX_RESTORED_DATABASE_BYTES:
                    raise ValueError("解压后的数据库超过 4 GB 限制。")
                try:
                    with archive.open(member) as unpacked:
                        _copy_restored_database(unpacked, destination)
                except (NotImplementedError, RuntimeError) as exc:
                    raise ValueError("无法读取 ZIP 中的数据库文件。") from exc
                return member.filename

        source.seek(0)
        header = source.read(2)
        source.seek(0)
        if header == b"\x1f\x8b":
            with gzip.GzipFile(fileobj=source) as unpacked:
                _copy_restored_database(unpacked, destination)
        else:
            _copy_restored_database(source, destination)
    return filename


def _validate_research_schema(conn: sqlite3.Connection) -> None:
    """Recognize a compatible ledger before any active database is replaced."""
    tables = {
        row[0]
        for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' "
            "AND name IN ('daily_runs', 'daily_papers')"
        )
    }
    for table, (required_columns, primary_key) in _RESEARCH_SCHEMA.items():
        if table not in tables:
            raise ValueError(f"备份不是每日研究数据库，缺少数据表：{table}。")
        # The table names come exclusively from the fixed schema above.
        columns = conn.execute(f'PRAGMA table_info("{table}")').fetchall()
        missing = required_columns - {row[1] for row in columns}
        if missing:
            raise ValueError(
                f"备份中的每日研究数据库结构不完整：{table} 缺少 {', '.join(sorted(missing))}。"
            )
        actual_key = tuple(
            row[1] for row in sorted(columns, key=lambda row: row[5]) if row[5]
        )
        if actual_key != primary_key:
            raise ValueError(f"备份中的每日研究数据库结构不兼容：{table} 主键无效。")


def _verify_backup_image(
    data: bytes | Path | BinaryIO, filename: str, verify_path: Path,
) -> tuple[str, int]:
    try:
        source = _extract_database_to_path(data, filename, verify_path)
        size_bytes = verify_path.stat().st_size
        with verify_path.open("rb") as handle:
            if handle.read(16) != _SQLITE_HEADER:
                raise ValueError(f"导入内容不是有效的 SQLite 数据库（来源：{source}）")
        conn = sqlite3.connect(str(verify_path))
        try:
            row = conn.execute("PRAGMA quick_check").fetchone()
            if not row or str(row[0]).lower() != "ok":
                detail = row[0] if row else "unknown"
                raise ValueError(f"导入数据库完整性校验未通过：{detail}")
            _validate_research_schema(conn)
        finally:
            conn.close()
    except (zipfile.BadZipFile, gzip.BadGzipFile, EOFError, zlib.error, sqlite3.DatabaseError) as exc:
        raise ValueError(f"备份文件损坏或无法解压：{exc}") from exc
    return source, size_bytes


def import_backup_archive(data_dir: Path, upload: Path, filename: str) -> Dict[str, Any]:
    """Validate a staged upload and move it into the local backup list."""
    directory = backups_directory(data_dir)
    target = _archive_path(directory, filename)
    if not 0 < upload.stat().st_size <= MAX_BACKUP_UPLOAD_BYTES:
        raise ValueError("备份文件为空或超过 1 GB 限制。")
    directory.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=directory, prefix=".import.") as staging:
        verify_path = Path(staging) / "database.sqlite"
        _verify_backup_image(upload, filename, verify_path)
        # Upload staging normally shares the archive filesystem. Keep that
        # property if the configured data directory changed during the upload.
        if upload.stat().st_dev != directory.stat().st_dev:
            staged_upload = Path(staging) / "upload"
            staged_upload.touch(mode=0o600)
            shutil.copyfile(upload, staged_upload)
            upload = staged_upload
        with _local_archive_write(directory):
            _move_new_archive(upload, target)
            return _archive_item(target, target.stat())


def _archive_previous_database(data_dir: Path, database: Path) -> Path:
    directory = backups_directory(data_dir)
    directory.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    with tempfile.TemporaryDirectory(dir=directory, prefix=".pre-restore.") as staging:
        staging_dir = Path(staging)
        archive_name = f"pre_import_{stamp}_{staging_dir.name.removeprefix('.pre-restore.')}.db"
        snapshot = staging_dir / archive_name
        snapshot.touch(mode=0o600)
        _create_consistent_snapshot(database, snapshot)
        archived = directory / archive_name
        with _local_archive_write(directory):
            _move_new_archive(snapshot, archived)
        return archived


def _replace_database(verified: Path, database: Path, staging: Path) -> None:
    # Keep the old database usable if interrupted before the new image is
    # published. A checkpoint includes the committed contents of the old WAL.
    if database.is_file() and database.with_name(database.name + "-wal").exists():
        connection = sqlite3.connect(database, timeout=2)
        try:
            busy, _, _ = connection.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
            if busy:
                raise LocalBackupBusyError("数据库仍在使用，请稍后重试恢复。")
        finally:
            connection.close()

    moved = []
    try:
        for suffix in ("-wal", "-shm"):
            sidecar = database.with_name(database.name + suffix)
            previous = staging / ("previous" + suffix)
            try:
                os.replace(sidecar, previous)
            except FileNotFoundError:
                continue
            moved.append((previous, sidecar))
        os.replace(verified, database)
    except BaseException:
        for previous, sidecar in reversed(moved):
            os.replace(previous, sidecar)
        raise


def restore_backup_archive(
    data_dir: Path,
    data: bytes | Path | BinaryIO,
    filename: str = "import",
    *,
    database: Optional[Path] = None,
) -> Dict[str, Any]:
    """把导入的压缩包恢复为当前数据库。

    自动识别 zip（优先唯一 daily_research.db，否则要求唯一 SQLite 成员）、
    gzip（本地轮转备份格式）与原始 SQLite 文件。导入前校验完整性及应用
    数据表；原数据库先通过一致性快照存档（连同 WAL 中已提交的内容）。
    """
    selected_database = _backup_database_path(data_dir, database)
    selected_database.parent.mkdir(parents=True, exist_ok=True)
    with _backup_database_activity(data_dir, exclusive=True), tempfile.TemporaryDirectory(
        dir=selected_database.parent, prefix=".restore.", ignore_cleanup_errors=True,
    ) as directory:
        staging = Path(directory)
        verify_path = staging / "verified.sqlite"
        source, size_bytes = _verify_backup_image(data, filename, verify_path)
        archived = (
            _archive_previous_database(data_dir, selected_database)
            if selected_database.exists() else None
        )
        _replace_database(verify_path, selected_database, staging)

        return {
            "restored": True,
            "source_member": source,
            "size_bytes": size_bytes,
            "archived_previous": str(archived) if archived else None,
        }
