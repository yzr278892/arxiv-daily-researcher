"""Durable Zotero batch recovery and collection-independent extraction reuse."""

from __future__ import annotations

import hashlib
import json
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from utils.daily_research_store import DailyResearchStore  # noqa: E402
from utils.zotero_keyword_library import ZoteroKeywordExtractionError, ZoteroKeywordLibrary  # noqa: E402


def paper(number, *, abstract="Synthetic study of sensing.", authors=None):
    return {
        "identity": f"item:TEST{number:04d}", "key": f"TEST{number:04d}",
        "title": f"Synthetic research {number}", "abstract": abstract,
        "tags": ["sensing"], "authors": ["Test Author"] if authors is None else authors,
        "date_added": "2026-01-01T00:00:00Z",
    }


def response_for(prompt, *, empty=False):
    return json.dumps({"items": [
        {"identity": row["identity"], "terms": [] if empty else [
            {"term": f"concept {row['identity']}", "weight": 0.8},
        ]}
        for row in json.loads(prompt)["records"]
    ]})


class ZoteroKeywordRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.store = DailyResearchStore(Path(self.temporary.name) / "daily.db")
        self.calls = []

        def llm(prompt, *, system_prompt):
            self.calls.append([row["identity"] for row in json.loads(prompt)["records"]])
            return response_for(prompt)

        self.llm = llm
        self.library = ZoteroKeywordLibrary(self.store, llm, batch_size=2)

    def sync(self, items, *, library=None, collection="ROOT0001", kind="user", library_id="123", on_progress=None):
        return (library or self.library).sync_items(
            items, library_kind=kind, library_id=library_id,
            collection_keys=[collection], on_progress=on_progress,
        )

    def test_completed_batch_survives_failure_and_reopened_store(self):
        self.sync([paper(0)])
        original = self.store.get_keyword_library_snapshot("zotero", "user:123:ROOT0001")
        attempts = []
        progress = []
        items = [paper(number) for number in range(1, 6)]

        def interrupted(prompt, *, system_prompt):
            attempts.append([row["identity"] for row in json.loads(prompt)["records"]])
            if len(attempts) == 2:
                raise RuntimeError("synthetic provider unavailable")
            return response_for(prompt)

        def record_progress(extracted, reused):
            if extracted:
                # Progress must refer to a committed batch, visible through
                # another SQLite connection before any snapshot is activated.
                observer = DailyResearchStore(self.store.db_path)
                normalized = [self.library._normalize_item(item) for item in items[:2]]
                cached = observer.get_zotero_keyword_extractions(
                    "user", "123", self.library.extractor_fingerprint,
                    {item["identity"]: item["content_fingerprint"] for item in normalized},
                )
                self.assertEqual(len(cached), extracted)
            progress.append((extracted, reused))

        interrupted_library = ZoteroKeywordLibrary(self.store, interrupted, batch_size=2)
        with self.assertRaisesRegex(ZoteroKeywordExtractionError, "已缓存 2 篇"):
            self.sync(items, library=interrupted_library, on_progress=record_progress)
        self.assertEqual(progress, [(0, 0), (2, 0)])
        self.assertEqual(self.store.get_keyword_library_snapshot("zotero", "user:123:ROOT0001"), original)

        reopened = DailyResearchStore(self.store.db_path)
        resumed = ZoteroKeywordLibrary(reopened, self.llm, batch_size=2)
        self.calls.clear()
        result = self.sync(items, library=resumed)
        self.assertEqual(result["extracted"], 3)
        self.assertEqual(result["reused"], 2)
        self.assertEqual(self.calls, [["item:TEST0003", "item:TEST0004"], ["item:TEST0005"]])
        self.assertEqual({row["item_key"] for row in reopened.get_keyword_library_snapshot(
            "zotero", "user:123:ROOT0001"
        )}, {item["identity"] for item in items})

    def test_empty_result_can_be_reused_in_another_collection_without_an_llm(self):
        initial = ZoteroKeywordLibrary(
            self.store, lambda prompt, **_: response_for(prompt, empty=True)
        )
        self.sync([paper(1)], library=initial)
        unavailable = Mock(side_effect=AssertionError("cache hit must not call the LLM"))
        cached_only = ZoteroKeywordLibrary(self.store, unavailable)

        result = self.sync([paper(1)], library=cached_only, collection="OTHER001")

        self.assertEqual(result["extracted"], 0)
        self.assertEqual(result["reused"], 1)
        unavailable.assert_not_called()
        snapshot = self.store.get_keyword_library_snapshot("zotero", "user:123:OTHER001")
        self.assertEqual([term["term_type"] for term in snapshot[0]["terms"]], ["author"])

    def test_malformed_terms_preserve_snapshot_and_remain_retryable(self):
        valid = {"term": "sensing", "weight": 0.8}
        cases = {
            "missing_terms": {},
            "null_terms": {"terms": None},
            "object_terms": {"terms": valid},
            "string_row": {"terms": ["sensing"]},
            "null_row": {"terms": [None]},
            "missing_term": {"terms": [{"weight": 0.8}]},
            "non_string_term": {"terms": [{"term": 123, "weight": 0.8}]},
            "blank_term": {"terms": [{"term": "  ", "weight": 0.8}]},
            "missing_weight": {"terms": [{"term": "sensing"}]},
            "string_weight": {"terms": [{"term": "sensing", "weight": "0.8"}]},
            "boolean_weight": {"terms": [{"term": "sensing", "weight": True}]},
            "nan_weight": {"terms": [{"term": "sensing", "weight": float("nan")}]},
            "infinite_weight": {"terms": [{"term": "sensing", "weight": float("inf")}]},
            "negative_infinite_weight": {"terms": [{"term": "sensing", "weight": float("-inf")}]},
            "low_weight": {"terms": [{"term": "sensing", "weight": 0.09}]},
            "high_weight": {"terms": [{"term": "sensing", "weight": 1.1}]},
            "huge_weight": {"terms": [{"term": "sensing", "weight": 10 ** 400}]},
            "invalid_after_limit": {"terms": [valid, {"term": "noise", "weight": "0.8"}]},
            "invalid_duplicate": {"terms": [valid, {"term": "SENSING", "weight": True}]},
        }
        self.library = ZoteroKeywordLibrary(self.store, self.llm, max_terms_per_item=1)
        for name, fields in cases.items():
            with self.subTest(name=name):
                self.sync([paper(1)])
                original = self.store.get_keyword_library_snapshot("zotero", "user:123:ROOT0001")
                changed = paper(1, abstract=f"Changed synthetic input for {name}.")
                broken = ZoteroKeywordLibrary(
                    self.store,
                    Mock(return_value=json.dumps({"items": [{"identity": changed["identity"], **fields}]})),
                    max_terms_per_item=1,
                )
                with self.assertRaises(ZoteroKeywordExtractionError):
                    self.sync([changed], library=broken)

                reopened = DailyResearchStore(self.store.db_path)
                self.assertEqual(reopened.get_keyword_library_snapshot("zotero", "user:123:ROOT0001"), original)
                normalized = broken._normalize_item(changed)
                self.assertEqual(reopened.get_zotero_keyword_extractions(
                    "user", "123", broken.extractor_fingerprint,
                    {normalized["identity"]: normalized["content_fingerprint"]},
                ), {})
                self.calls.clear()
                resumed = ZoteroKeywordLibrary(reopened, self.llm, max_terms_per_item=1)
                result = self.sync([changed], library=resumed)
                self.assertEqual((result["extracted"], result["reused"]), (1, 0))
                self.assertEqual(self.calls, [[changed["identity"]]])

    def test_old_unvalidated_empty_result_is_reextracted(self):
        # The old extractor persisted malformed nonempty terms as an empty
        # result, indistinguishable from an intentional empty extraction.
        with patch("utils.zotero_keyword_library.ZOTERO_EXTRACTOR_SCHEMA_VERSION", "v1"):
            previous = ZoteroKeywordLibrary(self.store, lambda prompt, **_: response_for(prompt, empty=True))
        self.sync([paper(1)], library=previous)

        result = self.sync([paper(1)])

        self.assertEqual((result["extracted"], result["reused"]), (1, 0))
        self.assertEqual(self.calls, [["item:TEST0001"]])
        snapshot = self.store.get_keyword_library_snapshot("zotero", "user:123:ROOT0001")
        self.assertEqual({term["term_type"] for term in snapshot[0]["terms"]}, {"keyword", "author"})
        self.assertEqual(self.sync([paper(1)])["reused"], 1)
        self.assertEqual(len(self.calls), 1)

    def test_only_changed_extraction_input_is_reprocessed(self):
        self.sync([paper(1), paper(2)])
        self.calls.clear()

        result = self.sync([paper(1), paper(2, abstract="Changed research input.")])

        self.assertEqual((result["extracted"], result["reused"]), (1, 1))
        self.assertEqual(self.calls, [["item:TEST0002"]])

    def test_metadata_changes_refresh_authors_without_repeating_extraction(self):
        self.sync([paper(1)])
        self.calls.clear()

        result = self.sync([paper(1, authors=["Updated Author"])])

        self.assertEqual((result["extracted"], result["reused"]), (0, 1))
        self.assertEqual(self.calls, [])
        terms = self.store.get_keyword_library_snapshot("zotero", "user:123:ROOT0001")[0]["terms"]
        self.assertEqual([row["term"] for row in terms if row["term_type"] == "author"], ["Updated Author"])

    def test_library_and_extractor_contracts_cannot_share_cache_entries(self):
        self.sync([paper(1)])
        self.assertEqual(self.sync([paper(1)], kind="group")["extracted"], 1)
        self.assertEqual(self.sync([paper(1)], library_id="456")["extracted"], 1)
        changed_model = ZoteroKeywordLibrary(self.store, self.llm, model_identity={"model_name": "other-model"})
        self.assertEqual(self.sync([paper(1)], library=changed_model)["extracted"], 1)

    def test_failed_snapshot_activation_rolls_back_and_keeps_completed_cache(self):
        self.sync([paper(0)])
        original = self.store.get_keyword_library_snapshot("zotero", "user:123:ROOT0001")
        with self.store._connect() as connection:
            connection.execute(
                "CREATE TRIGGER reject_test_activation BEFORE INSERT ON keyword_library_items "
                "WHEN NEW.item_key = 'item:TEST0002' BEGIN "
                "SELECT RAISE(ABORT, 'synthetic activation failure'); END"
            )
        with self.assertRaisesRegex(ZoteroKeywordExtractionError, "关键词库保存失败"):
            self.sync([paper(1), paper(2)])
        self.assertEqual(self.store.get_keyword_library_snapshot("zotero", "user:123:ROOT0001"), original)
        with self.store._connect() as connection:
            connection.execute("DROP TRIGGER reject_test_activation")

        unavailable = Mock(side_effect=AssertionError("completed batches must survive activation rollback"))
        result = self.sync([paper(1), paper(2)], library=ZoteroKeywordLibrary(self.store, unavailable))
        self.assertEqual((result["extracted"], result["reused"]), (0, 2))
        unavailable.assert_not_called()


class ZoteroKeywordCacheStoreTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.store = DailyResearchStore(Path(self.temporary.name) / "daily.db")
        self.contract = "a" * 64

    @staticmethod
    def row(number):
        return {
            "item_key": f"item:TEST{number:04d}",
            "content_fingerprint": hashlib.sha256(str(number).encode()).hexdigest(),
            "terms": [{"term": "sensing", "weight": 0.8}],
        }

    def save(self, rows):
        return self.store.save_zotero_keyword_extractions("user", "123", self.contract, rows)

    def read(self, rows):
        return self.store.get_zotero_keyword_extractions(
            "user", "123", self.contract,
            {row["item_key"]: row["content_fingerprint"] for row in rows},
        )

    def test_cache_hits_are_loaded_and_touched_in_sql_batches(self):
        rows = [self.row(index) for index in range(450)]
        self.save(rows)
        statements = []
        connection = self.store._connect()
        connection.set_trace_callback(statements.append)
        try:
            self.assertEqual(len(self.read(rows)), 450)
        finally:
            connection.set_trace_callback(None)
        cache_queries = [sql for sql in statements if "zotero_keyword_extraction_cache" in sql]
        self.assertLessEqual(len(cache_queries), 6)

    def test_cache_capacity_prefers_recently_used_entries(self):
        start = datetime(2026, 1, 1, tzinfo=timezone.utc)
        with patch.object(DailyResearchStore, "_ZOTERO_EXTRACTION_CACHE_MAX_ITEMS", 2), patch(
            "utils.daily_research_store.datetime"
        ) as clock:
            clock.now.return_value = start
            self.save([self.row(1)])
            clock.now.return_value = start + timedelta(seconds=1)
            self.save([self.row(2)])
            clock.now.return_value = start + timedelta(seconds=2)
            self.read([self.row(1)])
            clock.now.return_value = start + timedelta(seconds=3)
            self.save([self.row(3)])
            self.assertEqual(set(self.read([self.row(1), self.row(2), self.row(3)])), {
                "item:TEST0001", "item:TEST0003",
            })

    def test_expired_or_malformed_cache_is_not_reused(self):
        self.save([self.row(1), self.row(2), self.row(3)])
        with self.store._connect() as connection:
            connection.execute(
                "UPDATE zotero_keyword_extraction_cache SET last_used_at = ? WHERE item_key = ?",
                ((datetime.now(timezone.utc) - timedelta(days=91)).isoformat(), "item:TEST0001"),
            )
            connection.execute(
                "UPDATE zotero_keyword_extraction_cache SET terms_json = ? WHERE item_key = ?",
                ("invalid json", "item:TEST0002"),
            )
        self.assertEqual(set(self.read([self.row(1), self.row(2), self.row(3)])), {"item:TEST0003"})
        self.save([self.row(2)])
        with self.store._connect() as connection:
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM zotero_keyword_extraction_cache").fetchone()[0], 2)

    def test_invalid_batch_does_not_persist_partial_results_or_source_text(self):
        self.save([self.row(1)])
        bad = self.row(3)
        bad["terms"][0]["weight"] = float("nan")
        with self.assertRaises(ValueError):
            self.save([self.row(2), bad])
        self.assertEqual(set(self.read([self.row(1), self.row(2)])), {"item:TEST0001"})
        row = self.row(4)
        row["abstract"] = "synthetic original abstract"
        row["terms"][0]["metadata"] = {"abstract": "synthetic original abstract"}
        self.save([row])
        with self.store._connect() as connection:
            serialized = str([tuple(row) for row in connection.execute("SELECT * FROM zotero_keyword_extraction_cache")])
        self.assertNotIn("synthetic original abstract", serialized)


class ZoteroKeywordModeCacheTests(unittest.TestCase):
    def test_mode_switches_active_scope_without_losing_cache_or_leaking_old_terms(self):
        from config import settings
        from modern_webui import backend
        from modes import zotero_keyword_sync as sync_mode
        from utils.llm_model_identity import ModelConfiguration
        from utils.webui_trigger import (
            _write_status, enqueue_trigger_once, read_trigger_payload, trigger_status_directory,
        )

        task_model = ModelConfiguration(
            api_key="synthetic-key", base_url="https://llm.example.test/v1", model_name="synthetic-model"
        )
        current_items = [[paper(1), paper(2)]]
        flat = {"zotero_library_kind": "user", "zotero_library_id": "123", "zotero_collection_keys": ["ROOT0001"]}
        llm = Mock(side_effect=lambda prompt, **_: response_for(prompt))
        client = SimpleNamespace(
            collections=Mock(return_value=[]),
            selected_items=Mock(side_effect=lambda *args: (current_items[0], 1)),
            session=SimpleNamespace(close=Mock()),
        )
        agent = SimpleNamespace(
            cheap_model_config=task_model, _call_cheap_llm=llm,
            cheap_client=SimpleNamespace(close=Mock()), smart_client=SimpleNamespace(close=Mock()),
        )
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            database = root / "daily.db"
            with patch.object(settings, "DAILY_RESEARCH_DB_PATH", str(database)), patch.object(
                settings, "ZOTERO_KEYWORDS_ENABLED", True
            ), patch.object(settings, "ZOTERO_MAX_TERMS_PER_ITEM", 10), patch.object(
                sync_mode, "TRIGGER_DATA_DIR", root / "task-data"
            ), patch("utils.config_io.read_config_json", return_value={}), patch(
                "utils.config_io.flatten_config_dict", return_value=flat
            ), patch.object(sync_mode, "read_env", return_value={"ZOTERO_API_KEY": "synthetic-zotero-key"}), patch.object(
                sync_mode, "ZoteroClient", return_value=client
            ), patch("agents.analysis_agent.AnalysisAgent", return_value=agent):
                self.assertEqual(sync_mode.run_zotero_keyword_sync()["extracted"], 2)
                flat["zotero_collection_keys"] = ["OTHER001"]
                current_items[0] = [paper(2), paper(3)]
                request_path, _ = enqueue_trigger_once(sync_mode.TRIGGER_DATA_DIR, "zotero_keyword_sync")
                request = read_trigger_payload(request_path)
                _write_status(sync_mode.TRIGGER_DATA_DIR, request, "running", started_at="2026-01-01T00:00:00+00:00")
                result = sync_mode.run_zotero_keyword_sync(request_id=request["request_id"])
                self.assertEqual((result["extracted"], result["reused"]), (1, 1))
                status = json.loads((trigger_status_directory(sync_mode.TRIGGER_DATA_DIR) / f"{request['request_id']}.json").read_text())
                self.assertEqual(status["progress"]["papers_reextracted"], 1)
                self.assertEqual(status["progress"]["papers_reused"], 1)
                self.assertIn("1 篇复用", status["result_summary"])
                store = DailyResearchStore(database)
                self.assertEqual(store.get_keyword_library_snapshot("zotero", "user:123:ROOT0001"), [])
                self.assertIsNone(store.keyword_library_snapshot_status("zotero", "user:123:ROOT0001"))
                self.assertIsNotNone(store.keyword_library_snapshot_status("zotero", "user:123:OTHER001"))
                self.assertEqual({row["item_key"] for row in store.get_keyword_library_snapshot(
                    "zotero", "user:123:OTHER001"
                )}, {"item:TEST0002", "item:TEST0003"})

                flat["zotero_collection_keys"] = ["ROOT0001"]
                with patch.object(backend, "flat_config", return_value=flat), patch.object(
                    backend, "open_store", return_value=store
                ), patch.object(backend, "read_env", return_value={"ZOTERO_API_KEY": "synthetic-zotero-key"}):
                    availability = backend.keyword_library_availability()["zotero"]
                self.assertFalse(availability["available"])
                self.assertFalse(availability["synced"])
                self.assertEqual(availability["terms"], 0)
                current_items[0] = [paper(1)]
                llm.side_effect = AssertionError("switching back should reuse the durable cache")
                result = sync_mode.run_zotero_keyword_sync()
                self.assertEqual((result["extracted"], result["reused"]), (0, 1))
                self.assertEqual(store.get_keyword_library_snapshot("zotero", "user:123:OTHER001"), [])
                self.assertIsNone(store.keyword_library_snapshot_status("zotero", "user:123:OTHER001"))
                self.assertIsNotNone(store.keyword_library_snapshot_status("zotero", "user:123:ROOT0001"))
                self.assertEqual(llm.call_count, 2)


if __name__ == "__main__":
    unittest.main()
