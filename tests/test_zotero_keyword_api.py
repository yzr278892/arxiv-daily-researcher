"""Authenticated Zotero keyword API, queue and durable progress contracts."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from starlette.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from modern_webui import app as modern_app  # noqa: E402
from modern_webui import backend  # noqa: E402
from utils.daily_research_store import DailyResearchStore  # noqa: E402
from utils.webui_trigger import (  # noqa: E402
    _write_status,
    enqueue_trigger_once,
    safe_zotero_progress,
    trigger_directory,
)


class ZoteroKeywordApiTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.store = DailyResearchStore(self.root / "daily.db")

    def tearDown(self):
        self.temp.cleanup()

    def _snapshot(self, source, scope, rows):
        self.store.replace_keyword_library_snapshot(source, scope, rows)

    def test_keyword_library_pages_and_filters_only_current_zotero_scope(self):
        active_scope = "user:123:ROOT0001"
        self._snapshot("zotero", active_scope, [
            {
                "item_key": "item:001", "observed_at": "2026-09-01",
                "metadata": {"title": "Alpha title", "abstract": "needle in abstract"},
                "terms": [
                    {"term": "alpha", "term_type": "keyword", "weight": 0.8},
                    {"term": "beta", "term_type": "keyword", "weight": 0.7},
                ],
            },
            {
                "item_key": "item:002", "observed_at": "2026-09-02",
                "metadata": {"title": "Gamma title"},
                "terms": [{"term": "gamma", "term_type": "keyword", "weight": 0.6}],
            },
        ])
        self._snapshot("zotero", "user:456:OLD00001", [{
            "item_key": "item:old", "metadata": {"title": "Old scope"},
            "terms": [{"term": "stale", "term_type": "keyword", "weight": 1.0}],
        }])

        with patch.object(backend, "open_store", return_value=self.store), patch.object(
            backend, "flat_config", return_value={
                "zotero_library_kind": "user", "zotero_library_id": "123",
                "zotero_collection_keys": ["ROOT0001"],
            }
        ):
            first = backend.keyword_library(source="zotero", page=1, page_size=1)
            second = backend.keyword_library(source="zotero", page=2, page_size=1)
            title_match = backend.keyword_library(
                source="zotero", query="Alpha title", page=1, page_size=10
            )
            abstract_only = backend.keyword_library(
                source="zotero", query="needle in abstract", page=1, page_size=10
            )

        self.assertEqual(first["total"], 3)
        self.assertEqual(first["page"], 1)
        self.assertEqual(second["page"], 2)
        self.assertNotEqual(first["items"][0]["term"], second["items"][0]["term"])
        self.assertEqual({row["term"] for row in title_match["items"]}, {"alpha", "beta"})
        self.assertEqual(abstract_only["items"], [])
        self.assertNotIn("stale", {row["term"] for row in first["items"] + second["items"]})
        self.assertNotIn("abstract", str(first))

    def test_availability_uses_configured_scope_and_live_reference_glob(self):
        self._snapshot("zotero", "user:456:OLD00001", [{
            "item_key": "old", "metadata": {},
            "terms": [{"term": "old", "term_type": "keyword", "weight": 1.0}],
        }])
        values = {
            "primary_keywords": ["quantum"],
            "use_manual_keyword_library": True,
            "enable_reference_extraction": True,
            "use_reference_keyword_library": True,
            "reference_pdfs": "data/reference_pdfs",
            "zotero_keywords_enabled": True,
            "use_zotero_keyword_library": True,
            "zotero_library_kind": "user",
            "zotero_library_id": "123",
            "zotero_collection_keys": ["ROOT0001"],
        }
        with patch.object(backend, "flat_config", return_value=values), patch.object(
            backend, "open_store", return_value=self.store
        ), patch.object(backend, "read_env", return_value={"ZOTERO_API_KEY": "saved-key"}), patch.object(
            backend, "_resolve_project_relative_config_path", return_value=self.root / "reference_pdfs"
        ):
            status = backend.keyword_library_availability()
        self.assertTrue(status["manual"]["available"])
        self.assertFalse(status["reference"]["available"])
        self.assertFalse(status["zotero"]["available"])
        self.assertEqual(status["zotero"]["items"], 0)
        self.assertFalse(status["zotero"]["synced"])
        self.assertIn("尚未完成首次同步", status["zotero"]["reason"])

        # A completed sync of an empty selected collection has a durable receipt,
        # even though it produced no items or usable terms.
        self._snapshot("zotero", "user:123:ROOT0001", [])
        with patch.object(backend, "flat_config", return_value=values), patch.object(
            backend, "open_store", return_value=self.store
        ), patch.object(backend, "read_env", return_value={"ZOTERO_API_KEY": "saved-key"}), patch.object(
            backend, "_resolve_project_relative_config_path", return_value=self.root / "reference_pdfs"
        ):
            status = backend.keyword_library_availability()
        self.assertFalse(status["zotero"]["available"])
        self.assertTrue(status["zotero"]["synced"])
        self.assertEqual(status["zotero"]["items"], 0)
        self.assertEqual(status["zotero"]["terms"], 0)
        self.assertIn("已同步但无可用词条", status["zotero"]["reason"])

        self._snapshot("zotero", "user:123:ROOT0001", [{
            "item_key": "current", "metadata": {},
            "terms": [{"term": "current", "term_type": "keyword", "weight": 1.0}],
        }])
        with patch.object(backend, "flat_config", return_value=values), patch.object(
            backend, "open_store", return_value=self.store
        ), patch.object(backend, "read_env", return_value={"ZOTERO_API_KEY": "saved-key"}), patch.object(
            backend, "_resolve_project_relative_config_path", return_value=self.root / "reference_pdfs"
        ):
            status = backend.keyword_library_availability()
        self.assertTrue(status["zotero"]["available"])
        self.assertEqual(status["zotero"]["items"], 1)

    def test_api_routes_are_authenticated_and_use_page_contract(self):
        with TestClient(modern_app.app) as client:
            with patch.object(modern_app, "read_env", return_value={"WEBUI_AUTH_ENABLED": "true"}):
                self.assertEqual(client.get("/api/zotero/keyword-library?page=2&page_size=1").status_code, 503)
                self.assertEqual(client.get("/api/keyword-library/status").status_code, 503)
            with patch.object(modern_app, "read_env", return_value={"WEBUI_AUTH_ENABLED": "false"}), patch.object(
                backend, "keyword_library", return_value={"items": [], "page": 2, "page_size": 1, "total": 0}
            ) as listing, patch.object(
                backend, "keyword_library_availability", return_value={"manual": {"available": True}}
            ):
                response = client.get("/api/zotero/keyword-library?page=2&page_size=1&source=zotero&q=term")
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.json()["page"], 2)
                listing.assert_called_once_with(
                    source="zotero", term_type=None, query="term", page="2", page_size="1"
                )
                self.assertEqual(client.get("/api/keyword-library/status").status_code, 200)

    def test_webui_queue_deduplicates_manual_and_scheduled_requests(self):
        with patch.object(backend, "flat_config", return_value={
            "zotero_keywords_enabled": True,
            "zotero_library_kind": "user", "zotero_library_id": "123",
            "zotero_collection_keys": ["ROOT0001"],
        }), patch.object(backend, "read_env", return_value={"ZOTERO_API_KEY": "saved-key"}), patch.object(
            backend, "DEFAULT_DATA_DIR", self.root
        ):
            first = backend.enqueue_task("zotero_keyword_sync")
            second = backend.enqueue_task("zotero_keyword_sync")
        self.assertFalse(first["already_active"])
        self.assertTrue(second["already_active"])
        self.assertEqual(first["request_id"], second["request_id"])
        self.assertEqual(len(list(trigger_directory(self.root).glob("*.json"))), 1)

    def test_progress_and_result_summary_survive_terminal_receipt_readback(self):
        request_path, _created = enqueue_trigger_once(self.root, "zotero_keyword_sync")
        payload = __import__("utils.webui_trigger", fromlist=["read_trigger_payload"]).read_trigger_payload(request_path)
        _write_status(self.root, payload, "running", started_at="2026-09-27T00:00:00+00:00")
        self.assertTrue(safe_zotero_progress(
            self.root, payload["request_id"], phase="extract", collections=2,
            papers_total=4, papers_reextracted=2, papers_reused=2,
            result_summary="已复用 2 篇文献，重新提取 2/2 篇文献",
        ))
        _write_status(self.root, payload, "succeeded", started_at="2026-09-27T00:00:00+00:00")
        with patch.object(backend, "DEFAULT_DATA_DIR", self.root):
            result = backend.zotero_sync_task_status()
        self.assertEqual(result["state"], "succeeded")
        self.assertEqual(result["progress"]["papers_reextracted"], 2)
        self.assertEqual(result["progress"]["papers_reused"], 2)
        self.assertEqual(result["result_summary"], "已复用 2 篇文献，重新提取 2/2 篇文献")
        self.assertTrue(result["finished_at"])


if __name__ == "__main__":
    unittest.main()
