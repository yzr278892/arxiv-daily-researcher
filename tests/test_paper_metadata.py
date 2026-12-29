"""PaperMetadata display-URL normalization tests."""

import sys
import unittest
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from sources.base_source import PaperMetadata  # noqa: E402


def _payload(**overrides):
    payload = {
        "paper_id": "2501.12345v1",
        "title": "A paper",
        "authors": ["Ada"],
        "abstract": "Abstract",
        "published_date": datetime(2026, 1, 2, tzinfo=timezone.utc).isoformat(),
        "url": "http://export.arxiv.org/abs/2501.12345v1",
        "source": "arxiv",
        "pdf_url": "http://export.arxiv.org/pdf/2501.12345v1.pdf",
        "arxiv_id": "2501.12345v1",
        "arxiv_url": "http://arxiv.org/abs/2501.12345v1",
    }
    payload.update(overrides)
    return payload


class PaperMetadataUrlTests(unittest.TestCase):
    def test_new_records_store_landing_pages_as_https(self):
        paper = PaperMetadata(
            paper_id="2501.12345v1",
            title="A paper",
            authors=["Ada"],
            abstract="Abstract",
            published_date=datetime(2026, 1, 2, tzinfo=timezone.utc),
            url="http://example.test/paper",
            source="arxiv",
            pdf_url="http://example.test/paper.pdf",
            arxiv_url="http://arxiv.org/abs/2501.12345v1",
        )
        self.assertEqual(paper.url, "https://example.test/paper")
        self.assertEqual(paper.arxiv_url, "https://arxiv.org/abs/2501.12345v1")
        # Download targets intentionally keep the source scheme.
        self.assertEqual(paper.pdf_url, "http://example.test/paper.pdf")

    def test_from_dict_normalizes_historical_payload_and_to_dict_persists_it(self):
        paper = PaperMetadata.from_dict(_payload())
        self.assertEqual(paper.url, "https://export.arxiv.org/abs/2501.12345v1")
        self.assertEqual(paper.arxiv_url, "https://arxiv.org/abs/2501.12345v1")
        self.assertEqual(
            paper.to_dict()["url"], "https://export.arxiv.org/abs/2501.12345v1"
        )
        self.assertEqual(
            paper.to_dict()["arxiv_url"], "https://arxiv.org/abs/2501.12345v1"
        )
        self.assertEqual(
            paper.to_dict()["pdf_url"],
            "http://export.arxiv.org/pdf/2501.12345v1.pdf",
        )

    def test_non_http_values_are_preserved_for_later_render_validation(self):
        paper = PaperMetadata.from_dict(_payload(url="urn:isbn:123"))
        self.assertEqual(paper.url, "urn:isbn:123")


if __name__ == "__main__":
    unittest.main()
