"""Trend runs retain independent artifacts and publish complete files."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from datetime import date, datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from starlette.testclient import TestClient

from config import settings
from modern_webui import app as modern_app
from modern_webui import backend
from report.trend import reporter as trend_reporter
from report.trend.reporter import TrendReporter


class TrendReportIdentityTests(unittest.TestCase):
    def setUp(self):
        self.context = ExitStack()
        self.addCleanup(self.context.close)
        self.directory = Path(self.context.enter_context(tempfile.TemporaryDirectory()))
        self.root = self.directory / "reports"
        config = SimpleNamespace(
            model_name="synthetic-model", api_key="synthetic-key-never-persist",
            base_url="https://synthetic-provider.example.test/v1", temperature=0.3,
            parameter_mode="auto", reasoning_effort="medium", auth_mode="api_key",
        )
        for name, value in {
            "RESEARCH_REPORTS_DIR": self.root / "trend_research",
            "RESEARCH_OUTPUT_FORMATS": ["html", "markdown"],
            "RESEARCH_ANALYSIS_PROMPT": "synthetic private research instruction",
            "CHEAP_LLM": config, "SMART_LLM": config,
        }.items():
            self.context.enter_context(patch.object(settings, name, value))
        self.reporter = TrendReporter()

    def render(self, **overrides):
        request = {
            "papers": [], "tldrs": {}, "trend_analysis": {"comprehensive_analysis": "Synthetic analysis."},
            "keywords": ["synthetic"], "date_from": date(2026, 1, 1), "date_to": date(2026, 1, 2),
            "categories": ["cs.AI"], "max_results": 5,
        }
        request.update(overrides)
        return self.reporter.render(**request)

    @staticmethod
    def metadata(paths):
        return json.loads(paths["metadata"].read_text(encoding="utf-8"))

    def test_repeated_runs_keep_distinct_paths_with_the_same_request_identity(self):
        first = self.render()
        first_contents = {kind: path.read_bytes() for kind, path in first.items()}
        second = self.render()
        first_meta, second_meta = self.metadata(first), self.metadata(second)
        self.assertEqual(first_meta["request_fingerprint"], second_meta["request_fingerprint"])
        self.assertNotEqual(first_meta["run_id"], second_meta["run_id"])
        self.assertEqual(first_meta["categories"], ["cs.AI"])
        self.assertEqual(first_meta["max_results"], 5)
        for kind in first:
            self.assertNotEqual(first[kind], second[kind])
            self.assertEqual(first[kind].read_bytes(), first_contents[kind])
        encoded = first["metadata"].read_text(encoding="utf-8")
        self.assertNotIn(settings.RESEARCH_ANALYSIS_PROMPT, encoded)
        self.assertNotIn(settings.CHEAP_LLM.api_key, encoded)
        self.assertNotIn(settings.CHEAP_LLM.base_url, encoded)

    def test_request_identity_includes_search_and_analysis_parameters(self):
        baseline = self.metadata(self.render())["request_fingerprint"]
        variations = [
            {"categories": ["cs.LG"]}, {"max_results": 4}, {"sort_order": "descending"},
            {"keywords": ["other synthetic"]}, {"date_to": date(2026, 1, 3)},
        ]
        for change in variations:
            with self.subTest(change=change):
                self.assertNotEqual(self.metadata(self.render(**change))["request_fingerprint"], baseline)
        for name, value in (
            ("RESEARCH_ANALYSIS_PROMPT", "a different synthetic instruction"),
            ("RESEARCH_GENERATE_TLDR", not settings.RESEARCH_GENERATE_TLDR),
        ):
            with self.subTest(setting=name), patch.object(settings, name, value):
                self.assertNotEqual(self.metadata(self.render())["request_fingerprint"], baseline)

    def test_simultaneous_runs_with_the_same_timestamp_do_not_overwrite_each_other(self):
        with patch.object(trend_reporter, "datetime") as clock:
            clock.now.return_value = datetime(2026, 11, 6, 12, 0, 0)
            with ThreadPoolExecutor(max_workers=4) as executor:
                runs = list(executor.map(
                    lambda index: self.render(trend_analysis={"comprehensive_analysis": f"Synthetic run {index}."}),
                    range(8),
                ))
        for kind in ("html", "markdown", "metadata"):
            self.assertEqual(len({paths[kind] for paths in runs}), 8)
        self.assertEqual(len({self.metadata(paths)["request_fingerprint"] for paths in runs}), 1)
        for index, paths in enumerate(runs):
            for kind in ("html", "markdown"):
                self.assertIn(f"Synthetic run {index}.", paths[kind].read_text(encoding="utf-8"))

    def test_all_three_artifacts_are_complete_before_atomic_publication(self):
        publish = os.replace
        published = []

        def inspect_and_publish(source, target):
            source, target = Path(source), Path(target)
            self.assertEqual(source.parent, target.parent)
            self.assertEqual(source.suffix, ".tmp")
            self.assertFalse(target.exists())
            content = source.read_text(encoding="utf-8")
            if target.suffix == ".html":
                self.assertTrue(content.endswith("</body></html>"))
            elif target.suffix == ".json":
                self.assertIn("request_fingerprint", json.loads(content))
            else:
                self.assertIn("Synthetic analysis.", content)
            published.append(target.suffix)
            return publish(source, target)

        with patch.object(trend_reporter.os, "replace", side_effect=inspect_and_publish):
            self.render()
        self.assertCountEqual(published, [".md", ".html", ".json"])
        self.assertEqual(list(self.root.rglob("*.tmp")), [])

    def test_failed_atomic_write_preserves_previous_contents_and_removes_temporary_file(self):
        for failure in ("fsync", "replace"):
            for previous in (None, "previous complete report"):
                with self.subTest(failure=failure, previous=previous):
                    destination = self.directory / f"{failure}-{previous is not None}.html"
                    if previous is not None:
                        destination.write_text(previous, encoding="utf-8")
                    with patch.object(trend_reporter.os, failure, side_effect=OSError("synthetic write failure")):
                        with self.assertRaisesRegex(OSError, "synthetic write failure"):
                            self.reporter._write_text_atomic(destination, "new complete report")
                    if previous is None:
                        self.assertFalse(destination.exists())
                    else:
                        self.assertEqual(destination.read_text(encoding="utf-8"), previous)
                    self.assertEqual(list(self.directory.glob("*.tmp")), [])

    def test_http_report_browser_lists_and_opens_every_run_with_readable_labels(self):
        runs = [self.render(), self.render(categories=["cs.LG"])]
        with (
            patch.object(modern_app, "read_env", return_value={"WEBUI_AUTH_ENABLED": "false"}),
            patch.object(backend, "configured_reports_dir", return_value=self.root),
            patch.object(backend, "open_store", return_value=None),
            patch.object(backend, "_report_source_labels", return_value={}),
            TestClient(modern_app.app) as client,
        ):
            response = client.get("/api/reports")
            self.assertEqual(response.status_code, 200)
            rows = response.json()["trend"]
            self.assertEqual(len(rows), 2)
            self.assertEqual(len({row["label"] for row in rows}), 2)
            for row in rows:
                self.assertIn("2026-01-01 → 2026-01-02", row["label"])
                self.assertEqual(row["metadata"]["total_papers"], 0)
                for paths in runs:
                    self.assertNotIn(self.metadata(paths)["run_id"], row["label"])
                artifact = client.get(f"/api/reports/{row['id']}/file")
                self.assertEqual(artifact.status_code, 200)
                self.assertIn("Synthetic analysis.", artifact.text)
        self.assertEqual(
            backend._report_label(Path("2025-01-01_2025-01-02.html"), "trend"),
            "2025-01-01 → 2025-01-02",
        )


if __name__ == "__main__":
    unittest.main()
