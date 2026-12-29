import sqlite3
import tempfile
import traceback
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock, patch

import requests

import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from notifications.notifier import (  # noqa: E402
    EmailNotifier,
    NotifierAgent,
    RunResult,
    WorkflowResult,
    WebhookNotifier,
    send_test_notification,
)
from utils.daily_research_store import DailyResearchStore  # noqa: E402


class _Response:
    def __init__(self, payload=None, text="ok"):
        self.payload = payload
        self.text = text

    def json(self):
        if isinstance(self.payload, Exception):
            raise self.payload
        return self.payload

    def raise_for_status(self):
        return None


class NotificationOutboxTests(unittest.TestCase):
    def _store(self):
        temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        return DailyResearchStore(Path(temp_dir.name) / "daily.db")

    def _clock(self):
        class Clock(datetime):
            current = datetime(2026, 1, 1, 8)

            @classmethod
            def now(cls, tz=None):
                return cls.current

        clock_patch = patch("utils.daily_research_store.datetime", Clock)
        clock_patch.start()
        self.addCleanup(clock_patch.stop)
        return Clock

    @staticmethod
    def _notifier(channels):
        notifier = NotifierAgent.__new__(NotifierAgent)
        notifier.settings = SimpleNamespace(
            RETRY_MAX_ATTEMPTS=2,
            RETRY_MIN_WAIT=1,
            RETRY_MAX_WAIT=2,
            NOTIFY_ON_SUCCESS=True,
            NOTIFY_ON_FAILURE=True,
            NOTIFY_ATTACH_REPORTS=False,
            TOKEN_TRACKING_ENABLED=False,
        )
        notifier.notifiers_by_channel = {channel: object() for channel in channels}
        notifier.notifiers = list(notifier.notifiers_by_channel.values())
        return notifier

    def test_outbox_is_idempotent_and_recovers_stale_claims(self):
        store = self._store()
        payload = {"result": {"run_timestamp": "2026-08-12 12:00:00"}}
        self.assertTrue(store.enqueue_notification("run-1", "daily_run_result", "email", payload))
        self.assertFalse(store.enqueue_notification("run-1", "daily_run_result", "email", payload))

        claimed = store.claim_due_notifications(event_type="daily_run_result")
        self.assertEqual(len(claimed), 1)
        row = claimed[0]
        self.assertEqual(row["status"], "sending")
        self.assertEqual(row["attempt_count"], 1)

        # A normal second process cannot claim it. Simulate a sender that died
        # long ago before recording a result, then recover the stale claim.
        self.assertEqual(store.claim_due_notifications(event_type="daily_run_result"), [])
        with store._connect() as conn:
            conn.execute(
                "UPDATE notification_outbox SET claimed_at = ? WHERE outbox_id = ?",
                ((datetime.now() - timedelta(seconds=10)).isoformat(), row["outbox_id"]),
            )
        recovered = store.claim_due_notifications(
            event_type="daily_run_result", stale_claim_seconds=1
        )
        self.assertEqual(len(recovered), 1)
        self.assertEqual(recovered[0]["attempt_count"], 2)

        self.assertTrue(store.mark_notification_sent(recovered[0]["outbox_id"], recovered[0]["claim_token"]))
        sent = store.get_notification_outbox(recovered[0]["outbox_id"])
        self.assertEqual(sent["status"], "sent")
        self.assertIsNotNone(sent["sent_at"])
        self.assertEqual(store.get_pending_notification_count(), 0)

    def test_only_the_current_lease_can_renew_or_settle_an_outbox_row(self):
        store = self._store()
        other = DailyResearchStore(store.db_path)
        clock = self._clock()
        store.enqueue_notification("run-1", "daily_run_result", "email", {"result": {}})
        (first,) = store.claim_due_notifications()
        row_id, old_token = first["outbox_id"], first["claim_token"]
        clock.current += timedelta(seconds=800)
        self.assertEqual(store.renew_notification_claim(row_id, old_token, retry=True), 2)
        clock.current += timedelta(seconds=200)
        self.assertEqual(other.claim_due_notifications(), [])
        clock.current += timedelta(seconds=700)
        self.assertIsNone(store.renew_notification_claim(row_id, old_token, retry=True))

        (current,) = other.claim_due_notifications()
        new_token = current["claim_token"]
        self.assertNotEqual(old_token, new_token)
        self.assertEqual(current["attempt_count"], 3)
        self.assertIsNone(store.renew_notification_claim(row_id, old_token, retry=True))
        self.assertFalse(store.mark_notification_sent(row_id, old_token))
        self.assertFalse(store.reschedule_notification(row_id, old_token, "old delivery", 1))
        self.assertFalse(store.fail_notification_permanently(row_id, old_token, "old payload"))
        self.assertEqual(dict(other.get_notification_outbox(row_id)), dict(current))
        self.assertTrue(other.mark_notification_sent(row_id, new_token))
        sent = dict(other.get_notification_outbox(row_id))
        self.assertFalse(store.reschedule_notification(row_id, old_token, "old delivery", 1))
        self.assertEqual(dict(other.get_notification_outbox(row_id)), sent)

    def test_each_dispatch_leases_only_the_notification_it_is_sending(self):
        clock = self._clock()
        routes = (
            ("run", RunResult(success=False)),
            ("workflow", WorkflowResult(workflow="Synthetic background workflow")),
        )
        for route, result in routes:
            with self.subTest(route=route):
                store = self._store()
                other = DailyResearchStore(store.db_path)
                original = self._notifier(["email"])
                replacement = self._notifier(["email"])
                original.settings.RETRY_MAX_ATTEMPTS = 1
                enqueue = getattr(original, f"enqueue_{route}_result")
                dispatch = getattr(original, f"deliver_pending_{route}_results")
                replace_dispatch = getattr(replacement, f"deliver_pending_{route}_results")
                send_method = f"send_{route}_result_to_channel"
                enqueue(store, "first", result)
                enqueue(store, "second", result)
                started, release = Event(), Event()

                def late_failure(channel, _result):
                    started.set()
                    self.assertTrue(release.wait(5))
                    raise RuntimeError("old sender failed")

                with patch.object(original, send_method, side_effect=late_failure) as old_send, patch.object(
                    replacement, send_method,
                ) as new_send, ThreadPoolExecutor(max_workers=1) as executor:
                    pending = executor.submit(dispatch, store)
                    try:
                        self.assertTrue(started.wait(5))
                        with other._connect() as connection:
                            states = connection.execute(
                                "SELECT run_id, status, attempt_count, claim_token "
                                "FROM notification_outbox ORDER BY outbox_id"
                            ).fetchall()
                        self.assertEqual([tuple(row)[:3] for row in states], [
                            ("first", "sending", 1), ("second", "pending", 0),
                        ])
                        self.assertIsNone(states[1]["claim_token"])
                        self.assertEqual(replace_dispatch(other, limit=1)["sent"], 1)
                        clock.current += timedelta(seconds=901)
                        self.assertEqual(replace_dispatch(other, limit=1)["sent"], 1)
                    finally:
                        release.set()
                    self.assertEqual(pending.result(5), {"claimed": 1, "sent": 0, "deferred": 0})
                old_send.assert_called_once()
                self.assertEqual(new_send.call_count, 2)
                with other._connect() as connection:
                    states = connection.execute(
                        "SELECT status, attempt_count, last_error FROM notification_outbox ORDER BY outbox_id"
                    ).fetchall()
                self.assertEqual([tuple(row) for row in states], [("sent", 2, None), ("sent", 1, None)])

    def test_retry_stops_if_another_sender_takes_over_during_backoff(self):
        store = self._store()
        other = DailyResearchStore(store.db_path)
        clock = self._clock()
        original = self._notifier(["email"])
        replacement = self._notifier(["email"])
        original.enqueue_run_result(store, "retry", RunResult(success=True))

        def take_over(_seconds):
            clock.current += timedelta(seconds=901)
            self.assertEqual(replacement.deliver_pending_run_results(other)["sent"], 1)

        with patch.object(original, "send_run_result_to_channel", side_effect=RuntimeError("synthetic failure")) as old_send, patch.object(
            replacement, "send_run_result_to_channel",
        ) as new_send, patch("notifications.notifier.time.sleep", side_effect=take_over):
            self.assertEqual(original.deliver_pending_run_results(store), {"claimed": 1, "sent": 0, "deferred": 0})
        old_send.assert_called_once()
        new_send.assert_called_once()

    def test_dispatch_revisits_deferred_rows_on_a_later_dispatch(self):
        store = self._store()
        clock = self._clock()
        notifier = self._notifier(["email"])
        first = RunResult(success=False, error_message="first failure")
        second = RunResult(success=False, error_message="second failure")
        notifier.enqueue_run_result(store, "first", first)
        notifier.enqueue_run_result(store, "second", second)

        def send(_channel, result):
            if result == first:
                raise RuntimeError("synthetic delivery failure")
            clock.current += timedelta(seconds=2)

        with patch.object(notifier, "send_run_result_to_channel", side_effect=send) as sender:
            summary = notifier.deliver_pending_run_results(store)
        self.assertEqual(summary, {"claimed": 2, "sent": 1, "deferred": 1})
        self.assertEqual([call.args[1] for call in sender.call_args_list], [first, second])

        with patch.object(notifier, "send_run_result_to_channel") as sender:
            self.assertEqual(notifier.deliver_pending_run_results(store)["sent"], 1)
        sender.assert_called_once_with("email", first)

    def test_daily_email_recovers_all_committed_attachments_before_sending(self):
        from modes.daily_research import _run_result_notification_entries
        from utils.report_publication import ReportPublication

        store = self._store()
        clock = self._clock()
        notifier = self._notifier(["email"])
        notifier.settings.NOTIFY_ATTACH_REPORTS = True
        archive = store.db_path.parent / "original-reports"
        notifier.settings.REPORTS_DIR = store.db_path.parent / "current-reports"
        email = Mock(spec=EmailNotifier)
        notifier.notifiers_by_channel["email"] = email
        run_id = store.start_run(0)
        paths = {"arxiv": archive / "report.md", "arxiv_html": archive / "report.html"}
        publication = ReportPublication(archive, run_id)
        publication.directory.mkdir(parents=True)
        publication.stage_path(paths["arxiv"]).write_text("# Report", encoding="utf-8")
        result = RunResult(report_paths={key: str(path) for key, path in paths.items()})
        entries = _run_result_notification_entries(notifier, result, report_archive=archive)
        store.finalize_report_delivery(run_id, paths, {}, entries)

        self.assertEqual(notifier.deliver_pending_run_results(store)["deferred"], 1)
        email.send.assert_not_called()
        self.assertEqual(store.get_pending_notification_count(), 1)

        publication.stage_path(paths["arxiv_html"]).write_text("<p>Report</p>", encoding="utf-8")
        clock.current += timedelta(minutes=1)
        with (
            patch.object(notifier, "_format_subject", return_value="Daily report"),
            patch.object(notifier, "_format_html_body", return_value="<p>Daily report</p>"),
            patch.object(notifier, "_format_body_for_platform", return_value="Daily report"),
        ):
            reopened = DailyResearchStore(store.db_path)
            self.assertEqual(notifier.deliver_pending_run_results(reopened)["sent"], 1)
            self.assertEqual(notifier.deliver_pending_run_results(reopened)["sent"], 0)
        email.send.assert_called_once()
        self.assertEqual(email.send.call_args.args[2], list(paths.values()))
        self.assertFalse(publication.directory.exists())

    def test_legacy_outbox_waits_for_missing_report_without_staging_metadata(self):
        store = self._store()
        clock = self._clock()
        notifier = self._notifier(["email"])
        path = store.db_path.parent / "legacy-report.md"
        result = RunResult(report_paths={"arxiv": str(path)})
        notifier.enqueue_run_result(store, "legacy", result)

        with patch.object(notifier, "send_run_result_to_channel") as sender:
            self.assertEqual(notifier.deliver_pending_run_results(store)["deferred"], 1)
            sender.assert_not_called()
            path.write_text("# Report", encoding="utf-8")
            clock.current += timedelta(minutes=1)
            self.assertEqual(notifier.deliver_pending_run_results(store)["sent"], 1)
        sender.assert_called_once_with("email", result)

    def test_receipt_failure_leaves_the_row_recoverable_without_an_immediate_resend(self):
        store = self._store()
        clock = self._clock()
        notifier = self._notifier(["email"])
        notifier.enqueue_run_result(store, "receipt", RunResult(success=True))
        with patch.object(notifier, "send_run_result_to_channel") as send, patch.object(
            store, "mark_notification_sent", side_effect=sqlite3.OperationalError("synthetic receipt write failure"),
        ), self.assertRaises(sqlite3.OperationalError):
            notifier.deliver_pending_run_results(store)
        send.assert_called_once()
        row = store.get_notification_outbox(1)
        self.assertEqual((row["status"], row["attempt_count"]), ("sending", 1))

        clock.current += timedelta(seconds=901)
        with patch.object(notifier, "send_run_result_to_channel") as send:
            self.assertEqual(notifier.deliver_pending_run_results(store)["sent"], 1)
        send.assert_called_once()
        row = store.get_notification_outbox(1)
        self.assertEqual((row["status"], row["attempt_count"]), ("sent", 2))

    def test_existing_outbox_rows_gain_a_token_on_their_next_claim(self):
        store = self._store()
        clock = self._clock()
        store.enqueue_notification("legacy", "daily_run_result", "email", {"result": {}})
        (first,) = store.claim_due_notifications()
        with store._connect() as connection:
            connection.execute("ALTER TABLE notification_outbox DROP COLUMN claim_token")
            connection.execute("DELETE FROM schema_migrations WHERE migration = 'notification_claim_token'")
        migrated = DailyResearchStore(store.db_path)
        self.assertEqual(migrated.claim_due_notifications(), [])
        clock.current += timedelta(seconds=901)
        (recovered,) = migrated.claim_due_notifications()
        self.assertEqual(recovered["outbox_id"], first["outbox_id"])
        self.assertEqual(recovered["attempt_count"], 2)
        self.assertNotEqual(recovered["claim_token"], first["claim_token"])

    def test_delivery_retries_only_the_failed_channel_and_keeps_it_pending(self):
        store = self._store()
        notifier = self._notifier(["email", "wechat_work"])
        result = RunResult(run_timestamp="2026-08-12 12:00:00", success=True)

        self.assertEqual(notifier.enqueue_run_result(store, "run-1", result), 2)
        calls = []

        def send(channel, _result):
            calls.append(channel)
            if channel == "wechat_work":
                raise RuntimeError("robot rejected message")

        with patch.object(notifier, "send_run_result_to_channel", side_effect=send), patch(
            "notifications.notifier.time.sleep"
        ):
            summary = notifier.deliver_pending_run_results(store)

        self.assertEqual(summary, {"claimed": 2, "sent": 1, "deferred": 1})
        self.assertEqual(calls.count("email"), 1)
        self.assertEqual(calls.count("wechat_work"), 2)

        rows = store.claim_due_notifications(event_type="daily_run_result", limit=10)
        # The failed row has a future retry time and must not be immediately sent
        # again as part of a second report or a duplicate channel delivery.
        self.assertEqual(rows, [])

        with store._connect() as conn:
            status_rows = conn.execute(
                "SELECT channel, status, attempt_count, last_error FROM notification_outbox "
                "ORDER BY channel"
            ).fetchall()
        by_channel = {row["channel"]: row for row in status_rows}
        self.assertEqual(by_channel["email"]["status"], "sent")
        self.assertEqual(by_channel["wechat_work"]["status"], "pending")
        self.assertEqual(by_channel["wechat_work"]["attempt_count"], 2)
        self.assertIn("robot rejected", by_channel["wechat_work"]["last_error"])

    def test_outbox_reuses_existing_rows_after_restart_without_duplicate_enqueue(self):
        store = self._store()
        first = self._notifier(["email"])
        second = self._notifier(["email"])
        result = RunResult(run_timestamp="2026-08-12 12:00:00", success=True)

        self.assertEqual(first.enqueue_run_result(store, "run-1", result), 1)
        self.assertEqual(second.enqueue_run_result(store, "run-1", result), 0)

        with patch.object(second, "send_run_result_to_channel") as send:
            summary = second.deliver_pending_run_results(store)
        self.assertEqual(summary, {"claimed": 1, "sent": 1, "deferred": 0})
        send.assert_called_once_with("email", result)

    def test_failed_run_queues_only_on_first_valid_transaction(self):
        store = self._store()
        run_id = store.start_run(0)
        payload = {"result": {"success": False, "error_message": "metadata unavailable"}}
        entry = {
            "event_type": "daily_run_result",
            "channel": "email",
            "payload": payload,
        }
        invalid_entry = dict(entry, payload={"unserializable": object()})

        with self.assertRaises(TypeError):
            store.fail_run(run_id, "initial failure", notification_entries=[entry, invalid_entry])
        with store._connect() as conn:
            status = conn.execute(
                "SELECT status FROM daily_runs WHERE run_id = ?", (run_id,)
            ).fetchone()["status"]
        self.assertEqual(status, "running")
        self.assertEqual(store.get_pending_notification_count(), 0)

        with store._connect() as conn:
            conn.execute(
                """
                CREATE TRIGGER refuse_test_channel BEFORE INSERT ON notification_outbox
                WHEN NEW.channel = 'wechat_work'
                BEGIN
                    SELECT RAISE(ABORT, 'synthetic enqueue failure');
                END
                """
            )
        with self.assertRaisesRegex(sqlite3.IntegrityError, "synthetic enqueue failure"):
            store.fail_run(
                run_id,
                "initial failure",
                notification_entries=[entry, dict(entry, channel="wechat_work")],
            )
        with store._connect() as conn:
            status = conn.execute(
                "SELECT status FROM daily_runs WHERE run_id = ?", (run_id,)
            ).fetchone()["status"]
        self.assertEqual(status, "running")
        self.assertEqual(store.get_pending_notification_count(), 0)

        store.fail_run(run_id, "initial failure", notification_entries=[entry])
        store.fail_run(run_id, "late error", notification_entries=[dict(entry, channel="telegram")])
        completed_run = store.start_run(0)
        store.complete_run(completed_run, {})
        store.fail_run(completed_run, "late error", notification_entries=[entry])

        with store._connect() as conn:
            status, error = conn.execute(
                "SELECT status, error FROM daily_runs WHERE run_id = ?", (run_id,)
            ).fetchone()
        self.assertEqual((status, error), ("failed", "initial failure"))
        self.assertEqual(
            [(row["run_id"], row["channel"]) for row in store.claim_due_notifications()],
            [(run_id, "email")],
        )

    def test_workflow_outbox_sends_one_consolidated_result_per_channel(self):
        store = self._store()
        notifier = self._notifier(["email", "telegram"])
        result = WorkflowResult(
            workflow="旧历史导入",
            run_timestamp="2026-08-25 12:00:00",
            success=False,
            summary={"自动补充报告": "failed；处理 3 篇，剩余 1 篇"},
            error_message="temporary LLM outage",
        )

        self.assertEqual(notifier.enqueue_workflow_result(store, "legacy-1", result), 2)
        self.assertEqual(notifier.enqueue_workflow_result(store, "legacy-1", result), 0)
        calls = []

        def send(channel, delivered_result):
            calls.append((channel, delivered_result))
            if channel == "telegram":
                raise RuntimeError("chat unavailable")

        with patch.object(notifier, "send_workflow_result_to_channel", side_effect=send), patch(
            "notifications.notifier.time.sleep"
        ):
            summary = notifier.deliver_pending_workflow_results(store)

        self.assertEqual(summary, {"claimed": 2, "sent": 1, "deferred": 1})
        self.assertEqual(calls.count(("email", result)), 1)
        self.assertEqual(calls.count(("telegram", result)), 2)
        with store._connect() as conn:
            rows = conn.execute(
                "SELECT channel, status, attempt_count FROM notification_outbox "
                "WHERE event_type = 'workflow_result' ORDER BY channel"
            ).fetchall()
        self.assertEqual(rows[0]["status"], "sent")
        self.assertEqual(rows[1]["status"], "pending")
        self.assertEqual(rows[1]["attempt_count"], 2)

    def test_irrecoverable_payload_becomes_a_dead_letter(self):
        store = self._store()
        notifier = self._notifier(["email"])
        store.enqueue_notification(
            "broken-1", "workflow_result", "email", {"result": {"workflow": "fixture"}}
        )
        with store._connect() as conn:
            conn.execute("UPDATE notification_outbox SET payload_json = '{not json'")
        with patch.object(notifier, "send_workflow_result_to_channel") as send:
            first = notifier.deliver_pending_workflow_results(store)
            second = notifier.deliver_pending_workflow_results(store)

        send.assert_not_called()
        self.assertEqual(first, {"claimed": 1, "sent": 0, "deferred": 0, "failed": 1})
        self.assertEqual(second, {"claimed": 0, "sent": 0, "deferred": 0})
        with store._connect() as conn:
            row = conn.execute("SELECT status, last_error FROM notification_outbox").fetchone()
        self.assertEqual(row["status"], "failed")
        self.assertIn("无法恢复", row["last_error"])
        self.assertEqual(store.get_pending_notification_count(), 0)

    def test_webhook_http_failure_keeps_credentials_out_of_logs_outcomes_and_outbox(self):
        store = self._store()
        endpoint = "https://receiver.example.test/path-placeholder?key=query-placeholder"
        response = requests.Response()
        response.status_code = 503
        response.url = endpoint
        notifier = self._notifier([])
        notifier._register_notifier("generic", WebhookNotifier("generic", endpoint))
        workflow = WorkflowResult(workflow="过去日报补跑")
        self.assertEqual(notifier.enqueue_workflow_result(store, "workflow-1", workflow), 1)

        expected = "HTTPError (HTTP 503)"
        with patch(
            "notifications.notifier.requests.post", return_value=response,
        ) as post, patch("notifications.notifier.time.sleep"), self.assertLogs(
            "notifications.notifier", level="WARNING",
        ) as captured:
            self.assertEqual(notifier.notify(RunResult()), {"generic": expected})
            self.assertEqual(notifier.notify_workflow(workflow), {"generic": expected})
            summary = notifier.deliver_pending_workflow_results(store)

        self.assertEqual(summary, {"claimed": 1, "sent": 0, "deferred": 1})
        self.assertEqual(post.call_count, 4)
        with store._connect() as conn:
            pending = conn.execute(
                "SELECT status, last_error FROM notification_outbox WHERE run_id = 'workflow-1'"
            ).fetchone()
        self.assertEqual(tuple(pending), ("pending", expected))
        self.assertTrue(all(expected in entry for entry in captured.output))
        for sensitive in ("receiver.example.test", "path-placeholder", "query-placeholder"):
            self.assertNotIn(sensitive, "\n".join(captured.output))

    def test_test_notification_traceback_omits_raw_webhook_transport_error(self):
        endpoint = "https://receiver.example.test/path-placeholder"
        with patch(
            "notifications.notifier.requests.post",
            side_effect=requests.exceptions.SSLError(f"TLS connection to {endpoint} failed"),
        ):
            try:
                send_test_notification("generic", {"GENERIC_WEBHOOK_URL": endpoint})
            except RuntimeError as error:
                self.assertEqual(str(error), "SSLError")
                self.assertNotIn("path-placeholder", traceback.format_exc())
            else:
                self.fail("Webhook test delivery should record a transport failure")

    def test_workflow_format_uses_the_same_summary_on_markdown_telegram_and_email(self):
        notifier = self._notifier([])
        result = WorkflowResult(
            workflow="过去日报补跑",
            run_timestamp="2026-08-25 12:00:00",
            success=False,
            summary={"日期范围": "2026-08-01 至 2026-08-03"},
            issues=["OpenAlex 扫描跳过：rate limited"],
            error_message="bad <response>",
        )

        markdown = notifier._format_workflow_body_for_platform(result, None)
        telegram = notifier._format_workflow_body_for_platform(result, "telegram")
        email = notifier._format_workflow_html_body(result)

        self.assertIn("过去日报补跑：失败", markdown)
        self.assertIn("日期范围", markdown)
        self.assertIn("OpenAlex 扫描跳过", markdown)
        self.assertIn("注意事项", telegram)
        self.assertIn("bad &lt;response&gt;", telegram)
        self.assertIn("bad &lt;response&gt;", email)
        self.assertIn("运行摘要", email)
        self.assertIn("后台任务汇总", email)
        self.assertIn("ArXiv Daily Researcher", email)

    def test_email_notification_test_sends_the_standard_card(self):
        values = {
            "SMTP_HOST": "smtp.example.test",
            "SMTP_PORT": "587",
            "SMTP_USE_TLS": "true",
            "SMTP_USER": "sender@example.test",
            "SMTP_PASSWORD": "password",
            "SMTP_FROM": "sender@example.test",
            "SMTP_TO": "reader@example.test",
        }
        with patch.object(EmailNotifier, "send", return_value=True) as send:
            send_test_notification("email", values)

        subject, body = send.call_args.args
        self.assertEqual(subject, "ArXiv Daily Researcher · 通知测试")
        self.assertIn("通知测试", body)
        self.assertIn("该渠道可正常接收通知", send.call_args.kwargs["html_body"])

    def test_telegram_notification_test_uses_the_configured_proxy(self):
        values = {"TELEGRAM_BOT_TOKEN": "123456:token", "TELEGRAM_CHAT_ID": "42"}
        proxy = {"https": "http://proxy.example.test:7890"}
        with patch("notifications.notifier.WebhookNotifier") as notifier:
            send_test_notification(
                "telegram", values, proxies=proxy
            )

        notifier.assert_called_once_with(
            "telegram",
            "https://api.telegram.org/bot123456:token/sendMessage",
            proxies=proxy,
            chat_id="42",
        )
        subject, body = notifier.return_value.send.call_args.args
        self.assertEqual(subject, "ArXiv Daily Researcher · 通知测试")
        self.assertIn("<b>通知测试</b>", body)

    def test_webhook_application_errors_are_not_accepted_as_success(self):
        with self.assertRaisesRegex(RuntimeError, "errcode=93000"):
            WebhookNotifier("wechat_work", "https://example.invalid")._validate_platform_response(
                _Response({"errcode": 93000, "errmsg": "invalid webhook"})
            )
        with self.assertRaisesRegex(RuntimeError, "error_code=400") as telegram:
            WebhookNotifier("telegram", "https://example.invalid")._validate_platform_response(
                _Response({"ok": False, "error_code": 400, "description": "fake-echoed-secret"})
            )
        self.assertNotIn("fake-echoed-secret", str(telegram.exception))
        with self.assertRaisesRegex(RuntimeError, "业务失败") as slack:
            WebhookNotifier("slack", "https://example.invalid")._validate_platform_response(
                _Response(text="fake-echoed-secret")
            )
        self.assertNotIn("fake-echoed-secret", str(slack.exception))

        WebhookNotifier("dingtalk", "https://example.invalid")._validate_platform_response(
            _Response({"errcode": 0, "errmsg": "ok"})
        )
        WebhookNotifier("telegram", "https://example.invalid")._validate_platform_response(
            _Response({"ok": True, "result": {}})
        )
        WebhookNotifier("slack", "https://example.invalid")._validate_platform_response(
            _Response(text="ok")
        )

    def test_webhook_uses_configured_proxy_and_never_follows_redirects(self):
        notifier = WebhookNotifier(
            "generic",
            "http://127.0.0.1:8080/relay",
            proxies={"https": "http://proxy.invalid:3128"},
        )
        with patch("notifications.notifier.requests.post", return_value=_Response({})) as post:
            notifier.send("Subject", "Body")

        _args, kwargs = post.call_args
        self.assertEqual(kwargs["timeout"], 30)
        self.assertFalse(kwargs["allow_redirects"])
        self.assertEqual(kwargs["proxies"], {"https": "http://proxy.invalid:3128"})

    def test_invalid_webhook_configuration_is_skipped_without_disabling_other_channels(self):
        settings = SimpleNamespace(
            NOTIFY_EMAIL_ENABLED=False,
            NOTIFY_WECHAT_ENABLED=False,
            NOTIFY_DINGTALK_ENABLED=False,
            NOTIFY_TELEGRAM_ENABLED=False,
            NOTIFY_SLACK_ENABLED=False,
            NOTIFY_GENERIC_WEBHOOK_ENABLED=True,
            GENERIC_WEBHOOK_URL="javascript:alert(1)",
            get_proxy_dict=lambda _service: {"https": "http://proxy.invalid:3128"},
        )
        agent = NotifierAgent.__new__(NotifierAgent)
        agent.settings = settings
        agent.notifiers = []
        agent.notifiers_by_channel = {}

        agent._setup_notifiers()

        self.assertEqual(agent.configured_channels(), [])

    def test_dingtalk_signature_is_added_to_a_url_without_an_existing_query(self):
        notifier = WebhookNotifier("dingtalk", "https://robot.example.test/send", secret="secret")
        with patch("notifications.notifier.time.time", return_value=1.234):
            url, _payload, _headers = notifier._format_dingtalk("Subject", "Body")
        self.assertIn("?timestamp=1234&sign=", url)

    def test_v2_notification_formats_show_core_qualification_and_ranking(self):
        """A V2 Top-N must not present its ranking score as the pass evidence."""
        notifier = self._notifier([])
        notifier.settings.TOKEN_TRACKING_ENABLED = False
        result = RunResult(
            run_timestamp="2026-08-12 12:00:00",
            top_papers=[
                {
                    "title": "Core qualified paper",
                    "source": "arxiv",
                    "tldr": "A test summary.",
                    "score": 10.0,
                    "relevance_score": 7.0,
                    "qualification_threshold": 6.0,
                    "has_separate_relevance_score": True,
                    "url": "https://arxiv.org/abs/2608.00001",
                },
                {
                    "title": "Legacy paper",
                    "source": "arxiv",
                    "tldr": "A legacy summary.",
                    "score": 8.0,
                    "url": "https://arxiv.org/abs/2608.00002",
                },
            ],
        )

        _, _, markdown_top = notifier._format_daily_markdown_fragments(result)
        fallback = notifier._format_body_fallback(result)
        telegram = notifier._format_telegram_body(result)
        email_cards = notifier._build_top_papers_html(result)

        self.assertIn("Core relevance: 7.0/6.0 | Ranking: 10.0", markdown_top)
        self.assertIn("Core relevance: 7.0/6.0 | Ranking: 10.0", fallback)
        self.assertIn(
            "Core relevance: <b>7.0</b> / 6.0 | Ranking: <b>10.0</b>", telegram
        )
        self.assertIn("Core relevance:", email_cards)
        self.assertIn("Ranking:", email_cards)
        self.assertIn("Score: 8.0", markdown_top)
        self.assertIn("Score: 8.0", fallback)

    def test_daily_success_notification_includes_retryable_stage_issues(self):
        notifier = self._notifier([])
        notifier.settings.TOKEN_TRACKING_ENABLED = False
        result = RunResult(
            run_timestamp="2026-08-12 12:00:00",
            success=True,
            issues=["深度分析未完成：arxiv:2608.1v1；LLM 未返回可用正文"],
        )

        markdown = notifier._format_body(result)
        telegram = notifier._format_telegram_body(result)
        fallback = notifier._format_body_fallback(result)
        email = notifier._format_html_body(result)

        self.assertIn("注意事项", markdown)
        self.assertIn("深度分析未完成", markdown)
        self.assertIn("注意事项", telegram)
        self.assertIn("深度分析未完成", fallback)
        self.assertIn("注意事项", email)



    def test_render_template_uses_single_pass_substitution(self):
        from notifications.notifier import _render_template

        rendered = _render_template(
            "A={first} B={second} C={missing}",
            first="value with {second}",
            second="REPLACED",
        )
        self.assertEqual(rendered, "A=value with {second} B=REPLACED C={missing}")

    def test_smtp_send_and_validate_enforce_verified_tls_context(self):
        import ssl
        from notifications.notifier import EmailNotifier
        from utils.config_io import validate_smtp_connection

        notifier = EmailNotifier(
            host="smtp.example.test",
            port=587,
            user="sender@example.test",
            password="pw",
            from_addr="sender@example.test",
            to_addrs=["rcpt@example.test"],
            use_tls=True,
        )
        with patch("notifications.notifier.smtplib.SMTP") as mock_smtp:
            server = mock_smtp.return_value.__enter__.return_value
            notifier.send("Subj", "Body")
            ctx = server.starttls.call_args.kwargs.get("context")
            self.assertIsInstance(ctx, ssl.SSLContext)
            self.assertEqual(ctx.verify_mode, ssl.CERT_REQUIRED)
            self.assertTrue(ctx.check_hostname)

        ssl_notifier = EmailNotifier(
            host="smtp.example.test",
            port=465,
            user="sender@example.test",
            password="pw",
            from_addr="sender@example.test",
            to_addrs=["rcpt@example.test"],
            use_tls=True,
        )
        with patch("notifications.notifier.smtplib.SMTP_SSL") as mock_ssl:
            ssl_notifier.send("Subj", "Body")
            ctx = mock_ssl.call_args.kwargs.get("context")
            self.assertIsInstance(ctx, ssl.SSLContext)
            self.assertEqual(ctx.verify_mode, ssl.CERT_REQUIRED)

        with patch("smtplib.SMTP") as mock_val_smtp:
            val_server = mock_val_smtp.return_value.__enter__.return_value
            ok, _ = validate_smtp_connection("smtp.example.test", 587, "user", "pw", True)
            self.assertTrue(ok)
            ctx = val_server.starttls.call_args.kwargs.get("context")
            self.assertIsInstance(ctx, ssl.SSLContext)
            self.assertEqual(ctx.verify_mode, ssl.CERT_REQUIRED)


    def test_platform_truncation_limits_wechat_tags_and_research_failure_email(self):
        from notifications.notifier import NotifierAgent, TrendRunResult, WebhookNotifier

        # WeChat Work UTF-8 byte-safe truncation (<= 4000 bytes even with 4-byte emoji)
        wx = WebhookNotifier("wechat_work", "https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=k")
        _, wx_payload, _ = wx._format_wechat_work("Subj", "🚀" * 1500)
        self.assertLessEqual(len(wx_payload["markdown"]["content"].encode("utf-8")), 4000)

        # Slack block limits (header <= 150, section <= 3000)
        sl = WebhookNotifier("slack", "https://hooks.slack.com/services/T/B/X")
        _, sl_payload, _ = sl._format_slack("H" * 200, "B" * 4000)
        self.assertLessEqual(len(sl_payload["blocks"][0]["text"]["text"]), 150)
        self.assertLessEqual(len(sl_payload["blocks"][1]["text"]["text"]), 3000)

        # Telegram tag-safe truncation balances open HTML tags
        tg = WebhookNotifier("telegram", "https://api.telegram.org/bot123/sendMessage", chat_id="1")
        _, tg_payload, _ = tg._format_telegram("Subj", "<blockquote><b>" + "A" * 5000 + "</b></blockquote>")
        tg_text = tg_payload["text"]
        self.assertLessEqual(len(tg_text), 4000)
        self.assertIn("</b></blockquote>", tg_text)

        # Non-WeChat markdown omits WeChat-only <font color="comment"> tags
        agent = NotifierAgent.__new__(NotifierAgent)
        agent.settings = SimpleNamespace(TOKEN_TRACKING_ENABLED=False)
        sample = RunResult(
            run_timestamp="2026-12-29 10:00:00",
            success=True,
            total_papers_fetched=1,
            total_qualified=1,
            total_analyzed=1,
            top_papers=[{"title": "Paper", "score": 9.0, "source": "arxiv", "tldr": "Short"}],
        )
        _, _, generic_top = agent._format_daily_markdown_fragments(sample, wechat_tags=False)
        _, _, wechat_top = agent._format_daily_markdown_fragments(sample, wechat_tags=True)
        self.assertNotIn("<font", generic_top)
        self.assertIn('<font color="comment">', wechat_top)

        # research_failure.html email template exists and renders safely
        failed_trend = TrendRunResult(
            run_timestamp="2026-12-29 10:00:00",
            keywords=["quantum <sensing>"],
            date_from="2026-01-01",
            date_to="2026-06-01",
            total_papers=0,
            success=False,
            error_message="upstream <503>",
        )
        html_body = agent._format_trend_html_body(failed_trend)
        self.assertIsNotNone(html_body)
        self.assertIn("quantum &lt;sensing&gt;", html_body)
        self.assertIn("upstream &lt;503&gt;", html_body)

if __name__ == "__main__":
    unittest.main()
