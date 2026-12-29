"""Apply Docker Worker log retention without opening or reading log contents."""

from __future__ import annotations

import argparse
import os
import stat
import sys
import time
from pathlib import Path


_TASK_LOG_PREFIXES = (
    "cron_", "startup_", "daily_", "trend_", "webdav_", "keyword_", "legacy_import_",
    "zotero_", "history_data_repair_", "history_omission_scan_", "history_url_repair_",
    "history_html_template_convert_", "history_maintenance_", "supplement_", "backfill_", "update_", "manual_",
    "notifications_",
)


def _open_file_ids() -> set[tuple[int, int]]:
    """Find files held open by the mapped user in the Worker's PID namespace."""
    uid = os.geteuid()
    opened = set()
    for process in Path("/proc").iterdir():
        if not process.name.isdecimal():
            continue
        try:
            if process.stat().st_uid != uid:
                continue
            descriptors = list((process / "fd").iterdir())
        except (FileNotFoundError, PermissionError):
            continue  # The process finished or is private to another security context.
        for descriptor in descriptors:
            try:
                info = descriptor.stat()
            except (FileNotFoundError, PermissionError):
                continue  # The descriptor closed or is inaccessible to this user.
            if stat.S_ISREG(info.st_mode):
                opened.add((info.st_dev, info.st_ino))
    return opened


def prune_task_logs(directory: Path, keep_days: int) -> int:
    """Remove expired, unopened task logs using the previous full-day cutoff."""
    if keep_days < 0:
        raise ValueError("LOG_KEEP_DAYS must be a nonnegative integer.")
    cutoff = time.time() - (keep_days + 1) * 86_400
    opened = _open_file_ids()
    removed = 0
    # File descriptors anchor the walk to the log tree and keep symlinked
    # directories and files out of the cleanup.
    for _, _, names, directory_fd in os.fwalk(directory):
        for name in names:
            if not name.endswith(".log") or not name.startswith(_TASK_LOG_PREFIXES):
                continue
            try:
                info = os.stat(name, dir_fd=directory_fd, follow_symlinks=False)
                if stat.S_ISREG(info.st_mode) and info.st_mtime <= cutoff and (
                    info.st_dev, info.st_ino
                ) not in opened:
                    os.unlink(name, dir_fd=directory_fd)
                    removed += 1
            except FileNotFoundError:
                continue  # Another retention pass already removed this file.
    return removed


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("keep_days", type=int)
    args = parser.parse_args()
    try:
        removed = prune_task_logs(args.directory, args.keep_days)
    except OSError as exc:
        print(f"Task log retention did not finish: {exc.strerror or type(exc).__name__}.", file=sys.stderr)
        return 1
    except ValueError as exc:
        parser.error(str(exc))
    if removed:
        print(f"Task log retention removed {removed} expired log file(s).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
