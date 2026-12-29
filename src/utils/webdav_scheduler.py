"""Deliver scheduled and after-report WebDAV uploads from the one-minute cron tick."""

from __future__ import annotations

try:
    import fcntl
except ImportError:  # pragma: no cover - Windows native fallback
    fcntl = None
import json
import logging
import os
import sys
import tempfile
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any, Dict, Optional

if TYPE_CHECKING:
    from utils.daily_research_store import DailyResearchStore

logger = logging.getLogger(__name__)

_SCHEDULED_TASK_PREFIX = "webdav_scheduled:"
_AFTER_REPORT_TASK_PREFIX = "webdav_after_report:"
_SCHEDULER_GATE = ".webdav_scheduler.gate"
_SCHEDULER_CHECKPOINT = ".webdav_scheduler.json"
_SCHEDULER_DATABASE = ".webdav_scheduler.sqlite3"
_IMPORT_GATE_WAIT_SECONDS = 1


def _active_mode(settings: Any) -> Optional[str]:
    mode = getattr(settings, "WEBDAV_SYNC_MODE", "manual")
    if getattr(settings, "WEBDAV_ENABLED", False) and mode in {"after_report", "scheduled"}:
        return mode
    return None


def scheduled_task_key(now: datetime) -> str:
    """Return one idempotency key for a local calendar minute."""
    return f"{_SCHEDULED_TASK_PREFIX}{now.strftime('%Y%m%d%H%M')}"


def _scheduled_store(data_dir: Path, history: Path) -> "DailyResearchStore":
    """Keep scheduled receipts out of the research snapshot they produce."""
    from utils.daily_research_store import DailyResearchStore

    store = DailyResearchStore(Path(data_dir) / "run" / _SCHEDULER_DATABASE)
    history = Path(history)
    try:
        observed = history.stat()
    except FileNotFoundError:
        return store
    source = f"{history.resolve()}:{observed.st_dev}:{observed.st_ino}"
    if store.get_app_state("scheduled_webdav_migration") == source:
        return store
    with DailyResearchStore.read_only_connection(history) as old, store._connect() as new:
        if old.execute("SELECT 1 FROM sqlite_master WHERE name = 'maintenance_outbox' AND type = 'table'").fetchone():
            rows = old.execute(
                "SELECT task_key, payload_json, status, attempt_count, next_attempt_at, claimed_at, "
                "last_error, created_at, completed_at FROM maintenance_outbox WHERE task_key GLOB ?",
                (_SCHEDULED_TASK_PREFIX + "*",),
            )
            new.executemany(
                "INSERT INTO maintenance_outbox (task_key, payload_json, status, attempt_count, next_attempt_at, "
                "claimed_at, last_error, created_at, completed_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(task_key) DO NOTHING",
                rows,
            )
    store.set_app_state("scheduled_webdav_migration", source)
    return store


def _current_minute() -> datetime:
    return datetime.now().replace(second=0, microsecond=0)


@contextmanager
def _scheduler_slot(data_dir: Path, *, create: bool = True):
    """Allow one cron tick at a time, without adding another waiting process."""
    directory = Path(data_dir) / "run"
    if create:
        directory.mkdir(parents=True, exist_ok=True)
    elif not directory.exists():
        yield None
        return
    with (directory / _SCHEDULER_GATE).open("a+") as gate:
        if fcntl is not None:
            try:
                fcntl.flock(gate.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                yield None
                return
        try:
            yield directory / _SCHEDULER_CHECKPOINT
        finally:
            if fcntl is not None:
                fcntl.flock(gate.fileno(), fcntl.LOCK_UN)


def _write_checkpoint(path: Path, schedule: str, next_minute: datetime) -> None:
    """Persist only the clock position; SQLite remains the delivery authority."""
    handle, name = tempfile.mkstemp(prefix=f"{path.name}.", dir=path.parent)
    temporary = Path(name)
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as stream:
            json.dump(
                {"schedule": schedule, "next_minute": next_minute.isoformat()}, stream
            )
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
        if os.name != "nt":
            directory_handle = os.open(path.parent, os.O_RDONLY)
            try:
                os.fsync(directory_handle)
            finally:
                os.close(directory_handle)
    finally:
        temporary.unlink(missing_ok=True)


def _next_unchecked_minute(path: Path, schedule: str, now: datetime) -> datetime:
    if not path.exists():
        return now
    checkpoint = json.loads(path.read_text(encoding="utf-8"))
    if checkpoint["schedule"] != schedule:
        # A changed plan starts now, rather than replaying the previous plan.
        return now
    next_minute = datetime.fromisoformat(checkpoint["next_minute"])
    if next_minute.tzinfo is not None or next_minute.second or next_minute.microsecond:
        raise ValueError("WebDAV 调度检查点不是本地日历分钟")
    # A backwards clock adjustment must not suppress all later cron ticks.
    return min(next_minute, now + timedelta(minutes=1))


def _enqueue_scheduled_minute(store, schedule: str, current: datetime, log) -> bool:
    queued = store.enqueue_maintenance_task(
        scheduled_task_key(current),
        {
            "task_type": "webdav_scheduled",
            "schedule": schedule,
            "scheduled_for": current.isoformat(),
        },
    )
    if queued:
        log.info("[WebDAV] 已排入定时同步: %s", scheduled_task_key(current))
    return queued


def _enqueue_unchecked_minutes(store, path, schedule, start, until, log) -> None:
    from utils.webdav_sync import latest_cron_schedule_match

    # Every missed minute represents the same request for the current archive.
    # Commit the latest matching minute before advancing the durable clock.
    latest = latest_cron_schedule_match(schedule, start, until)
    if latest is not None:
        _enqueue_scheduled_minute(store, schedule, latest, log)
    _write_checkpoint(path, schedule, until + timedelta(minutes=1))


def _retry_delay_seconds(attempt_count: int, settings: Any) -> int:
    """Bound exponential retry delay using the existing global retry settings."""
    max_attempts = max(1, int(getattr(settings, "RETRY_MAX_ATTEMPTS", 3)))
    min_wait = max(1, int(getattr(settings, "RETRY_MIN_WAIT", 2)))
    max_wait = max(min_wait, int(getattr(settings, "RETRY_MAX_WAIT", 30)))
    retry_exponent = min(max(0, attempt_count - 1), max_attempts - 1)
    return min(min_wait * (2**retry_exponent), max_wait)


def _deliver_due_syncs(
    store: "DailyResearchStore",
    mode: str,
    *,
    log: logging.Logger,
    settings: Any,
    sync_callable=None,
    limit: int = 100,
) -> Dict[str, int]:
    """One whole-archive upload covers all receipts claimed for the current mode."""
    from utils.webdav_sync import sync_after_report, sync_scheduled

    summary = {"claimed": 0, "completed": 0, "deferred": 0}
    if _active_mode(settings) != mode:
        return summary

    prefix, deliver = (
        (_SCHEDULED_TASK_PREFIX, sync_scheduled) if mode == "scheduled"
        else (_AFTER_REPORT_TASK_PREFIX, sync_after_report)
    )
    rows = store.claim_due_maintenance_tasks(prefix=prefix, limit=limit)
    summary["claimed"] = len(rows)
    if not rows:
        return summary

    started = datetime.now().isoformat()
    try:
        if (sync_callable or deliver)(log) is None:
            raise RuntimeError("WebDAV 自动同步当前未启用")
    except Exception as exc:
        for row in rows:
            retry_after = _retry_delay_seconds(int(row["attempt_count"]), settings)
            store.reschedule_maintenance_task(row["task_key"], str(exc), retry_after)
        log.error("[WebDAV] 自动同步失败，已保留 %s 条待补发任务: %s", len(rows), exc)
        summary["deferred"] = len(rows)
    else:
        summary["completed"] = store.complete_maintenance_tasks(
            [row["task_key"] for row in rows],
            covered_pending=(prefix, started) if mode == "scheduled" else None,
        )
    return summary


def deliver_pending_after_report_syncs(
    store: "DailyResearchStore", logger_instance=None, limit: int = 100
) -> Dict[str, int]:
    """Deliver due post-report receipts independently of the report pipeline."""
    from config import settings

    return _deliver_due_syncs(
        store, "after_report", log=logger_instance or logger, settings=settings, limit=limit,
    )


def run_scheduled_webdav_sync(
    now: Optional[datetime] = None,
    *,
    store: Optional["DailyResearchStore"] = None,
    log: Optional[logging.Logger] = None,
    settings_override: Any = None,
    sync_callable=None,
) -> Dict[str, Any]:
    """Queue any matching minute and attempt all due scheduled WebDAV uploads.

    A failed transfer is persisted and retried on every subsequent one-minute
    invocation.  A successfully delivered minute is immutable, so a Docker
    restart or cron's duplicate minute invocation cannot upload it twice.
    """
    from utils.webdav_sync import (
        cron_schedule_matches,
        validate_cron_schedule,
    )

    if settings_override is None:
        from config import settings as configured_settings

        active_settings = configured_settings
    else:
        active_settings = settings_override
    active_log = log or logger
    current = (now or datetime.now()).replace(second=0, microsecond=0)
    summary: Dict[str, Any] = {
        "enabled": False,
        "matched": False,
        "queued": False,
        "claimed": 0,
        "completed": 0,
        "deferred": 0,
    }

    if _active_mode(active_settings) != "scheduled":
        return summary
    summary["enabled"] = True

    schedule = validate_cron_schedule(getattr(active_settings, "WEBDAV_CRON_SCHEDULE", ""))
    summary["matched"] = cron_schedule_matches(schedule, current)
    active_store = store or _scheduled_store(active_settings.DATA_DIR, active_settings.DAILY_RESEARCH_DB_PATH)

    if summary["matched"]:
        summary["queued"] = _enqueue_scheduled_minute(
            active_store, schedule, current, active_log
        )

    delivery = _deliver_due_syncs(
        active_store, "scheduled",
        log=active_log,
        settings=active_settings,
        sync_callable=sync_callable,
    )
    summary.update(delivery)
    return summary


def main(*, after_report_only: bool = False) -> int:
    """Run one cron tick; return nonzero only for invalid settings/bugs."""
    try:
        from config import settings as configured_settings

        mode = _active_mode(configured_settings)
        if after_report_only and mode != "after_report":
            return 0
        data_dir = Path(configured_settings.DATA_DIR)
        from utils.daily_research_store import DailyResearchStore
        from utils.run_lock import (
            DatabaseRestoreBusyError,
            RunLockWaitTimeout,
            database_restore_activity_gate,
            legacy_import_activity_gate,
        )
        from utils.webdav_sync import validate_cron_schedule

        with _scheduler_slot(data_dir, create=mode is not None) as path:
            if path is None:
                return 0
            schedule = None
            start = _current_minute()
            if mode == "scheduled":
                schedule = validate_cron_schedule(configured_settings.WEBDAV_CRON_SCHEDULE)
                start = _next_unchecked_minute(path, schedule, start)
                _write_checkpoint(path, schedule, start)
            else:
                path.unlink(missing_ok=True)
                if mode is None or not Path(configured_settings.DAILY_RESEARCH_DB_PATH).is_file():
                    return 0

            try:
                # A busy restore or import defers the durable tasks to a later tick.
                with database_restore_activity_gate(nonblocking=True, data_dir=data_dir):
                    with legacy_import_activity_gate(wait_timeout_seconds=_IMPORT_GATE_WAIT_SECONDS):
                        configured_settings.load_from_search_config()
                        if Path(configured_settings.DATA_DIR) != data_dir:
                            return 0
                        mode = _active_mode(configured_settings)
                        if after_report_only and mode != "after_report":
                            return 0
                        if mode != "scheduled":
                            path.unlink(missing_ok=True)
                            if mode is None or not Path(configured_settings.DAILY_RESEARCH_DB_PATH).is_file():
                                return 0
                        store = None
                        try:
                            if mode == "scheduled":
                                store = _scheduled_store(data_dir, configured_settings.DAILY_RESEARCH_DB_PATH)
                                current_schedule = validate_cron_schedule(configured_settings.WEBDAV_CRON_SCHEDULE)
                                until = _current_minute()
                                if current_schedule != schedule:
                                    start = until
                                _enqueue_unchecked_minutes(store, path, current_schedule, start, until, logger)
                            else:
                                store = DailyResearchStore(configured_settings.DAILY_RESEARCH_DB_PATH)
                            summary = _deliver_due_syncs(store, mode, log=logger, settings=configured_settings)
                        finally:
                            if store is not None:
                                store.close()
            except (DatabaseRestoreBusyError, RunLockWaitTimeout, BlockingIOError):
                logger.info("[WebDAV] 历史导入或数据库恢复运行中，自动同步已延后")
                return 0
    except Exception as exc:
        logger.error("[WebDAV] 自动同步调度失败: %s", exc)
        return 1

    if summary["claimed"]:
        logger.info(
            "[WebDAV] 自动同步调度完成: 完成 %s，待补发 %s",
            summary["completed"],
            summary["deferred"],
        )
    return 0


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--after-report-only", action="store_true")
    sys.exit(main(after_report_only=parser.parse_args().after_report_only))
