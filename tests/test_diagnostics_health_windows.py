"""Regression coverage for time-scoped diagnostics health summaries."""

from __future__ import annotations

import sqlite3
import sys
import tempfile
import unittest
from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from utils.daily_research_store import DailyResearchStore  # noqa: E402


class DiagnosticsHealthWindowTests(unittest.TestCase):
    def setUp(self) -> None:
        self._temp_dir = tempfile.TemporaryDirectory()
        self.store = DailyResearchStore(Path(self._temp_dir.name) / "daily.db")

    def tearDown(self) -> None:
        self._temp_dir.cleanup()

    def test_source_health_days_include_all_task_kinds_and_keep_recent_error(self):
        self.store.record_source_health_event(
            "arxiv",
            True,
            task_kind="daily",
            candidate_count=4,
            origin_key="old-arxiv",
        )
        self.store.record_source_health_event(
            "semantic_scholar",
            False,
            task_kind="history_omission_scan",
            error_summary="HTTP 429 at https://example.test/?token=secret",
            origin_key="recent-semantic",
        )
        old_at = (datetime.now() - timedelta(days=8)).isoformat()
        with self.store._connect() as conn:
            conn.execute(
                "UPDATE source_health_events SET occurred_at = ? WHERE origin_key = ?",
                (old_at, "old-arxiv"),
            )

        summaries = self.store.get_source_health_for_days(7)

        self.assertEqual(set(summaries), {"semantic_scholar"})
        event = summaries["semantic_scholar"]
        self.assertEqual(event["last_task_kind"], "history_omission_scan")
        self.assertEqual(event["last_status"], "failed")
        self.assertIn("429", event["last_error"])
        self.assertNotIn("secret", event["last_error"])
        self.assertNotIn("https://", event["last_error"])

    def test_llm_health_groups_complete_window_by_concrete_model(self):
        self.store.record_llm_health_event("cheap", "fast-model", True)
        self.store.record_llm_health_event(
            "cheap", "fast-model", False, "provider temporarily unavailable"
        )
        self.store.record_llm_health_event("smart", "deep-model", True)

        rows = self.store.get_llm_health_by_model(7)
        by_model = {row["model"]: row for row in rows}

        self.assertEqual(set(by_model), {"fast-model", "deep-model"})
        self.assertEqual(by_model["fast-model"]["events_in_window"], 2)
        self.assertEqual(by_model["fast-model"]["succeeded_in_window"], 1)
        self.assertEqual(by_model["fast-model"]["last_status"], "failed")
        self.assertIn("provider", by_model["fast-model"]["last_error"])

    def test_upgrade_preserves_legacy_health_without_using_current_provider(self):
        path = Path(self._temp_dir.name) / "legacy.db"
        with closing(sqlite3.connect(path)) as conn, conn:
            conn.execute("""
                CREATE TABLE llm_health_events (
                    event_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    role TEXT NOT NULL, model TEXT NOT NULL, status TEXT NOT NULL,
                    error_summary TEXT, occurred_at TEXT NOT NULL
                )
            """)
            conn.execute(
                "INSERT INTO llm_health_events VALUES (1, 'cheap', 'shared', 'failed', 'legacy error', ?)",
                ((datetime.now() - timedelta(days=8)).isoformat(),),
            )
        store = DailyResearchStore(path)
        store.record_llm_health_event(
            "cheap", "shared", True, auth_mode="api_key", provider_id="fixture", connection_fingerprint="a" * 64,
        )

        store = DailyResearchStore(path)
        current, legacy = store.get_llm_health_by_model(None)
        self.assertEqual(store.get_llm_health_by_model(7), [current])
        self.assertEqual(current["provider_id"], "fixture")
        self.assertEqual(legacy["provider_id"], "")
        self.assertEqual(legacy["connection_fingerprint"], "")
        self.assertEqual(legacy["roles"], ["cheap"])
        self.assertEqual(legacy["last_error"], "legacy error")
        self.assertEqual(store.get_llm_health()["cheap"]["events_in_window"], 2)

    def test_llm_health_ranges_exclude_older_status_and_keep_exact_aliases(self):
        alias = "model-" + "a" * 220
        old = (datetime.now() - timedelta(days=8)).isoformat()
        recent = datetime.now().isoformat()
        with self.store._connect() as conn:
            conn.executemany(
                "INSERT INTO llm_health_events(role, model, status, occurred_at, error_summary) "
                "VALUES ('cheap', ?, ?, ?, ?)",
                [(alias, "failed", old, "older failure"), (alias, "failed", recent, "recent failure"),
                 (alias, "succeeded", recent, None), (alias + "-v2", "succeeded", recent, None),
                 ("older-only-error", "failed", old, "older failure"),
                 ("older-only-error", "succeeded", recent, None)],
            )

        rows = self.store.get_llm_health_by_model(7)
        self.assertEqual([row["model"] for row in rows], ["older-only-error", alias + "-v2", alias])
        self.assertIsNone(rows[0]["last_error_at"])
        self.assertEqual(rows[2]["events_in_window"], 2)
        self.assertEqual(rows[2]["last_status"], "succeeded")
        self.assertEqual(rows[2]["last_success_at"], recent)
        self.assertEqual(rows[2]["last_error"], "recent failure")

    def test_source_ranges_merge_normalized_keys_and_use_newest_matching_events(self):
        recent = datetime.now().isoformat()
        old = (datetime.now() - timedelta(days=8)).isoformat()
        with self.store._connect() as conn:
            conn.executemany(
                "INSERT INTO source_health_events(source, status, occurred_at, task_kind, "
                "candidate_count, error_summary) VALUES (?, ?, ?, ?, ?, ?)",
                [("œuvre", "failed", old, "daily", None, "older failure"),
                 ("ŒUVRE", "succeeded", old, "daily", 8, None),
                 ("Œuvre", "succeeded", recent, "daily", 4, None),
                 (" œuvre\u2003", "succeeded", recent, "daily", "invalid count", None),
                 ("\u2003ŒUVRE", "failed", recent, " Trend_Research ", None, "recent failure")],
            )

        window = self.store.get_source_health_for_days(7)
        self.assertEqual(set(window), {"œuvre"})
        summary = window["œuvre"]
        self.assertEqual(summary["last_status"], "failed")
        self.assertEqual(summary["last_task_kind"], "trend_research")
        self.assertEqual(summary["last_error_task_kind"], "trend_research")
        self.assertEqual(summary["last_error"], "recent failure")
        self.assertEqual(summary["scans_in_window"], 3)
        self.assertEqual(summary["succeeded_in_window"], 2)
        self.assertIsNone(summary["last_new_candidates"])
        self.assertEqual(self.store.get_source_health(window=3), window)
        self.assertEqual(self.store.get_source_health_for_days(None)["œuvre"]["scans_in_window"], 5)

    def test_day_windows_count_all_matching_events_beyond_recent_compatibility_limits(self):
        recent = datetime.now().isoformat()
        old = (datetime.now() - timedelta(days=8)).isoformat()
        events = [("succeeded", recent)] * 130 + [("failed", recent)] * 5 + [("failed", old)] * 20
        with self.store._connect() as conn:
            conn.executemany(
                "INSERT INTO llm_health_events(role, model, status, occurred_at) VALUES ('cheap', 'model', ?, ?)",
                events,
            )
            conn.executemany(
                "INSERT INTO source_health_events(source, status, occurred_at) VALUES ('source', ?, ?)",
                events,
            )

        for days, expected_count in ((7, 135), (None, 155)):
            with self.subTest(days=days):
                llm, = self.store.get_llm_health_by_model(days)
                source = self.store.get_source_health_for_days(days)["source"]
                self.assertEqual((llm["events_in_window"], source["scans_in_window"]), (expected_count, expected_count))
                for summary in (llm, source):
                    self.assertEqual(summary["succeeded_in_window"], 130)
                    self.assertAlmostEqual(summary["success_rate"], 130 / expected_count)
                    self.assertEqual(summary["last_error_at"], recent)

    def test_recent_operational_runs_excludes_history_and_supplement_workflows(self):
        daily = self.store.start_run(2, run_kind="daily")
        self.store.complete_run(daily)
        backfill = self.store.start_run(3, run_kind="backfill")
        self.store.fail_run(backfill, "历史日期数据源失败: api_key=hidden")
        self.store.start_run(0, run_kind="legacy_import")
        self.store.start_run(0, run_kind="history_data_repair")
        self.store.start_run(0, run_kind="supplement")

        runs = self.store.get_recent_operational_runs()

        self.assertEqual([row["run_kind"] for row in runs], ["backfill", "daily"])
        self.assertEqual(runs[0]["status"], "failed")
        self.assertNotIn("hidden", runs[0]["error_summary"])

    def test_recent_operational_runs_supports_calendar_windows_without_hiding_rows(self):
        recent_daily = self.store.start_run(2, run_kind="daily")
        self.store.complete_run(recent_daily)
        old_backfill = self.store.start_run(2, run_kind="backfill")
        self.store.complete_run(old_backfill)
        old_started = (datetime.now() - timedelta(days=8)).isoformat()
        with self.store._connect() as conn:
            conn.execute(
                "UPDATE daily_runs SET started_at = ? WHERE run_id = ?",
                (old_started, old_backfill),
            )

        recent = self.store.get_recent_operational_runs(limit=None, days=7)
        complete = self.store.get_recent_operational_runs(limit=None, days=None)

        self.assertEqual([row["run_id"] for row in recent], [recent_daily])
        self.assertEqual({row["run_id"] for row in complete}, {recent_daily, old_backfill})

    def test_operational_run_pages_filter_and_order_tied_timestamps(self):
        recent = datetime.now().isoformat()
        old = (datetime.now() - timedelta(days=10)).isoformat()
        with self.store._connect() as conn:
            conn.executemany(
                "INSERT INTO daily_runs(run_id, started_at, status, run_kind) VALUES (?, ?, 'completed', ?)",
                [(f"tie-{index}", recent, "daily" if index % 2 else "backfill") for index in range(6)]
                + [("history-import", recent, "legacy_import"), ("older-backfill", old, "backfill_run")],
            )

        first = self.store.get_operational_run_page(days=None, offset=0, limit=5)
        last = self.store.get_operational_run_page(days=None, offset=10, limit=5)
        recent_page = self.store.get_operational_run_page(days=7, offset=5, limit=5)
        self.assertEqual((first["total"], last["total"], recent_page["total"]), (7, 7, 6))
        self.assertEqual(last["offset"], 5)
        self.assertEqual(
            [row["run_id"] for row in first["items"] + last["items"]],
            ["tie-5", "tie-4", "tie-3", "tie-2", "tie-1", "tie-0", "older-backfill"],
        )
        self.assertEqual([row["run_id"] for row in recent_page["items"]], ["tie-0"])


if __name__ == "__main__":
    unittest.main()
