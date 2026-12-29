"""Trend keywords stay useful search terms and never become filesystem paths."""

import io
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from config import settings
from modes import trend_research
from report.trend.reporter import TrendReporter, _keyword_slug, _report_path
from utils.trend_request import TrendRequestValidationError, validate_trend_keywords
from utils.webui_trigger import TriggerValidationError, build_trigger_payload


class TrendReportPathTests(unittest.TestCase):
    def render(self, root, keywords):
        with (
            patch.object(settings, "RESEARCH_REPORTS_DIR", root),
            patch.object(settings, "RESEARCH_OUTPUT_FORMATS", ["html", "markdown"]),
        ):
            return TrendReporter().render(
                papers=[], tldrs={}, trend_analysis={}, keywords=keywords,
                date_from=date(2026, 1, 1), date_to=date(2026, 1, 2),
            )

    def test_invalid_keywords_are_rejected_by_trigger_and_report_entrypoints(self):
        invalid = [
            ["../../escaped"], ["/absolute/path"], [r"C:\absolute\path"],
            [r"..\escaped"], ["．．/escaped"], ["x" * 501], ["x\x00y"],
            ["x\ny"], ["x\ud800y"], ["--mode"], ["-other"], ["..."], [""], [],
        ]
        for keywords in invalid:
            with self.subTest(keywords=repr(keywords)):
                with self.assertRaises(TriggerValidationError):
                    build_trigger_payload("trend_research", keywords=keywords, max_results=5)
                with self.assertRaises(TrendRequestValidationError):
                    _keyword_slug(keywords)

    def test_reasonable_slashes_and_long_multibyte_keywords_get_safe_short_paths(self):
        cases = [["spin/orbit coupling", "C/C++"], ["量子" * 250], ["x" * 500]]
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "reports"
            for keywords in cases:
                with self.subTest(keywords=keywords[0][:20]):
                    request = build_trigger_payload("trend_research", keywords=keywords, max_results=5)
                    self.assertEqual(request["args"]["keywords"], keywords)
                    slug = _keyword_slug(keywords)
                    self.assertLessEqual(len(slug.encode("utf-8")), 97)
                    self.assertNotIn("/", slug)
                    self.assertNotIn("\\", slug)
                    paths = self.render(root, keywords)
                    for path in paths.values():
                        self.assertTrue(path.is_file())
                        self.assertTrue(path.resolve().is_relative_to(root.resolve()))

    def test_slug_digest_distinguishes_keywords_after_the_readable_prefix(self):
        first = _keyword_slug(["x" * 300 + "a"])
        second = _keyword_slug(["x" * 300 + "b"])
        self.assertNotEqual(first, second)
        self.assertEqual(first, _keyword_slug(["x" * 300 + "a"]))

    def test_existing_directory_and_filename_symlinks_cannot_escape_reports(self):
        for directory_link in (True, False):
            with self.subTest(directory_link=directory_link), tempfile.TemporaryDirectory() as directory:
                root = Path(directory) / "reports"
                outside = Path(directory) / "outside"
                outside.mkdir()
                slug = _keyword_slug(["synthetic"])
                html_dir = root / "html" / slug
                html_dir.parent.mkdir(parents=True)
                if directory_link:
                    html_dir.symlink_to(outside, target_is_directory=True)
                    with self.assertRaisesRegex(ValueError, "报告目录"):
                        self.render(root, ["synthetic"])
                else:
                    html_dir.mkdir()
                    (html_dir / "2026-01-01_2026-01-02.html").symlink_to(outside / "untouched.html")
                    with self.assertRaisesRegex(ValueError, "报告目录"):
                        _report_path(root, "html", slug, "2026-01-01_2026-01-02.html")
                self.assertEqual(list(outside.iterdir()), [])

    def test_invalid_pipeline_input_fails_before_source_or_model_construction(self):
        pipeline = trend_research.TrendResearchPipeline(
            SimpleNamespace(ENABLE_NOTIFICATIONS=False), ["x" * 501],
            date(2026, 1, 1), date(2026, 1, 2), max_results=5,
        )
        with (
            patch.object(trend_research, "settings", SimpleNamespace(TOKEN_TRACKING_ENABLED=False)),
            patch.object(trend_research, "ArxivSource") as source,
            patch.object(trend_research, "TrendAgent") as model,
            redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()),
        ):
            result = pipeline.run()
        source.assert_not_called()
        model.assert_not_called()
        self.assertFalse(result.success)
        self.assertIn("参数校验", result.error_message)

    def test_report_rejects_non_calendar_date_paths(self):
        with self.assertRaises(TrendRequestValidationError):
            TrendReporter().render(
                [], {}, {}, ["synthetic"], "../../escaped", date(2026, 1, 2),
            )


if __name__ == "__main__":
    unittest.main()
