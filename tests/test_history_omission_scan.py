"""SQLite omission scan grouping and natural-calendar-week supplement runs."""

import json
import sqlite3
import sys
import tempfile
import unittest
from contextlib import closing
from datetime import date, datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from modes.history_maintenance import _step_result  # noqa: E402
from modes.history_omission_scan import (  # noqa: E402
    HISTORY_OMISSION_SCAN_STATE_KEY,
    _scan_sqlite_history,
    run_history_omission_scan,
)
from sources.base_source import PaperMetadata  # noqa: E402
from utils.daily_research_store import DailyResearchStore  # noqa: E402
from utils.history_maintenance import HISTORY_MAINTENANCE_PARTIAL_EXIT_CODE  # noqa: E402


def _entry(canonical: str, published: str, reason: str = "missed_scan") -> dict:
    return {
        "source": "arxiv",
        "canonical_id": canonical,
        "version": 1,
        "paper_id": f"{canonical}v1",
        "reason": reason,
        "paper_json": {
            "paper_id": f"{canonical}v1",
            "title": f"Paper {canonical}",
            "authors": ["Alice"],
            "abstract": "abstract",
            "published_date": f"{published}T00:00:00",
            "url": f"https://arxiv.org/abs/{canonical}v1",
            "source": "arxiv",
            "pdf_url": f"https://arxiv.org/pdf/{canonical}v1.pdf",
            "canonical_id": canonical,
            "version": 1,
            "categories": [],
        },
    }


class HistoryOmissionScanTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.store = DailyResearchStore(Path(self.temp.name) / "history.db")
        self.store.record_supplement_backlog(
            [
                _entry("2603.10001", "2026-03-02"),  # Monday of first ISO week
                _entry("2603.10002", "2026-03-04"),
                _entry("2603.10003", "2026-03-09"),  # following Monday
                _entry("2603.20001", "2026-03-04", reason="missing_data"),
            ]
        )

    def tearDown(self):
        self.temp.cleanup()

    def _record_delivered(self, source: str, paper_id: str) -> None:
        paper = PaperMetadata(
            paper_id=paper_id,
            title=f"Delivered {paper_id}",
            authors=["Alice"],
            abstract="abstract",
            published_date=datetime(2026, 3, 2, tzinfo=timezone.utc),
            url=f"https://example.test/{paper_id}",
            source=source,
        )
        run_id = self.store.start_run(0, run_kind="legacy_import")
        self.store.import_legacy_paper(
            {
                "source": source,
                "paper_id": paper.paper_id,
                "canonical_id": paper.canonical_id,
                "version": paper.version,
                "paper_json": paper.to_dict(),
                "score_status": "completed",
                "tldr_status": "completed",
                "translation_status": "not_required",
                "analysis_status": "not_required",
                "completed_at": paper.published_date.isoformat(),
                "delivered_at": paper.published_date.isoformat(),
                "delivery_run_id": run_id,
                "report_path": "legacy.html",
            },
            delivered=True,
        )

    def test_sqlite_scan_covers_each_enabled_source(self):
        self._record_delivered("arxiv", "2603.30001v1")
        self._record_delivered("prl", "10.1103/known")

        class _SearchAgent:
            def __init__(self, **_kwargs):
                self.closed = False

            def get_enabled_sources(self):
                return ["arxiv", "prl"]

            def fetch_source_papers_between(self, source, _start, _end, **_kwargs):
                paper_id = "2603.39999v1" if source == "arxiv" else "10.1103/new"
                return [
                    PaperMetadata(
                        paper_id=paper_id,
                        title=f"New {paper_id}",
                        authors=["Bob"],
                        abstract="abstract",
                        published_date=datetime(2026, 3, 2, tzinfo=timezone.utc),
                        url=f"https://example.test/{paper_id}",
                        source=source,
                    )
                ]

            def close(self):
                self.closed = True

        agent = _SearchAgent()
        with patch("sources.search_agent.SearchAgent", return_value=agent):
            summary = _scan_sqlite_history(
                self.store,
                run_id="test-history-scan",
                progress_callback=lambda **_kwargs: None,
            )

        self.assertTrue(agent.closed)
        self.assertEqual(set(summary["sources"]), {"arxiv", "prl"})
        self.assertEqual(summary["missed_found"], 2)
        self.assertEqual(summary["backlog_queued"], 2)
        self.assertEqual(summary["failed_chunks"], 0)

    def test_no_enabled_source_skips_new_scan_without_failing(self):
        """Full legacy repair can run offline while live sources are paused."""
        with patch("modes.history_omission_scan.settings.ENABLED_SOURCES", []), patch(
            "sources.search_agent.SearchAgent"
        ) as search_agent:
            summary = _scan_sqlite_history(
                self.store,
                run_id="test-history-scan",
                progress_callback=lambda **_kwargs: None,
            )

        search_agent.assert_not_called()
        self.assertEqual(summary["failed_chunks"], 0)
        self.assertEqual(summary["sources"], {})
        self.assertTrue(summary["skipped_no_enabled_sources"])
        self.assertIn("未启用数据源", summary["skipped_reason"])

    def test_one_source_failure_does_not_hide_other_source_results(self):
        self._record_delivered("arxiv", "2603.30001v1")
        self._record_delivered("prl", "10.1103/known")

        class _SearchAgent:
            def __init__(self, **_kwargs):
                pass

            def get_enabled_sources(self):
                return ["arxiv", "prl"]

            def fetch_source_papers_between(self, source, _start, _end, **_kwargs):
                if source == "prl":
                    raise RuntimeError("OpenAlex unavailable")
                return [
                    PaperMetadata(
                        paper_id="2603.39999v1",
                        title="New arXiv",
                        authors=["Bob"],
                        abstract="abstract",
                        published_date=datetime(2026, 3, 2, tzinfo=timezone.utc),
                        url="https://arxiv.org/abs/2603.39999v1",
                        source="arxiv",
                    )
                ]

            def close(self):
                pass

        with patch("sources.search_agent.SearchAgent", _SearchAgent):
            summary = _scan_sqlite_history(
                self.store,
                run_id="test-history-scan",
                progress_callback=lambda **_kwargs: None,
            )

        self.assertEqual(summary["sources"]["arxiv"]["missed_found"], 1)
        self.assertEqual(summary["sources"]["prl"]["failed_chunks"], 1)
        self.assertEqual(summary["missed_found"], 1)
        self.assertEqual(summary["failed_chunks"], 1)
        self.assertTrue(any(error.startswith("prl:") for error in summary["errors"]))

    def test_groups_only_pending_missed_rows_by_iso_week(self):
        self.assertEqual(
            self.store.missed_scan_week_groups(),
            {
                datetime(2026, 3, 2).date(): 2,
                datetime(2026, 3, 9).date(): 1,
            },
        )

    def test_migrated_backlog_dates_preserve_legacy_fields_and_avoid_json_reads(self):
        db_path = Path(self.temp.name) / "legacy.db"
        with closing(sqlite3.connect(db_path)) as conn, conn:
            conn.execute("""
                CREATE TABLE supplement_backlog (
                    backlog_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    source TEXT NOT NULL, canonical_id TEXT NOT NULL,
                    version INTEGER NOT NULL DEFAULT 0, paper_id TEXT,
                    reason TEXT NOT NULL, detail TEXT, paper_json TEXT,
                    status TEXT NOT NULL DEFAULT 'pending', created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL, resolved_run_id TEXT,
                    UNIQUE(source, canonical_id, version)
                )
            """)
            legacy = [
                ("2603.41001", {"source_date": "2026-03-02T23:00:00-05:00",
                                "published_date": "2026-03-09"}, "pending"),
                ("2603.41002", {"source_date": "invalid",
                                "published_date": "2026-03-09T00:13:00Z"}, "failed"),
                ("2603.41003", "{broken JSON", "pending"),
                ("2603.41004", ["2026-03-02"], "pending"),
                ("2603.41005", {"published_date": "2026-02-30"}, "pending"),
                ("2603.41006", None, "skipped"),
            ]
            for i, (canonical_id, payload, status) in enumerate(legacy, start=1):
                created_at = f"2026-03-0{i}T00:00:00"
                raw = json.dumps(payload) if isinstance(payload, (dict, list)) else payload
                conn.execute(
                    """
                    INSERT INTO supplement_backlog (
                        source, canonical_id, version, paper_id, reason,
                        paper_json, status, created_at, updated_at
                    ) VALUES ('arxiv', ?, 1, ?, 'missed_scan', ?, ?, ?, ?)
                    """,
                    (canonical_id, f"{canonical_id}v1", raw, status, created_at, created_at),
                )

        store = DailyResearchStore(db_path)
        with patch("utils.daily_research_store.json.loads", side_effect=AssertionError("parsed JSON")):
            self.assertEqual(store.missed_scan_backlog_state(), (
                {date(2026, 3, 2): 1, date(2026, 3, 9): 1}, 3,
            ))
            self.assertEqual(
                store.supplement_backlog_summary(
                    reasons={"missed_scan"}, published_from="2026-03-02", published_to="2026-03-08"
                ),
                {
                    "breakdown": {"missed_scan": {"pending": 1}},
                    "pending": 1,
                    "oldest_pending_at": "2026-03-01T00:00:00",
                },
            )
        with patch.object(
            DailyResearchStore, "_migrate_supplement_backlog_day",
            side_effect=AssertionError("reran the migration"),
        ):
            reopened = DailyResearchStore(db_path)
        rows = reopened.claim_supplement_backlog(1, published_from="2026-03-09")
        self.assertEqual([row["canonical_id"] for row in rows], ["2603.41002"])
        reopened.record_supplement_backlog([{
            "source": "arxiv", "canonical_id": "2603.41002", "version": 1,
            "reason": "missed_scan", "detail": "Updated without new metadata",
        }])
        self.assertEqual(reopened.missed_scan_backlog_state(), (
            {date(2026, 3, 2): 1, date(2026, 3, 9): 1}, 3,
        ))

    def test_backlog_pages_are_bounded_and_keep_position_after_resolving_rows(self):
        store = DailyResearchStore(Path(self.temp.name) / "paged.db")
        entries = [_entry(f"2603.{n:05d}", "2026-03-02") for n in range(1, 122)]
        store.record_supplement_backlog(entries)
        pages = store.supplement_backlog_pages(
            reasons={"missed_scan"}, published_from=date(2026, 3, 2)
        )

        with patch("utils.daily_research_store.json.loads", wraps=json.loads) as decode:
            first = next(pages)
            self.assertEqual(len(first), 50)
            self.assertEqual(decode.call_count, 50)
            store.resolve_supplement_backlog(
                "first-page", [("arxiv", row["canonical_id"], 1) for row in first],
                status="delivered",
            )
            remaining = [row["canonical_id"] for page in pages for row in page]
            self.assertEqual(decode.call_count, len(entries))

        self.assertEqual(remaining, [entry["canonical_id"] for entry in entries[50:]])

    def test_undated_rows_produce_partial_receipt_without_generating_a_report(self):
        store = DailyResearchStore(Path(self.temp.name) / "undated.db")
        undated = _entry("2603.40001", "invalid")
        missing = _entry("2603.40002", "invalid")
        del missing["paper_json"]
        store.record_supplement_backlog([undated, missing])
        store.resolve_supplement_backlog(
            "previous-run", [("arxiv", "2603.40002", 1)], status="failed"
        )

        pipeline_factory = Mock()
        with (
            patch("modes.history_omission_scan.settings.ENABLE_NOTIFICATIONS", True),
            patch("modes.history_omission_scan._scan_sqlite_history", return_value={}),
            patch("modes.history_omission_scan.NotifierAgent") as notifier,
        ):
            exit_code, _, summary = run_history_omission_scan(
                store=store, pipeline_factory=pipeline_factory
            )

        pipeline_factory.assert_not_called()
        self.assertEqual(exit_code, HISTORY_MAINTENANCE_PARTIAL_EXIT_CODE)
        self.assertEqual(summary["weeks"], [])
        self.assertEqual(summary["pending_after"], 2)
        self.assertEqual(summary["unresolved_dates"], 2)
        self.assertIn("2 篇遗漏论文日期待补", summary["issues"][0])
        self.assertEqual(_step_result(exit_code, summary), {
            "state": "partial", "issue": summary["issues"][0],
        })
        self.assertEqual(json.loads(store.get_app_state(HISTORY_OMISSION_SCAN_STATE_KEY)), summary)
        notification = notifier.return_value.enqueue_workflow_result.call_args.args[2]
        self.assertTrue(notification.partial)
        self.assertEqual(notification.summary["日期待补"], 2)
        self.assertEqual(store.supplement_backlog_summary()["breakdown"], {
            "missed_scan": {"pending": 1, "failed": 1},
        })

    def test_runs_each_week_in_capped_batches_with_sunday_report_dates(self):
        calls = []

        class _Pipeline:
            def run(self, **kwargs):
                calls.append(kwargs)
                rows = self_store.claim_supplement_backlog(
                    1,
                    reasons=kwargs["supplement_reasons"],
                    published_from=kwargs["supplement_week_start"],
                    published_to=kwargs["supplement_week_end"],
                )
                assert rows
                row = rows[0]
                self_store.resolve_supplement_backlog(
                    "fake-supplement",
                    [(row["source"], row["canonical_id"], row["version"])],
                    status="delivered",
                )
                return SimpleNamespace(
                    success=True,
                    interrupted=False,
                    total_papers_fetched=1,
                    report_paths={"arxiv_html": f"{row['canonical_id']}.html"},
                )

        # The nested fake class gets no direct store argument; bind the test
        # store as a local rather than depending on any global database path.
        self_store = self.store
        with patch(
            "modes.history_omission_scan._scan_sqlite_history",
            return_value={
                "range_start": "2026-03-02",
                "range_end": "2026-03-09",
                "papers_scanned": 3,
                "missed_found": 0,
                "failed_chunks": 0,
                "errors": [],
            },
        ):
            exit_code, _run_id, summary = run_history_omission_scan(
                store=self.store,
                notify=False,
                pipeline_factory=_Pipeline,
            )

        self.assertEqual(exit_code, 0)
        self.assertEqual(len(calls), 3)
        self.assertEqual(
            [call["supplement_week_start"].isoformat() for call in calls],
            ["2026-03-02", "2026-03-02", "2026-03-09"],
        )
        self.assertEqual(
            [call["report_timestamp"].date().isoformat() for call in calls],
            ["2026-03-08", "2026-03-08", "2026-03-15"],
        )
        self.assertEqual(summary["pending_after"], 0)
        self.assertEqual([week["batches"] for week in summary["weeks"]], [2, 1])
        # A non-omission compatibility repair must stay for its separate flow.
        pending = self.store.supplement_backlog_summary(reasons={"missing_data"})
        self.assertEqual(pending["pending"], 1)

    def test_history_maintenance_limit_bounds_all_omission_batches(self):
        calls = []

        class _Pipeline:
            def run(self, **kwargs):
                calls.append(kwargs)
                rows = self_store.claim_supplement_backlog(
                    kwargs["paper_limit"],
                    reasons=kwargs["supplement_reasons"],
                    published_from=kwargs["supplement_week_start"],
                    published_to=kwargs["supplement_week_end"],
                )
                self_store.resolve_supplement_backlog(
                    "fake-supplement",
                    [(row["source"], row["canonical_id"], row["version"]) for row in rows],
                    status="delivered",
                )
                return SimpleNamespace(
                    success=True,
                    interrupted=False,
                    total_papers_fetched=len(rows),
                    report_paths={},
                )

        self_store = self.store
        with patch(
            "modes.history_omission_scan._scan_sqlite_history",
            return_value={
                "range_start": "2026-03-02",
                "range_end": "2026-03-09",
                "papers_scanned": 3,
                "missed_found": 0,
                "failed_chunks": 0,
                "errors": [],
            },
        ):
            exit_code, _run_id, summary = run_history_omission_scan(
                store=self.store,
                notify=False,
                pipeline_factory=_Pipeline,
                paper_limit=2,
            )

        self.assertEqual(exit_code, 0)
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]["paper_limit"], 2)
        self.assertEqual(summary["processed"], 2)
        self.assertTrue(summary["deferred_by_limit"])
        self.assertEqual(summary["pending_after"], 1)

    def test_failed_supplement_batch_marks_scan_run_failed(self):
        class _FailingPipeline:
            def run(self, **_kwargs):
                return SimpleNamespace(
                    success=False,
                    interrupted=False,
                    total_papers_fetched=0,
                    report_paths={},
                    error_message="supplement LLM request failed",
                )

        with patch(
            "modes.history_omission_scan._scan_sqlite_history",
            return_value={
                "range_start": "2026-03-02",
                "range_end": "2026-03-09",
                "papers_scanned": 3,
                "missed_found": 0,
                "failed_chunks": 0,
                "errors": [],
            },
        ):
            exit_code, run_id, summary = run_history_omission_scan(
                store=self.store,
                notify=False,
                pipeline_factory=_FailingPipeline,
            )

        self.assertEqual(exit_code, 1)
        self.assertTrue(summary["issues"])
        self.assertGreater(summary["pending_after"], 0)
        with self.store._connect() as conn:
            row = conn.execute(
                "SELECT status, error FROM daily_runs WHERE run_id = ?", (run_id,)
            ).fetchone()
        self.assertEqual(row["status"], "failed")
        self.assertIn("有步骤未完成", row["error"])



    def test_week_pipeline_exception_is_isolated_so_later_weeks_continue(self):
        import tempfile
        from types import SimpleNamespace
        from datetime import date
        from utils.daily_research_store import DailyResearchStore

        with tempfile.TemporaryDirectory() as tmpdir:
            store = DailyResearchStore(Path(tmpdir) / "state.db")
            store.record_supplement_backlog(
                [
                    _entry("2601.00001", "2026-01-05"),
                    _entry("2601.00002", "2026-01-12"),
                ]
            )
            seen_weeks = []

            class _FakePipeline:
                def run(self, **kwargs):
                    ws = kwargs["supplement_week_start"]
                    seen_weeks.append(ws)
                    if ws == date(2026, 1, 5):
                        raise RuntimeError("week 1 transient crash")
                    store.resolve_supplement_backlog(
                        "fake-run", [("arxiv", "2601.00002", 1)], status="delivered"
                    )
                    return SimpleNamespace(
                        success=True, interrupted=False, total_papers_fetched=1, report_paths={}
                    )

            with patch("modes.history_omission_scan._scan_sqlite_history", return_value={"errors": [], "failed_chunks": 0}):
                code, _, summary = run_history_omission_scan(
                    store=store, notify=False, pipeline_factory=_FakePipeline
                )

            self.assertEqual(seen_weeks, [date(2026, 1, 5), date(2026, 1, 12)])
            states = {w["week_start"]: w["state"] for w in summary["weeks"]}
            self.assertEqual(states["2026-01-05"], "failed")
            self.assertEqual(states["2026-01-12"], "completed")
            self.assertNotEqual(code, 0)
            store.close()

if __name__ == "__main__":
    unittest.main()
