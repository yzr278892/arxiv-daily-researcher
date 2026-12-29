"""Tests for the archived-report HTTP -> HTTPS maintenance task."""

import os
import stat
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from modes.history_url_repair import (  # noqa: E402
    repair_report_links,
    run_history_url_repair,
)
from utils.daily_research_store import DailyResearchStore  # noqa: E402


class LinkRewriteTests(unittest.TestCase):
    def test_only_link_targets_are_upgraded(self):
        source = """<a href="http://example.test/a">A</a>
<a href='http://example.test/b'>B</a>
<a href=http://example.test/c>C</a>
<div data-href="http://example.test/keep"></div>
<img src="http://example.test/image.png">

[one](http://example.test/one)
[two](<http://example.test/two>)
[ref]: http://example.test/ref
<http://example.test/auto>
plain http://example.test/plain
"""
        updated, changed = repair_report_links(source)

        self.assertEqual(changed, 7)
        self.assertIn('href="https://example.test/a"', updated)
        self.assertIn("href='https://example.test/b'", updated)
        self.assertIn("href=https://example.test/c", updated)
        self.assertIn('data-href="http://example.test/keep"', updated)
        self.assertIn('src="http://example.test/image.png"', updated)
        self.assertIn("[one](https://example.test/one)", updated)
        self.assertIn("[two](<https://example.test/two>)", updated)
        self.assertIn("[ref]: https://example.test/ref", updated)
        self.assertIn("<https://example.test/auto>", updated)
        self.assertIn("plain http://example.test/plain", updated)
        self.assertNotIn('<a href="http://', updated)
        self.assertNotIn("<a href='http://", updated)
        self.assertNotIn("](http://", updated)

    def test_repair_is_idempotent(self):
        updated, changed = repair_report_links(
            '<a href="http://example.test/a">A</a>'
        )
        self.assertEqual(changed, 1)
        repaired, second = repair_report_links(updated)
        self.assertEqual(second, 0)
        self.assertEqual(repaired, updated)


class RepairTaskTests(unittest.TestCase):
    def test_task_updates_nested_reports_and_preserves_mode(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir) / "reports"
            nested = root / "daily_research" / "html" / "arxiv"
            nested.mkdir(parents=True)
            html = nested / "ARXIV_Report_2026-01-02_03-04-05.html"
            html.write_text(
                '<a href="http://export.arxiv.org/abs/2501.12345v1">Paper</a>',
                encoding="utf-8",
            )
            if os.name == "posix":
                html.chmod(0o640)
            markdown = root / "trend_research" / "markdown"
            markdown.mkdir(parents=True)
            md = markdown / "report.md"
            md.write_text(
                "[paper](http://arxiv.org/abs/2501.12345v1)", encoding="utf-8"
            )
            (root / "manifest").mkdir()
            (root / "manifest" / "manifest.json").write_text(
                '{"url": "http://arxiv.org/abs/2501.12345v1"}', encoding="utf-8"
            )

            store = DailyResearchStore(Path(temp_dir) / "test.db")
            exit_code, run_id, summary = run_history_url_repair(
                store=store, notify=False, reports_dir=root
            )

            self.assertEqual(exit_code, 0)
            self.assertTrue(run_id)
            self.assertEqual(summary["scanned_files"], 2)
            self.assertEqual(summary["changed_files"], 2)
            self.assertEqual(summary["changed_links"], 2)
            self.assertIn(
                "https://export.arxiv.org/abs/2501.12345v1",
                html.read_text(encoding="utf-8"),
            )
            self.assertIn(
                "https://arxiv.org/abs/2501.12345v1",
                md.read_text(encoding="utf-8"),
            )
            if os.name == "posix":
                self.assertEqual(stat.S_IMODE(html.stat().st_mode), 0o640)
            self.assertEqual(
                (root / "manifest" / "manifest.json").read_text(encoding="utf-8"),
                '{"url": "http://arxiv.org/abs/2501.12345v1"}',
            )

            second_code, _, second_summary = run_history_url_repair(
                store=store, notify=False, reports_dir=root
            )
            self.assertEqual(second_code, 0)
            self.assertEqual(second_summary["changed_files"], 0)
            self.assertEqual(second_summary["changed_links"], 0)

    def test_unreadable_report_is_reported_and_can_be_retried(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir) / "reports"
            root.mkdir()
            broken = root / "broken.html"
            broken.write_bytes(b"\xff\xfe<a href=\"http://example.test/a\">A</a>")

            store = DailyResearchStore(Path(temp_dir) / "test.db")
            exit_code, _, summary = run_history_url_repair(
                store=store, notify=False, reports_dir=root
            )

            self.assertEqual(exit_code, 1)
            self.assertEqual(summary["changed_files"], 0)
            self.assertTrue(summary["issues"])
            self.assertIn("broken.html", str(summary["issues"][0]))


if __name__ == "__main__":
    unittest.main()
