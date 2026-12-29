"""The independent notification clock only delivers due outbox rows."""

from contextlib import nullcontext
from unittest.mock import MagicMock, patch

from utils import notification_dispatcher


def test_dispatcher_combines_daily_and_workflow_results_under_activity_gate(tmp_path):
    database = tmp_path / "daily.db"
    database.touch()
    store = MagicMock()
    notifier = MagicMock()
    notifier.notifiers_by_channel = {"email": object()}
    notifier.deliver_pending_run_results.return_value = {
        "claimed": 2, "sent": 1, "deferred": 1, "failed": 0,
    }
    notifier.deliver_pending_workflow_results.return_value = {
        "claimed": 1, "sent": 0, "deferred": 0, "failed": 1,
    }
    gate = nullcontext()
    settings = MagicMock(ENABLE_NOTIFICATIONS=True, DAILY_RESEARCH_DB_PATH=str(database))

    with patch.object(notification_dispatcher, "settings", settings), patch.object(
        notification_dispatcher, "database_restore_activity_gate", return_value=gate
    ) as activity_gate, patch.object(
        notification_dispatcher, "DailyResearchStore", return_value=store
    ) as store_type, patch.object(
        notification_dispatcher, "NotifierAgent", return_value=notifier
    ) as notifier_type:
        result = notification_dispatcher.dispatch_due_notifications()

    assert result == {"claimed": 3, "sent": 1, "deferred": 1, "failed": 1}
    activity_gate.assert_called_once_with()
    store_type.assert_called_once_with(database)
    notifier_type.assert_called_once_with()
    store.claim_due_notifications.assert_not_called()
    notifier.deliver_pending_run_results.assert_called_once_with(store)
    notifier.deliver_pending_workflow_results.assert_called_once_with(store)


def test_disabled_notifications_do_not_open_store_or_build_sender(tmp_path):
    database = tmp_path / "daily.db"
    database.touch()
    settings = MagicMock(ENABLE_NOTIFICATIONS=False, DAILY_RESEARCH_DB_PATH=str(database))

    with patch.object(notification_dispatcher, "settings", settings), patch.object(
        notification_dispatcher, "DailyResearchStore"
    ) as store_type, patch.object(notification_dispatcher, "NotifierAgent") as notifier_type:
        result = notification_dispatcher.dispatch_due_notifications()

    assert result == {"skipped": "disabled"}
    store_type.assert_not_called()
    notifier_type.assert_not_called()


def test_missing_database_is_a_noop(tmp_path):
    settings = MagicMock(ENABLE_NOTIFICATIONS=True, DAILY_RESEARCH_DB_PATH=str(tmp_path / "missing.db"))
    with patch.object(notification_dispatcher, "settings", settings), patch.object(
        notification_dispatcher, "DailyResearchStore"
    ) as store_type:
        result = notification_dispatcher.dispatch_due_notifications()

    assert result == {"skipped": "no_database"}
    store_type.assert_not_called()


def test_no_configured_channels_does_not_claim_or_reschedule_rows(tmp_path):
    database = tmp_path / "daily.db"
    database.touch()
    store = MagicMock()
    notifier = MagicMock()
    notifier.notifiers_by_channel = {}
    settings = MagicMock(ENABLE_NOTIFICATIONS=True, DAILY_RESEARCH_DB_PATH=str(database))

    with patch.object(notification_dispatcher, "settings", settings), patch.object(
        notification_dispatcher, "database_restore_activity_gate", return_value=nullcontext()
    ), patch.object(notification_dispatcher, "DailyResearchStore", return_value=store), patch.object(
        notification_dispatcher, "NotifierAgent", return_value=notifier
    ):
        result = notification_dispatcher.dispatch_due_notifications()

    assert result == {"skipped": "no_channels"}
    store.claim_due_notifications.assert_not_called()
    notifier.deliver_pending_run_results.assert_not_called()
    notifier.deliver_pending_workflow_results.assert_not_called()


def test_dispatcher_failure_is_logged_and_returns_nonzero():
    with patch.object(
        notification_dispatcher, "dispatch_due_notifications", side_effect=RuntimeError("fixture")
    ):
        assert notification_dispatcher.main() == 1
