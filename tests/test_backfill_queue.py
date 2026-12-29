"""Past daily-report ranges are persisted and drained one calendar day at a time."""

import json
import sys
import tempfile
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import Mock, patch

import requests

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from modes import backfill_queue  # noqa: E402
from modes.backfill_queue import drain_backfill_queue  # noqa: E402
from notifications.notifier import RunResult  # noqa: E402
from utils.arxiv_collector import ArxivCollectorClient  # noqa: E402
from utils.daily_research_store import DailyResearchStore  # noqa: E402
from utils.arxiv_request import ArxivRequestDeferred  # noqa: E402
from utils.webui_trigger import build_main_command, build_trigger_payload  # noqa: E402


class BackfillQueueTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = DailyResearchStore(Path(self.tmp.name) / "daily.db")
        self.end = date.today() - timedelta(days=2)
        self.start = self.end - timedelta(days=2)

    def tearDown(self):
        self.tmp.cleanup()

    def test_resume_cli_accepts_no_dates_and_rejects_mixed_requests(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location(
            "backfill_main_test", Path(__file__).resolve().parents[1] / "main.py"
        )
        entry = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(entry)
        args = entry.parse_args(["--mode", "backfill_run", "--resume-pending"])
        self.assertIsNone(entry._backfill_date_range_from_args(args))
        args.target_date = self.start.isoformat()
        with self.assertRaises(ValueError):
            entry._backfill_date_range_from_args(args)

    def test_replayed_webui_request_reuses_completed_dates(self):
        import main as entry

        root = Path(__file__).resolve().parents[1]
        payload = build_trigger_payload(
            "backfill_run", date_from=self.start.isoformat(), date_to=self.end.isoformat()
        )
        args = entry.parse_args(build_main_command(payload, root)[2:])
        date_range = entry._backfill_date_range_from_args(args)
        self.assertEqual(args.backfill_request_id, payload["request_id"])
        batch = self.store.enqueue_backfill_range(*date_range, request_id=args.backfill_request_id)

        completed = self.store.claim_next_backfill_job()
        self.store.complete_backfill_job(completed["backfill_id"])
        self.store.claim_next_backfill_job()  # Left running when the worker is terminated.
        with self.assertRaisesRegex(ValueError, "另一日期范围"):
            self.store.enqueue_backfill_range(self.start, self.start, request_id=args.backfill_request_id)

        calls = []

        class _Pipeline:
            def run(self, *, target_date, **_kwargs):
                calls.append(target_date)
                return RunResult(success=True)

        with (
            patch.object(backfill_queue.settings, "DAILY_RESEARCH_DB_PATH", self.store.db_path),
            patch.object(backfill_queue.settings, "ENABLE_NOTIFICATIONS", False),
            patch("modes.daily_research.DailyResearchPipeline", _Pipeline),
        ):
            for _ in range(2):
                self.assertEqual(backfill_queue.enqueue_and_run_backfill_range(
                    *date_range, request_id=args.backfill_request_id
                ), 0)

        self.assertEqual(calls, [self.start + timedelta(days=1), self.end])
        self.assertEqual(self.store.backfill_batch_summary(batch["batch_id"])["completed"], 3)
        self.assertEqual(self.store.backfill_queue_summary()["completed"], 3)

        fresh = build_trigger_payload(
            "backfill_run", date_from=self.start.isoformat(), date_to=self.end.isoformat()
        )
        new_batch = self.store.enqueue_backfill_range(*date_range, request_id=fresh["request_id"])
        self.assertNotEqual(batch["batch_id"], new_batch["batch_id"])
        self.assertEqual(self.store.backfill_batch_summary(new_batch["batch_id"])["pending"], 3)

    def test_range_is_persisted_and_runs_oldest_day_first(self):
        queued = self.store.enqueue_backfill_range(self.start, self.end)
        self.assertEqual(queued["queued"], 3)

        calls = []

        class _Pipeline:
            def run(self, *, run_kind, target_date):
                calls.append((run_kind, target_date))
                return RunResult(success=True)

        result = drain_backfill_queue(self.store, pipeline_factory=_Pipeline)

        self.assertEqual(result, 0)
        self.assertEqual(
            calls,
            [
                ("backfill", self.start),
                ("backfill", self.start + timedelta(days=1)),
                ("backfill", self.end),
            ],
        )
        summary = self.store.backfill_queue_summary()
        self.assertEqual(summary["completed"], 3)
        self.assertEqual(summary["pending"], 0)
        self.assertEqual(summary["failed"], 0)
        batch = self.store.backfill_batch_summary(queued["batch_id"])
        self.assertEqual(batch["total"], 3)
        self.assertEqual(batch["completed"], 3)
        self.assertEqual(batch["failed"], 0)

    def test_one_failed_day_stays_visible_while_later_dates_continue(self):
        queued = self.store.enqueue_backfill_range(self.start, self.start + timedelta(days=1))
        calls = []
        first_day = self.start

        class _Pipeline:
            def run(self, *, run_kind, target_date):
                calls.append(target_date)
                if target_date == first_day:
                    return RunResult(success=False, error_message="upstream unavailable")
                return RunResult(success=True)

        result = drain_backfill_queue(self.store, pipeline_factory=_Pipeline)

        self.assertEqual(result, 1)
        self.assertEqual(calls, [self.start, self.start + timedelta(days=1)])
        summary = self.store.backfill_queue_summary()
        self.assertEqual(summary["completed"], 1)
        self.assertEqual(summary["failed"], 1)
        batch = self.store.backfill_batch_summary(queued["batch_id"])
        self.assertEqual(batch["completed"], 1)
        self.assertEqual(batch["failed"], 1)
        self.assertEqual(batch["first_failed_date"], self.start.isoformat())
        self.assertEqual(batch["first_error"], "upstream unavailable")

    def test_source_cooldown_survives_restart_and_resumes_the_same_fifo_range(self):
        queued = self.store.enqueue_backfill_range(self.start, self.end)
        deadline = datetime.now(timezone.utc).timestamp() + 3600
        calls = []

        class _CoolingPipeline:
            def run(self, *, target_date, **_kwargs):
                calls.append(target_date)
                raise ArxivRequestDeferred(deadline)

        self.assertEqual(
            drain_backfill_queue(self.store, pipeline_factory=_CoolingPipeline), 69
        )
        restarted = DailyResearchStore(self.store.db_path)
        summary = restarted.backfill_queue_summary()
        self.assertEqual((summary["pending"], summary["failed"]), (3, 0))
        self.assertEqual(summary["next_date"], self.start.isoformat())
        self.assertEqual(datetime.fromisoformat(summary["next_retry_at"]).timestamp(), deadline)
        self.assertEqual(restarted.pending_backfill_request(), queued)
        # Repeated starts and a later range cannot bypass the global cooldown.
        restarted.enqueue_backfill_range(self.end + timedelta(days=1), self.end + timedelta(days=1))
        self.assertEqual(drain_backfill_queue(restarted, pipeline_factory=_CoolingPipeline), 69)
        self.assertEqual(calls, [self.start])

        class _AfterCooldown(datetime):
            @classmethod
            def now(cls, tz=None):
                return datetime.fromtimestamp(deadline + 1, tz)

        class _HealthyPipeline:
            def run(self, *, target_date, **_kwargs):
                calls.append(target_date)
                return RunResult(success=True)

        with patch("utils.daily_research_store.datetime", _AfterCooldown):
            self.assertEqual(drain_backfill_queue(restarted, pipeline_factory=_HealthyPipeline), 0)
        self.assertEqual(calls, [self.start, self.start, self.start + timedelta(days=1), self.end, self.end + timedelta(days=1)])
        summary = restarted.backfill_queue_summary()
        self.assertEqual((summary["pending"], summary["completed"], summary["failed"]), (0, 4, 0))
        self.assertIsNone(summary["next_retry_at"])

    def test_shared_collector_disconnect_preserves_entire_queue_until_retry(self):
        self.store.enqueue_backfill_range(self.start, self.end)
        session = Mock(spec=requests.Session)
        session.post.side_effect = requests.exceptions.SSLError("temporary TLS disconnect")
        client = ArxivCollectorClient("https://collector.example.invalid", "synthetic-collector-" + "a" * 32, session=session)

        class _CollectorPipeline:
            def run(self, **_kwargs):
                client.get("https://export.arxiv.org/api/query?search_query=cat%3Aquant-ph")

        self.assertEqual(drain_backfill_queue(self.store, pipeline_factory=_CollectorPipeline), 69)
        restarted = DailyResearchStore(self.store.db_path)
        summary = restarted.backfill_queue_summary()
        self.assertEqual((summary["pending"], summary["failed"]), (3, 0))
        self.assertEqual(summary["next_date"], self.start.isoformat())
        self.assertIsNotNone(summary["next_retry_at"])
        self.assertEqual(drain_backfill_queue(restarted, pipeline_factory=_CollectorPipeline), 69)
        session.post.assert_called_once()
        session.get.assert_not_called()

    def test_resume_does_not_add_duplicate_date_rows(self):
        queued = self.store.enqueue_backfill_range(self.start, self.end)

        def complete_queue(store, **kwargs):
            class _Pipeline:
                def run(self, **_kwargs):
                    return RunResult(success=True)
            return drain_backfill_queue(store, pipeline_factory=_Pipeline, **kwargs)

        with (
            patch.object(backfill_queue.settings, "DAILY_RESEARCH_DB_PATH", self.store.db_path),
            patch.object(backfill_queue.settings, "ENABLE_NOTIFICATIONS", False),
            patch.object(backfill_queue, "drain_backfill_queue", side_effect=complete_queue),
        ):
            self.assertEqual(backfill_queue.resume_pending_backfill_queue(), 0)
            self.assertEqual(backfill_queue.resume_pending_backfill_queue(), 0)
        self.assertEqual(self.store.backfill_batch_summary(queued["batch_id"])["total"], 3)
        self.assertEqual(self.store.backfill_queue_summary()["completed"], 3)

    def test_cooldown_notice_does_not_consume_the_completion_notification_key(self):
        queued = self.store.enqueue_backfill_range(self.start, self.end)
        job = self.store.claim_next_backfill_job()
        self.store.defer_backfill_job(job["backfill_id"], 2_000_000_000, "rate limited")
        batch = self.store.backfill_batch_summary(queued["batch_id"])
        from unittest.mock import MagicMock
        notifier = MagicMock()
        notifier.deliver_pending_workflow_results.return_value = {"sent": 1, "deferred": 0}
        with patch.object(backfill_queue.settings, "ENABLE_NOTIFICATIONS", True), patch.object(
            backfill_queue, "NotifierAgent", return_value=notifier
        ):
            backfill_queue._notify_backfill_result(self.store, queued, batch, 69)
            backfill_queue._notify_backfill_result(self.store, queued, batch, 69)
            backfill_queue._notify_backfill_result(self.store, queued, {"completed": 3}, 0)
        notifications = notifier.enqueue_workflow_result.call_args_list
        self.assertEqual(notifications[0].args[1], notifications[1].args[1])
        self.assertNotEqual(notifications[0].args[1], notifications[2].args[1])
        self.assertFalse(notifications[0].args[2].success)
        self.assertIn("允许重试时间（UTC）", notifications[0].args[2].summary)
        self.assertTrue(notifications[2].args[2].success)

    def test_existing_queue_schema_is_migrated_without_losing_work(self):
        import sqlite3
        old_db = Path(self.tmp.name) / "old.db"
        with sqlite3.connect(old_db) as conn:
            conn.execute("""CREATE TABLE backfill_queue (
                backfill_id INTEGER PRIMARY KEY AUTOINCREMENT,
                batch_id TEXT NOT NULL, target_date TEXT NOT NULL,
                status TEXT NOT NULL, requested_at TEXT NOT NULL,
                started_at TEXT, completed_at TEXT, run_id TEXT, error TEXT,
                UNIQUE(batch_id, target_date))""")
            conn.execute("INSERT INTO backfill_queue(batch_id,target_date,status,requested_at) VALUES ('old',?,'pending','2026-01-01')", (self.start.isoformat(),))
        upgraded = DailyResearchStore(old_db)
        job = upgraded.claim_next_backfill_job()
        self.assertEqual(job["batch_id"], "old")
        self.assertIsNone(job["retry_at"])

    def test_interrupted_day_returns_to_pending_for_a_later_resume(self):
        self.store.enqueue_backfill_range(self.start, self.start)

        class _InterruptedPipeline:
            def run(self, **_kwargs):
                return RunResult(success=False, interrupted=True, error_message="stopped")

        self.assertEqual(
            drain_backfill_queue(self.store, pipeline_factory=_InterruptedPipeline),
            130,
        )
        self.assertEqual(self.store.backfill_queue_summary()["pending"], 1)

        class _SuccessPipeline:
            def run(self, **_kwargs):
                return RunResult(success=True)

        self.assertEqual(
            drain_backfill_queue(self.store, pipeline_factory=_SuccessPipeline),
            0,
        )
        self.assertEqual(self.store.backfill_queue_summary()["completed"], 1)

    def test_interrupted_batch_can_notify_on_completion_after_resume(self):
        # Keep the outbox real so both events must survive its unique key.
        class _StorageNotifier:
            def enqueue_workflow_result(self, store, run_id, result):
                return store.enqueue_notification(
                    run_id, "workflow_result", "fixture",
                    {"interrupted": result.interrupted, "success": result.success},
                )

            def deliver_pending_workflow_results(self, _store):
                return {"sent": 0, "deferred": 0}

        pipeline = Mock()
        pipeline.run.side_effect = [KeyboardInterrupt(), RunResult(success=True)]
        with (
            patch.object(backfill_queue.settings, "DAILY_RESEARCH_DB_PATH", self.store.db_path),
            patch.object(backfill_queue.settings, "ENABLE_NOTIFICATIONS", True),
            patch.object(backfill_queue, "NotifierAgent", _StorageNotifier),
            patch("modes.daily_research.DailyResearchPipeline", return_value=pipeline),
        ):
            self.assertEqual(backfill_queue.enqueue_and_run_backfill_range(self.start, self.start), 130)
            self.assertEqual(backfill_queue.resume_pending_backfill_queue(), 0)

        with self.store._connect() as conn:
            rows = conn.execute(
                "SELECT payload_json FROM notification_outbox ORDER BY outbox_id"
            ).fetchall()
        self.assertEqual(
            [json.loads(row["payload_json"]) for row in rows],
            [{"interrupted": True, "success": False}, {"interrupted": False, "success": True}],
        )

    def test_resume_reports_an_earlier_failed_date_in_the_same_batch(self):
        second_day = self.start + timedelta(days=1)
        batch = self.store.enqueue_backfill_range(self.start, second_day)
        pipeline = Mock()
        pipeline.run.side_effect = [
            RunResult(success=False, error_message="first date failed"),
            KeyboardInterrupt(),
            RunResult(success=True),
            RunResult(success=True),
        ]
        with (
            patch.object(backfill_queue.settings, "DAILY_RESEARCH_DB_PATH", self.store.db_path),
            patch("modes.daily_research.DailyResearchPipeline", return_value=pipeline),
            patch.object(backfill_queue, "_notify_backfill_result") as notify,
        ):
            self.assertEqual(backfill_queue.resume_pending_backfill_queue(), 130)
            self.assertEqual(backfill_queue.resume_pending_backfill_queue(), 1)
            _, request, summary, notification_code, _ = notify.call_args.args
            self.assertEqual(request["batch_id"], batch["batch_id"])
            self.assertEqual((summary["completed"], summary["failed"], notification_code), (1, 1, 1))

            # A completed batch's earlier failure must not affect unrelated work.
            self.store.enqueue_backfill_range(self.end, self.end)
            self.assertEqual(backfill_queue.resume_pending_backfill_queue(), 0)
            self.assertEqual(pipeline.run.call_count, 4)

    def test_capped_day_is_requeued_until_its_remaining_papers_finish(self):
        self.store.enqueue_backfill_range(self.start, self.start)
        calls = []

        class _CappedPipeline:
            def run(self, *, run_kind, target_date):
                calls.append((run_kind, target_date))
                if len(calls) == 1:
                    return RunResult(success=True, deferred_paper_count=2)
                return RunResult(success=True)

        self.assertEqual(
            drain_backfill_queue(self.store, pipeline_factory=_CappedPipeline),
            0,
        )
        self.assertEqual(
            calls,
            [("backfill", self.start), ("backfill", self.start)],
        )
        summary = self.store.backfill_queue_summary()
        self.assertEqual(summary["completed"], 1)
        self.assertEqual(summary["pending"], 0)

    def test_one_drain_reports_failure_and_success_for_their_own_batches(self):
        first = self.store.enqueue_backfill_range(self.start, self.start + timedelta(days=1))
        second = self.store.enqueue_backfill_range(self.start + timedelta(days=2), self.end + timedelta(days=1))
        delivered = []

        class _Notifier:
            def enqueue_workflow_result(self, _store, run_id, result):
                delivered.append((run_id, result))
                return 1

            def deliver_pending_workflow_results(self, _store):
                return {"sent": 1, "deferred": 0}

        failure_date = self.start

        class _Pipeline:
            def run(self, *, target_date, **_kwargs):
                if target_date == failure_date:
                    return RunResult(success=False, error_message="first batch failed")
                return RunResult(success=True)

        def fake_drain(store, **kwargs):
            return drain_backfill_queue(store, pipeline_factory=_Pipeline, **kwargs)

        with (
            patch.object(backfill_queue.settings, "DAILY_RESEARCH_DB_PATH", self.store.db_path),
            patch.object(backfill_queue.settings, "ENABLE_NOTIFICATIONS", True),
            patch.object(backfill_queue, "NotifierAgent", _Notifier),
            patch.object(backfill_queue, "drain_backfill_queue", side_effect=fake_drain),
        ):
            code = backfill_queue._run_backfill_request(self.store, second)

        self.assertEqual(code, 1)
        self.assertEqual(len(delivered), 2)
        results = {run_id.split(":", 1)[0]: result for run_id, result in delivered}
        self.assertFalse(results[first["batch_id"]].success)
        self.assertTrue(results[second["batch_id"]].success)
        self.assertEqual(results[first["batch_id"]].summary["失败日期"], 1)
        self.assertEqual(results[second["batch_id"]].summary["失败日期"], 0)

    def test_cooldown_does_not_relabel_an_earlier_successful_batch(self):
        first = self.store.enqueue_backfill_range(self.start, self.start + timedelta(days=1))
        second = self.store.enqueue_backfill_range(self.start + timedelta(days=2), self.end + timedelta(days=1))
        deadline = (datetime.now(timezone.utc) + timedelta(hours=1)).timestamp()
        delivered = []

        class _Notifier:
            def enqueue_workflow_result(self, _store, run_id, result):
                delivered.append((run_id, result))
                return 1

            def deliver_pending_workflow_results(self, _store):
                return {"sent": 1, "deferred": 0}

        cooldown_date = self.start + timedelta(days=2)

        class _Pipeline:
            def run(self, *, target_date, **_kwargs):
                if target_date == cooldown_date:
                    raise ArxivRequestDeferred(deadline)
                return RunResult(success=True)

        def fake_drain(store, **kwargs):
            return drain_backfill_queue(store, pipeline_factory=_Pipeline, **kwargs)

        with (
            patch.object(backfill_queue.settings, "DAILY_RESEARCH_DB_PATH", self.store.db_path),
            patch.object(backfill_queue.settings, "ENABLE_NOTIFICATIONS", True),
            patch.object(backfill_queue, "NotifierAgent", _Notifier),
            patch.object(backfill_queue, "drain_backfill_queue", side_effect=fake_drain),
        ):
            code = backfill_queue._run_backfill_request(self.store, second)

        self.assertEqual(code, 69)
        results = {run_id.split(":", 1)[0]: result for run_id, result in delivered}
        self.assertTrue(results[first["batch_id"]].success)
        self.assertFalse(results[second["batch_id"]].success)
        self.assertEqual(results[second["batch_id"]].summary["仍待处理"], 2)

    def test_requested_range_emits_one_consolidated_workflow_notification(self):
        delivered = []

        class _Notifier:
            def enqueue_workflow_result(self, _store, run_id, result):
                delivered.append((run_id, result))
                return 1

            def deliver_pending_workflow_results(self, _store):
                return {"claimed": 1, "sent": 1, "deferred": 0}

        class _Pipeline:
            def run(self, **_kwargs):
                return RunResult(success=True)

        def fake_drain(store, **kwargs):
            return drain_backfill_queue(store, pipeline_factory=_Pipeline, **kwargs)

        with (
            patch.object(backfill_queue.settings, "DAILY_RESEARCH_DB_PATH", self.store.db_path),
            patch.object(backfill_queue.settings, "ENABLE_NOTIFICATIONS", True),
            patch.object(backfill_queue, "NotifierAgent", _Notifier),
            patch.object(backfill_queue, "drain_backfill_queue", side_effect=fake_drain),
        ):
            self.assertEqual(
                backfill_queue.enqueue_and_run_backfill_range(self.start, self.end), 0
            )

        self.assertEqual(len(delivered), 1)
        batch_id, result = delivered[0]
        self.assertTrue(batch_id)
        self.assertEqual(result.workflow, "过去日报补跑")
        self.assertTrue(result.success)
        self.assertEqual(result.summary["已完成日期"], 3)


if __name__ == "__main__":
    unittest.main()
