"""Authenticated report save endpoint backend contract."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from modern_webui import backend  # noqa: E402
from utils.html_report_templates import render_daily_report_html  # noqa: E402


class ReportSaveBackendTests(unittest.TestCase):
    def test_backend_uses_server_report_metadata_and_saved_single_target(self):
        class FakeClient:
            def __init__(self):
                self.calls = []

            def save_paper(self, kind, library_id, collection_key, paper):
                self.calls.append((kind, library_id, collection_key, dict(paper)))
                return {
                    "ok": True, "item_key": "PAPER001", "duplicate": False,
                    "collection_key": collection_key, "pdf_attached": False,
                    "pdf_status": "unknown", "pdf_error_code": "network_error",
                    "pdf_message": "Attachment status unavailable.",
                }

        report = Path(tempfile.gettempdir()) / "unopened-by-fake-report.html"
        parsed_paper = {
            "source": "arxiv", "paper_id": "2601.01234v2", "title": "Server title",
            "authors": ["Alice"], "abstract": "Server abstract", "published": "2026-01-02",
            "url": "https://arxiv.org/abs/2601.01234v2", "arxiv_id": "2601.01234v2",
        }
        fake_client = FakeClient()
        with patch.object(backend, "flat_config", return_value={
            "zotero_library_kind": "user", "zotero_library_id": "123",
            "zotero_collection_keys": ["ROOT0001", "OTHER001"],
            "zotero_save_collection_key": "ROOT0001",
        }), patch.object(backend, "report_file", return_value=(report, "text/html")), patch.object(
            backend, "configured_reports_dir", return_value=report.parent
        ), patch.object(backend, "_report_source", return_value="arxiv"), patch.object(
            backend, "_report_paper_rows", return_value=[parsed_paper]
        ), patch.object(backend, "_zotero_client", return_value=(fake_client, "digest")):
            result = backend.save_report_paper("safe-token", "arxiv", "2601.01234v2")

        self.assertTrue(result["ok"])
        self.assertEqual(result["pdf_status"], "unknown")
        self.assertEqual(result["pdf_error_code"], "network_error")
        self.assertEqual(fake_client.calls[0][0:3], ("user", "123", "ROOT0001"))
        self.assertEqual(fake_client.calls[0][3]["abstract"], "Server abstract")
        self.assertEqual(fake_client.calls[0][3]["title"], "Server title")

    def test_backend_rejects_target_outside_selected_collections(self):
        with patch.object(backend, "flat_config", return_value={
            "zotero_library_kind": "user", "zotero_library_id": "123",
            "zotero_collection_keys": ["OTHER001"],
            "zotero_save_collection_key": "ROOT0001",
        }):
            with self.assertRaisesRegex(backend.ModernWebUIError, "必须包含在已选"):
                backend.save_report_paper("safe-token", "arxiv", "2601.01234v2")

    def test_backend_saves_exact_source_paper_from_v2_report_with_duplicate_titles(self):
        source = "huggingface_papers"
        cards = [
            {"index": 1, "title": "Shared title", "url": "https://arxiv.org/abs/2601.00001"},
            {
                "index": 2,
                "title": "Shared title",
                "url": "https://arxiv.org/abs/2601.00002v2",
                "authors": "Ada, Lin",
                "published": "2026-01-02",
                "details": [{"summary": "Abstract", "body_html": "<p>The second paper.</p>"}],
            },
        ]
        client = MagicMock()
        client.save_paper.return_value = {"ok": True, "pdf_attached": False}
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "reports"
            path = root / "daily_research" / "html" / source / "HUGGINGFACE_PAPERS_Report_2026-01-02_00-00-00.html"
            path.parent.mkdir(parents=True)
            path.write_text(render_daily_report_html({"cards": cards}, "v2"), encoding="utf-8")
            token = backend._report_token(path, root)
            with patch.object(backend, "configured_reports_dir", return_value=root), patch.object(
                backend, "flat_config", return_value={
                    "zotero_library_kind": "user", "zotero_library_id": "123",
                    "zotero_collection_keys": ["ROOT0001"], "zotero_save_collection_key": "ROOT0001",
                }
            ), patch.object(backend, "_zotero_client", return_value=(client, "digest")):
                result = backend.save_report_paper(token, source, "hf:2601.00002v2")
                with self.assertRaisesRegex(backend.ModernWebUIError, "报告中找不到这篇论文"):
                    backend.save_report_paper(token, "arxiv", "hf:2601.00002v2")

        self.assertTrue(result["ok"])
        self.assertEqual(client.save_paper.call_count, 1)
        saved = client.save_paper.call_args.args[3]
        self.assertEqual(saved["arxiv_id"], "2601.00002v2")
        self.assertEqual(saved["card_index"], 1)
        self.assertEqual(saved["authors"], ["Ada", "Lin"])
        self.assertEqual(saved["published"], "2026-01-02")
        self.assertEqual(saved["abstract"], "The second paper.")

    def test_zotero_can_save_unqualified_report_cards_without_database_identifiers(self):
        cards = [
            {"index": 1, "title": "Qualified paper", "url": "https://arxiv.org/abs/2601.00001", "passed": True},
            {
                "index": 2, "title": "3.14 GHz cryogenic packaging", "passed": False,
                "url": "https://publisher.example.test/papers/123",
                "authors": "Ada, Lin", "published": "2026-01-02",
                "details": [{"summary": "Abstract", "body_html": "<p>An example abstract.</p>"}],
            },
            {
                "index": 3, "title": "Linkless paper", "passed": False,
                "authors": "Mina", "published": "2026-01-03",
            },
            {"index": 4, "title": "No usable citation", "passed": False, "url": "http://127.0.0.1/paper"},
        ]
        settings = {
            "zotero_library_kind": "user", "zotero_library_id": "123",
            "zotero_collection_keys": ["ROOT0001"], "zotero_save_collection_key": "ROOT0001",
        }
        for version in ("v1", "v2"):
            with self.subTest(version=version), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                path = root / "daily_research" / "html" / "arxiv" / "ARXIV_Report_2026-01-02_00-00-00.html"
                path.parent.mkdir(parents=True)
                report = render_daily_report_html({"cards": cards}, version)
                path.write_text(report, encoding="utf-8")
                other = path.with_name("ARXIV_Report_2026-01-02_00-00-01.html")
                other.write_text(report, encoding="utf-8")
                token = backend._report_token(path, root)
                other_token = backend._report_token(other, root)
                client = MagicMock()
                client.save_paper.return_value = {"ok": True, "pdf_attached": False}
                store = MagicMock()
                store.get_preference_map.return_value = {}
                with patch.object(backend, "configured_reports_dir", return_value=root), patch.object(
                    backend, "flat_config", return_value=settings
                ), patch.object(backend, "_zotero_client", return_value=(client, "digest")), patch.object(
                    backend, "open_store", return_value=store
                ):
                    qualified, publisher, linkless = backend.report_papers(token)
                    self.assertEqual([qualified["card_index"], publisher["card_index"], linkless["card_index"]], [0, 1, 2])
                    self.assertEqual([row["paper_id"] for row in store.get_preference_map.call_args.args[0]], ["2601.00001"])
                    self.assertEqual(publisher["title"], cards[1]["title"])
                    for row, expected in ((publisher, cards[1]), (linkless, cards[2])):
                        self.assertNotIn("paper_id", row)
                        self.assertNotIn("preference", row)
                        self.assertTrue(backend.save_report_paper(token, None, None, card_token=row["card_token"])["ok"])
                        saved = client.save_paper.call_args.args[3]
                        self.assertEqual(saved["title"], expected["title"])
                        self.assertEqual(saved["url"], expected.get("url", ""))
                        self.assertEqual(saved["authors"], expected["authors"].split(", "))
                        self.assertEqual(saved["published"], expected["published"])
                    self.assertEqual(client.save_paper.call_args_list[0].args[3]["abstract"], "An example abstract.")
                    self.assertEqual(path.read_text(encoding="utf-8"), report)
                    with self.assertRaisesRegex(backend.ModernWebUIError, "报告中找不到这篇论文"):
                        backend.save_report_paper(other_token, None, None, card_token=publisher["card_token"])
                    path.write_text(report + "\n<!-- updated archive -->", encoding="utf-8")
                    with self.assertRaisesRegex(backend.ModernWebUIError, "报告中找不到这篇论文"):
                        backend.save_report_paper(token, None, None, card_token=publisher["card_token"])
                    self.assertEqual(client.save_paper.call_count, 2)


if __name__ == "__main__":
    unittest.main()
