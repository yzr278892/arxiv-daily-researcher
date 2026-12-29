"""Contract tests for the machine-readable daily report manifest."""

import json
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from agents.analysis_agent import WeightedScoreResponse  # noqa: E402
from config import settings  # noqa: E402
from modes.daily_research import _build_daily_run_result  # noqa: E402
from report.daily.manifest import build_source_manifest, write_manifest  # noqa: E402
from report.daily.reporter import Reporter  # noqa: E402
from scoring_policy import CORE_RELEVANCE_V2  # noqa: E402
from sources.base_source import PaperMetadata  # noqa: E402


def _paper(
    paper_id: str,
    score: float,
    qualified: bool,
    *,
    threshold=None,
    tldr: str = "one line",
    abstract: str = "abstract text",
):
    metadata = PaperMetadata(
        paper_id=paper_id,
        title=f"Title {paper_id}",
        authors=["Author"],
        abstract=abstract,
        published_date=datetime.now(timezone.utc),
        url=f"https://arxiv.org/abs/{paper_id}",
        source="arxiv",
    )
    score_response = WeightedScoreResponse(
        total_score=score,
        keyword_scores={"keyword": score},
        author_bonus=0,
        expert_authors_found=[],
        passing_score=5,
        is_qualified=qualified,
        reasoning="test",
        tldr=tldr,
        extracted_keywords=["keyword"],
        strategy_id=CORE_RELEVANCE_V2 if threshold is not None else "legacy_weighted_keyword_v1",
        qualification_threshold=threshold,
        relevance_score=score if threshold is not None else None,
        ranking_score=score if threshold is not None else None,
    )
    return {
        "paper_metadata": metadata,
        "paper_id": paper_id,
        "title": metadata.title,
        "authors": metadata.get_authors_string(),
        "abstract": abstract,
        "url": metadata.url,
        "pdf_url": metadata.pdf_url,
        "published": metadata.published_date.strftime("%Y-%m-%d"),
        "score_response": score_response,
    }


class ManifestWriterTests(unittest.TestCase):
    def test_write_manifest_is_atomic_and_cleans_temporary_file(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "manifest.json"
            write_manifest(path, {"schema_version": "1.0"})
            self.assertEqual(
                json.loads(path.read_text(encoding="utf-8")),
                {"schema_version": "1.0"},
            )

            path.write_text('{"old": true}', encoding="utf-8")
            with self.assertRaises(TypeError):
                write_manifest(path, {"bad": object()})
            self.assertEqual(
                json.loads(path.read_text(encoding="utf-8")), {"old": True}
            )
            self.assertEqual(list(Path(temp_dir).glob(".*.tmp")), [])


class ManifestContractTests(unittest.TestCase):
    def test_build_source_manifest_orders_papers_and_redacts_unqualified_text(self):
        high = _paper("2501.2", 9, True, threshold=7.5)
        low = _paper("2501.1", 2, False, threshold=7.5)
        manifest = build_source_manifest(
            mode="backfill",
            run_id="run-123",
            timestamp="2026-10-30 12:00:00",
            source="arxiv",
            display_name="arXiv",
            date="2026-10-30",
            scan_days=7,
            passing_score=7.5,
            keywords_dict={"keyword": 1.0},
            papers=[low, high],
            analyses=[{"paper_id": "2501.2"}],
            token_usage={
                "has_data": True,
                "total": 10,
                "total_prompt": 6,
                "total_completion": 4,
                "by_model": {"m": {"total": 10}},
            },
            md_path=Path("/app/data/reports/daily/arxiv/a.md"),
            html_path=Path("/app/data/reports/daily/arxiv/a.html"),
            project_root=Path("/app"),
        )

        self.assertEqual(manifest["mode"], "backfill")
        self.assertEqual(manifest["report"]["run_id"], "run-123")
        self.assertEqual(manifest["report"]["passing_score"], 7.5)
        self.assertEqual(
            [record["paper_id"] for record in manifest["papers"]],
            ["2501.2", "2501.1"],
        )
        self.assertEqual(manifest["stats"], {
            "fetched": 2,
            "passed": 1,
            "deep_analyzed": 1,
            "pass_rate": 0.5,
        })
        self.assertEqual(manifest["papers"][0]["tldr"], "one line")
        self.assertEqual(manifest["papers"][0]["abstract"], "abstract text")
        self.assertIsNone(manifest["papers"][1]["tldr"])
        self.assertIsNone(manifest["papers"][1]["abstract"])
        self.assertEqual(
            manifest["outputs"],
            {
                "markdown": "data/reports/daily/arxiv/a.md",
                "html": "data/reports/daily/arxiv/a.html",
            },
        )

    def test_reporter_uses_durable_run_id_and_v2_threshold(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            reporter = Reporter()
            reporter.report_base_dir = root / "reports"
            paper = _paper("2501.12345v1", 9, True, threshold=7.5)

            with patch.object(settings, "PROJECT_ROOT", root), patch.object(
                settings, "ENABLE_MARKDOWN_REPORT", True
            ), patch.object(settings, "ENABLE_HTML_REPORT", False):
                paths = reporter.generate_reports_by_source(
                    {"arxiv": [paper]},
                    {"keyword": 1.0},
                    run_id="run-abc",
                    run_mode="backfill",
                )

            manifest = json.loads(
                paths["arxiv_manifest"].read_text(encoding="utf-8")
            )
            self.assertEqual(manifest["report"]["run_id"], "run-abc")
            self.assertEqual(manifest["mode"], "backfill")
            self.assertEqual(manifest["report"]["passing_score"], 7.5)
            self.assertEqual(manifest["outputs"]["html"], None)
            self.assertFalse(manifest["outputs"]["markdown"].startswith("/"))

    def test_manifest_write_failure_does_not_break_reports(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            reporter = Reporter()
            reporter.report_base_dir = Path(temp_dir)
            paper = _paper("2501.12345v1", 9, True)

            with patch.object(settings, "ENABLE_MARKDOWN_REPORT", True), patch.object(
                settings, "ENABLE_HTML_REPORT", False
            ), patch(
                "report.daily.reporter.write_manifest",
                side_effect=OSError("disk full"),
            ):
                paths = reporter.generate_reports_by_source(
                    {"arxiv": [paper]}, {"keyword": 1.0}
                )

            self.assertIn("arxiv", paths)
            self.assertNotIn("arxiv_manifest", paths)

    def test_notification_payload_excludes_manifest_paths(self):
        paper = _paper("2501.12345v1", 9, True)
        paths = {
            "arxiv": Path("/app/a.md"),
            "arxiv_html": Path("/app/a.html"),
            "arxiv_manifest": Path("/app/a.json"),
        }
        result = _build_daily_run_result(1, {"arxiv": [paper]}, {}, paths)
        self.assertIn("arxiv", result.report_paths)
        self.assertIn("arxiv_html", result.report_paths)
        self.assertNotIn("arxiv_manifest", result.report_paths)


if __name__ == "__main__":
    unittest.main()
