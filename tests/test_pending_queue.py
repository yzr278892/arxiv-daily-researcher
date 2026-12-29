"""Deterministic retry rotation without starving newly queued papers."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from sources.base_source import PaperMetadata  # noqa: E402
from utils.daily_research_store import DailyResearchStore  # noqa: E402


def paper(number):
    paper_id = f"2610.{number:05d}v1"
    return PaperMetadata(
        paper_id=paper_id, title=f"Synthetic queue paper {number}",
        authors=["Test Author"], abstract="Synthetic queue regression input.",
        published_date=datetime(2026, 10, 20, tzinfo=timezone.utc),
        url=f"https://arxiv.org/abs/{paper_id}", source="arxiv",
    )


class PendingQueueRotationTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.store = DailyResearchStore(Path(self.temporary.name) / "daily.db")
        self.run_id = self.store.start_run(0)

    def fail(self, items):
        for item in items:
            self.store.update_error(
                self.run_id, "arxiv", item.paper_id,
                "Synthetic paper-specific failure", stage="analysis",
            )

    def test_first_retry_keeps_priority_then_fresh_work_receives_capacity(self):
        papers = [paper(number) for number in range(1, 9)]
        self.store.register_paper_candidates(self.run_id, {"arxiv": papers})
        self.fail(papers[:5])

        first, first_total = self.store.select_pending_papers(["arxiv"], limit=5)
        self.assertEqual([item.paper_id for item in first["arxiv"]], [item.paper_id for item in papers[:5]])
        self.assertEqual(first_total, 8)
        self.fail(first["arxiv"])

        second, second_total = self.store.select_pending_papers(["arxiv"], limit=5)
        self.assertEqual([item.paper_id for item in second["arxiv"][:3]], [item.paper_id for item in papers[5:]])
        self.assertEqual(second_total, 8)
        self.assertEqual(len(second["arxiv"]), 5)

        for item in papers[5:]:
            self.store.mark_completed(self.run_id, "arxiv", item.paper_id)
        remaining, remaining_total = self.store.select_pending_papers(["arxiv"], limit=0)
        self.assertEqual(remaining_total, 5)
        self.assertEqual({item.paper_id for item in remaining["arxiv"]}, {item.paper_id for item in papers[:5]})

    def test_an_all_failed_queue_rotates_before_repeating_the_same_papers(self):
        papers = [paper(number) for number in range(1, 7)]
        self.store.register_paper_candidates(self.run_id, {"arxiv": papers})
        self.fail(papers)
        attempted = []

        for _ in range(3):
            selected, total = self.store.select_pending_papers(["arxiv"], limit=2)
            self.assertEqual(total, 6)
            attempted.extend(item.paper_id for item in selected["arxiv"])
            self.fail(selected["arxiv"])

        self.assertEqual(attempted, [item.paper_id for item in papers])
        fourth, _ = self.store.select_pending_papers(["arxiv"], limit=2)
        self.assertEqual([item.paper_id for item in fourth["arxiv"]], [item.paper_id for item in papers[:2]])


class PendingQueuePagingTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.store = DailyResearchStore(Path(self.temporary.name) / "daily.db")
        self.run_id = self.store.start_run(0)

    def test_large_queue_only_hydrates_the_selected_five_papers(self):
        papers = [paper(number) for number in range(1, 401)]
        self.store.register_paper_candidates(self.run_id, {"arxiv": papers})

        with patch.object(PaperMetadata, "from_dict", wraps=PaperMetadata.from_dict) as restore:
            selected, total = self.store.select_pending_papers(["arxiv"], limit=5)

        self.assertEqual(total, 400)
        self.assertEqual(restore.call_count, 5)
        self.assertEqual([item.paper_id for item in selected["arxiv"]], [item.paper_id for item in papers[:5]])

    def test_count_and_selection_share_a_snapshot_during_concurrent_registration(self):
        papers = [paper(1), paper(2)]
        self.store.register_paper_candidates(self.run_id, {"arxiv": papers})
        writer = DailyResearchStore(self.store.db_path)
        inserted = False

        def timestamp(value):
            nonlocal inserted
            self.assertIsInstance(value, str)
            self.assertLess(len(value), 64)  # The UDF receives a timestamp, not paper JSON.
            if not inserted:
                inserted = True
                writer.register_paper_candidates(self.run_id, {"arxiv": [paper(3)]})
            return DailyResearchStore._pending_timestamp(value)

        with patch.object(self.store, "_pending_timestamp", side_effect=timestamp):
            selected, total = self.store.select_pending_papers(["arxiv"], limit=0)

        self.assertTrue(inserted)
        self.assertEqual(total, 2)
        self.assertEqual(len(selected["arxiv"]), 2)
        self.assertEqual(self.store.select_pending_papers(["arxiv"], limit=0)[1], 3)

    def test_enabled_sources_and_backfill_dates_keep_independent_counts(self):
        journal = PaperMetadata(
            paper_id="10.1000/queue-example", doi="10.1000/queue-example", source="prl",
            title="Synthetic journal paper", authors=[], abstract="Synthetic abstract.",
            published_date=datetime(2026, 10, 20, tzinfo=timezone.utc),
            url="https://example.test/paper",
        )
        self.store.register_paper_candidates(self.run_id, {"arxiv": [paper(1), paper(2)], "prl": [journal]})
        self.store.register_paper_candidates(
            self.run_id, {"arxiv": [paper(3)]}, queue_scope="backfill", backfill_target_date="2026-10-20"
        )
        self.store.register_paper_candidates(
            self.run_id, {"arxiv": [paper(4)]}, queue_scope="backfill", backfill_target_date="2026-10-21"
        )

        daily, total = self.store.select_pending_papers(["arxiv", "prl"], limit=5)
        self.assertEqual(total, 3)
        self.assertEqual({source: len(items) for source, items in daily.items()}, {"arxiv": 2, "prl": 1})
        self.assertEqual(self.store.select_pending_papers(["arxiv"], limit=1)[1], 2)
        backfill, count = self.store.select_pending_papers(
            ["arxiv", "prl"], limit=5, queue_scope="backfill", backfill_target_date="2026-10-20"
        )
        self.assertEqual(count, 1)
        self.assertEqual(backfill["arxiv"][0].paper_id, paper(3).paper_id)

    @unittest.skipUnless(hasattr(time, "tzset"), "explicit local timezone fixture needs tzset")
    def test_microseconds_and_local_utc_timestamps_keep_the_existing_order(self):
        papers = [paper(number) for number in range(1, 5)]
        self.store.register_paper_candidates(self.run_id, {"arxiv": papers})
        first_seen = (
            "2026-10-20T08:00:00.000002+08:00",
            "2026-10-20T00:00:00.000001Z",
            "2026-10-20T08:00:00.000003",
            "2026-10-20T00:00:00.000002+00:00",
        )
        with self.store._connect() as connection:
            for index, item in enumerate(papers):
                payload = item.to_dict()
                if index == 0:
                    payload["published_date"] = "2026-10-19T00:00:00.000002+00:00"
                elif index == 3:
                    payload["published_date"] = " 2026-10-19T08:00:00.000001+08:00 "
                connection.execute(
                    "UPDATE daily_papers SET first_seen_at = ?, paper_json = ? WHERE source = ? AND paper_id = ?",
                    (first_seen[index], json.dumps(payload), "arxiv", item.paper_id),
                )
        try:
            with patch.dict(os.environ, {"TZ": "Asia/Shanghai"}):
                time.tzset()
                selected, total = self.store.select_pending_papers(["arxiv"], limit=0)
        finally:
            time.tzset()

        self.assertEqual(total, 4)
        self.assertEqual([item.paper_id for item in selected["arxiv"]], [paper(i).paper_id for i in (2, 4, 1, 3)])

    def test_bad_metadata_outside_the_page_stays_pending_and_fails_when_selected(self):
        papers = [paper(number) for number in range(1, 5)]
        self.store.register_paper_candidates(self.run_id, {"arxiv": papers})
        with self.store._connect() as connection:
            connection.execute("UPDATE daily_papers SET paper_json = ? WHERE paper_id = ?", ("invalid json", papers[-1].paper_id))

        selected, total = self.store.select_pending_papers(["arxiv"], limit=2)
        self.assertEqual(total, 4)
        self.assertEqual(len(selected["arxiv"]), 2)
        for item in papers[:2]:
            self.store.mark_completed(self.run_id, "arxiv", item.paper_id)
        with self.assertRaisesRegex(RuntimeError, "元数据损坏"):
            self.store.select_pending_papers(["arxiv"], limit=2)

    def test_selected_metadata_identity_mismatch_still_stops_delivery(self):
        item = paper(1)
        self.store.register_paper_candidates(self.run_id, {"arxiv": [item]})
        changed = item.to_dict()
        changed["paper_id"] = paper(2).paper_id
        with self.store._connect() as connection:
            connection.execute("UPDATE daily_papers SET paper_json = ? WHERE paper_id = ?", (json.dumps(changed), item.paper_id))

        with self.assertRaisesRegex(RuntimeError, "身份不一致"):
            self.store.select_pending_papers(["arxiv"], limit=1)

    def test_duplicate_identity_outside_the_page_is_detected_without_hydration(self):
        papers = [paper(number) for number in range(1, 11)]
        self.store.register_paper_candidates(self.run_id, {"arxiv": papers})
        with self.store._connect() as connection:
            connection.execute(
                "UPDATE daily_papers SET canonical_id = ?, version = ? WHERE paper_id = ?",
                (papers[0].canonical_id, papers[0].version, papers[-1].paper_id),
            )

        with patch.object(PaperMetadata, "from_dict", wraps=PaperMetadata.from_dict) as restore:
            with self.assertRaisesRegex(RuntimeError, "重复论文版本"):
                self.store.select_pending_papers(["arxiv"], limit=5)
        restore.assert_not_called()


if __name__ == "__main__":
    unittest.main()
