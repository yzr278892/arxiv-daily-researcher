"""Dispatch a due daily retry without loading the research pipeline on idle ticks."""

from __future__ import annotations

import logging
import os
import sqlite3
import sys
from pathlib import Path
from time import time

DAILY_DEFERRED_EXIT_CODE = 69
MAX_DAILY_RETRIES = 3
logger = logging.getLogger(__name__)


def daily_retry_deadline(source_retry_at: float, previous_retries: int) -> float:
    """Honor the source deadline and back off across whole scan attempts."""
    return max(source_retry_at, time() + 60 * 2 ** previous_retries)


def main() -> int:
    from config import settings
    from utils.daily_research_store import DailyResearchStore
    from utils.report_publication import REPORT_STAGING_DIRECTORY, recover_report_publications
    from utils.run_lock import DatabaseRestoreBusyError, database_restore_activity_gate, is_lock_held

    reports = Path(settings.REPORTS_DIR)
    if (reports / REPORT_STAGING_DIRECTORY).is_dir():
        try:
            with database_restore_activity_gate(nonblocking=True, data_dir=settings.DATA_DIR):
                recover_report_publications(reports, Path(settings.DAILY_RESEARCH_DB_PATH))
        except (BlockingIOError, DatabaseRestoreBusyError):
            pass  # A restore or Worker restart is active. The next tick will retry.
        except (OSError, ValueError, sqlite3.Error) as error:
            logger.warning("日报文件等待恢复发布：%s", error)

    pending = DailyResearchStore.peek_daily_retry(settings.DAILY_RESEARCH_DB_PATH)
    if pending is None or pending["retry_at"] > time():
        return 0
    if is_lock_held(settings.DATA_DIR / "run" / "daily_research.lock"):
        return 0
    entrypoint = Path(__file__).resolve().parents[2] / "main.py"
    os.execv(sys.executable, [sys.executable, str(entrypoint), "--retry-due"])


if __name__ == "__main__":
    raise SystemExit(main())
