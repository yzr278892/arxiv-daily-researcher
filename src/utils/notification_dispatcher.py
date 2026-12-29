"""Deliver due notification outbox rows without starting a research run."""

from __future__ import annotations

from contextlib import closing

import logging
from pathlib import Path

from config import settings
from notifications import NotifierAgent
from utils.daily_research_store import DailyResearchStore
from utils.run_lock import database_restore_activity_gate

logger = logging.getLogger(__name__)


def dispatch_due_notifications() -> dict[str, int | str]:
    if not settings.ENABLE_NOTIFICATIONS:
        return {"skipped": "disabled"}
    database_path = Path(settings.DAILY_RESEARCH_DB_PATH)
    if not database_path.is_file():
        return {"skipped": "no_database"}

    # A shared activity lock lets this short sender coexist with research while
    # preventing an atomic database restore from replacing SQLite underneath it.
    with database_restore_activity_gate(), closing(DailyResearchStore(database_path)) as store:
        notifier = NotifierAgent()
        if not notifier.notifiers_by_channel:
            return {"skipped": "no_channels"}
        daily = notifier.deliver_pending_run_results(store)
        workflow = notifier.deliver_pending_workflow_results(store)

    combined: dict[str, int] = {key: 0 for key in ("claimed", "sent", "deferred", "failed")}
    for summary in (daily, workflow):
        for key in combined:
            combined[key] += int(summary.get(key, 0) or 0)
    if combined["claimed"]:
        logger.info(
            "独立通知补发：领取 %s，发送 %s，延后 %s，永久失败 %s",
            combined["claimed"], combined["sent"], combined["deferred"], combined["failed"],
        )
    return combined


def main() -> int:
    try:
        dispatch_due_notifications()
    except Exception:
        logger.exception("独立通知补发失败，下个周期重试")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
