"""Bounded Zotero reads preserve unseen state and never exceed the LLM budget."""

from __future__ import annotations

import json
import sqlite3
import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from config import ConfigurationLoadError, Settings, settings  # noqa: E402
from modes import zotero_keyword_sync as sync_mode  # noqa: E402
from utils.config_io import build_config_dict, flatten_config_dict, validate_config_document  # noqa: E402
from utils.daily_research_store import DailyResearchStore  # noqa: E402
from utils.llm_model_identity import ModelConfiguration  # noqa: E402
from utils.webui_trigger import (  # noqa: E402
    _write_status, enqueue_trigger_once, read_trigger_payload, trigger_status_directory,
)
from utils.zotero import ZoteroClient, ZoteroError, normalize_item  # noqa: E402
from utils.zotero_keyword_library import ZoteroKeywordLibrary  # noqa: E402


ROOT_COLLECTION = {"key": "ROOT0001", "name": "Synthetic reading", "parent": ""}
SCOPE = "user:123:ROOT0001"


def paper(number, *, title=None, doi="", tags=()):
    return {
        "key": f"P{number:07d}",
        "data": {
            "itemType": "journalArticle", "title": title or f"Synthetic paper {number}",
            "abstractNote": "Synthetic bibliographic content.", "DOI": doi,
            "dateAdded": "2026-01-01T00:00:00Z",
            "dateModified": f"2026-01-01T{number // 3600:02d}:{number // 60 % 60:02d}:{number % 60:02d}Z",
            "tags": [{"tag": tag} for tag in tags], "creators": [],
        },
    }


class Response:
    status_code = 200

    def __init__(self, payload, *, total=None):
        self.body = json.dumps(payload).encode()
        self.headers = {} if total is None else {"Total-Results": str(total)}
        self.closed = False

    def iter_content(self, chunk_size):
        yield self.body

    def close(self):
        self.closed = True


class ZoteroSession:
    """Honor pagination and ordering so assertions observe actual read volume."""

    def __init__(self, rows, *, collections=None, with_totals=True):
        self.rows = rows
        self.collections = collections or [ROOT_COLLECTION]
        self.with_totals = with_totals
        self.calls = []
        self.responses = []
        self.records_read = 0
        self.proxies = {}
        self.closed = False

    def get(self, url, *, params, **_kwargs):
        self.calls.append((url, dict(params)))
        if url.endswith("/collections"):
            response = Response([{
                "key": row["key"],
                "data": {"name": row["name"], "parentCollection": row["parent"]},
            } for row in self.collections])
        else:
            key = url.split("/collections/", 1)[1].split("/", 1)[0]
            rows = sorted(self.rows[key], key=lambda row: row["data"]["dateModified"], reverse=True)
            start, limit = params["start"], params["limit"]
            assert 1 <= limit <= 100
            assert params["sort"] == "dateModified" and params["direction"] == "desc"
            payload = rows[start:start + limit]
            self.records_read += len(payload)
            response = Response(payload, total=len(rows) if self.with_totals else None)
        self.responses.append(response)
        return response

    def close(self):
        self.closed = True


def extraction_response(prompt, **_kwargs):
    return json.dumps({"items": [
        {"identity": row["identity"], "terms": [{"term": row["title"], "weight": 0.8}]}
        for row in json.loads(prompt)["records"]
    ]})


class ZoteroReadLimitConfigTests(unittest.TestCase):
    def test_default_is_100_and_separate_from_daily_and_term_limits(self):
        flat = flatten_config_dict({})
        self.assertEqual(flat["zotero_max_papers_per_sync"], 100)
        config = build_config_dict(daily_max_papers_per_run=5, zotero_max_terms_per_item=7)
        self.assertEqual(config["zotero_keywords"]["max_papers_per_sync"], 100)
        self.assertEqual(config["daily_research"]["max_papers_per_run"], 5)
        self.assertEqual(config["zotero_keywords"]["max_terms_per_item"], 7)
        self.assertEqual(Settings().ZOTERO_MAX_PAPERS_PER_SYNC, 100)

    def test_explicit_limits_round_trip_and_load_into_worker(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / "synthetic-config.json"
            for limit in (1, 100, 173, 2000):
                with self.subTest(limit=limit):
                    config = build_config_dict(zotero_max_papers_per_sync=limit)
                    validate_config_document(config)
                    flat = flatten_config_dict(config)
                    self.assertEqual(flat["zotero_max_papers_per_sync"], limit)
                    self.assertEqual(build_config_dict(**flat)["zotero_keywords"]["max_papers_per_sync"], limit)
                    path.write_text(json.dumps(config))
                    worker = Settings(PROJECT_ROOT=root)
                    worker.load_from_search_config(path)
                    self.assertEqual(worker.ZOTERO_MAX_PAPERS_PER_SYNC, limit)

    def test_invalid_limits_fail_save_document_validation_and_worker_load(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / "synthetic-config.json"
            for invalid in (0, -1, 2001, 1.5, "100", None, True, False, [], {}):
                with self.subTest(value=invalid):
                    with self.assertRaisesRegex(ValueError, "max_papers_per_sync"):
                        build_config_dict(zotero_max_papers_per_sync=invalid)
                    config = {"zotero_keywords": {"max_papers_per_sync": invalid}}
                    with self.assertRaisesRegex(ValueError, "max_papers_per_sync"):
                        validate_config_document(config)
                    path.write_text(json.dumps(config))
                    with self.assertRaises(ConfigurationLoadError):
                        Settings(PROJECT_ROOT=root).load_from_search_config(path)

    def test_webui_save_accepts_field_and_unrelated_save_retains_its_value(self):
        from modern_webui import backend

        saved = [build_config_dict(zotero_max_papers_per_sync=150)]
        with tempfile.TemporaryDirectory() as directory, patch.object(
            backend, "DEFAULT_CONFIG_PATH", Path(directory) / "runtime/config.json"
        ), patch.object(backend, "DEFAULT_ENV_PATH", Path(directory) / ".env"), patch.object(
            backend, "flat_config", side_effect=lambda: flatten_config_dict(saved[0])
        ), patch.object(backend, "read_env", return_value={}), patch.object(
            backend, "write_env"
        ), patch.object(backend, "write_config_json", side_effect=lambda config: saved.__setitem__(0, config)), patch.object(
            backend, "_invalidate_runtime_caches"
        ), patch.object(backend, "public_settings", return_value={}):
            backend.save_settings({"zotero_max_papers_per_sync": 37}, {})
            backend.save_settings({"zotero_max_terms_per_item": 6}, {})
            self.assertEqual(saved[0]["zotero_keywords"]["max_papers_per_sync"], 37)
            with self.assertRaisesRegex(backend.ModernWebUIError, "max_papers_per_sync"):
                backend.save_settings({"zotero_max_papers_per_sync": 0}, {})
            self.assertEqual(saved[0]["zotero_keywords"]["max_papers_per_sync"], 37)


class ZoteroBoundedReadTests(unittest.TestCase):
    def setUp(self):
        for name in ("_METADATA_CACHE", "_SERVER_BACKOFFS"):
            isolated = patch.dict(f"utils.zotero.{name}", clear=True)
            isolated.start()
            self.addCleanup(isolated.stop)

    def read(self, session, limit, *, collections=None, selected=None):
        return ZoteroClient("synthetic-key", session=session).selected_items(
            "user", "123", selected or ["ROOT0001"],
            collections or [ROOT_COLLECTION], limit,
        )

    def test_cap_stops_reads_and_returns_the_newest_items_in_a_collection(self):
        session = ZoteroSession({"ROOT0001": [paper(index) for index in range(1, 9)]})
        items, included = self.read(session, 3)
        self.assertEqual([row["key"] for row in items], ["P0000008", "P0000007", "P0000006"])
        self.assertEqual((session.records_read, items.read_count, included), (3, 3, 1))
        self.assertTrue(items.truncated)
        self.assertEqual([params["limit"] for _, params in session.calls], [3])
        self.assertTrue(all(response.closed for response in session.responses))

    def test_later_page_uses_only_the_remaining_budget(self):
        session = ZoteroSession({"ROOT0001": [paper(index) for index in range(140)]})
        items, _ = self.read(session, 105)
        self.assertEqual(len(items), 105)
        self.assertEqual(session.records_read, 105)
        self.assertEqual([(params["start"], params["limit"]) for _, params in session.calls], [(0, 100), (100, 5)])
        self.assertTrue(items.truncated)

    def test_exact_limit_and_smaller_complete_reads_are_not_truncated(self):
        for count, limit in ((0, 1), (1, 1), (99, 100), (100, 100), (101, 101), (2000, 2000)):
            with self.subTest(count=count, limit=limit):
                session = ZoteroSession({"ROOT0001": [paper(index) for index in range(count)]})
                items, _ = self.read(session, limit)
                self.assertEqual((len(items), session.records_read), (count, count))
                self.assertFalse(items.truncated)

    def test_upper_limit_stops_a_larger_library_without_error(self):
        session = ZoteroSession({"ROOT0001": [paper(index) for index in range(2003)]})
        items, _ = self.read(session, 2000)
        self.assertEqual((len(items), session.records_read, len(session.calls)), (2000, 2000, 20))
        self.assertTrue(items.truncated)

    def test_reaching_budget_never_requests_a_later_collection(self):
        collections = [ROOT_COLLECTION, {"key": "CHILD001", "name": "Child", "parent": "ROOT0001"}]
        session = ZoteroSession({"CHILD001": [paper(1), paper(2)], "ROOT0001": [paper(3)]})
        items, included = self.read(session, 2, collections=collections)
        self.assertEqual(included, 2)
        self.assertEqual(len(session.calls), 1)
        self.assertIn("CHILD001", session.calls[0][0])
        self.assertTrue(items.truncated)

    def test_cross_collection_aliases_merge_with_one_shared_read_budget(self):
        collections = [ROOT_COLLECTION, {"key": "CHILD001", "name": "Child", "parent": "ROOT0001"}]
        session = ZoteroSession({
            "CHILD001": [paper(1, doi="10.1000/synthetic", tags=["child"])],
            "ROOT0001": [paper(2, doi="10.1000/synthetic", tags=["root"]), paper(3)],
        })
        items, included = self.read(session, 3, collections=collections, selected=["ROOT0001", "CHILD001"])
        self.assertEqual((len(items), included, session.records_read), (2, 2, 3))
        self.assertFalse(items.truncated)
        merged = next(row for row in items if row["identity"] == "doi:10.1000/synthetic")
        self.assertEqual(set(merged["tags"]), {"child", "root"})
        self.assertEqual([params["limit"] for _, params in session.calls], [3, 2])

    def test_missing_count_header_is_conservative_at_the_limit(self):
        for limit, truncated in ((3, True), (4, False)):
            with self.subTest(limit=limit):
                session = ZoteroSession({"ROOT0001": [paper(1), paper(2), paper(3)]}, with_totals=False)
                items, _ = self.read(session, limit)
                self.assertEqual(items.truncated, truncated)
                self.assertEqual(session.records_read, 3)

    def test_invalid_limit_never_calls_zotero(self):
        session = ZoteroSession({"ROOT0001": []})
        for invalid in (0, -1, 2001, 1.5, True, None, "100"):
            with self.subTest(value=invalid), self.assertRaises(ZoteroError):
                self.read(session, invalid)
        self.assertEqual(session.calls, [])

    def test_oversized_response_does_not_silently_accept_an_unbounded_page(self):
        session = ZoteroSession({"ROOT0001": []})
        with patch.object(session, "get", return_value=Response([paper(1), paper(2)])):
            with self.assertRaisesRegex(ZoteroError, "本次请求上限"):
                self.read(session, 1)


class ZoteroPartialSnapshotTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.store = DailyResearchStore(Path(self.temp.name) / "daily.db")
        self.llm = Mock(side_effect=extraction_response)
        self.library = ZoteroKeywordLibrary(self.store, self.llm)

    def sync(self, papers, *, truncated=False, scope="ROOT0001"):
        return self.library.sync_items(
            [normalize_item(row) for row in papers], library_kind="user", library_id="123",
            collection_keys=[scope], truncated=truncated,
        )

    def state(self):
        with self.store._connect() as connection:
            return {
                table: [tuple(row) for row in connection.execute(f"SELECT * FROM {table} ORDER BY 1, 2, 3")]
                for table in ("keyword_library_items", "keyword_library_entries", "keyword_library_sync_state")
            }

    def test_partial_replaces_observed_items_preserves_unread_and_updates_receipt(self):
        self.sync([paper(1), paper(2)])
        old = next(row for row in self.store.get_keyword_library_snapshot("zotero", SCOPE) if row["item_key"] == "item:P0000002")
        result = self.sync([paper(1, title="Updated synthetic paper"), paper(3)], truncated=True)
        rows = self.store.get_keyword_library_snapshot("zotero", SCOPE)
        self.assertEqual({row["item_key"] for row in rows}, {"item:P0000001", "item:P0000002", "item:P0000003"})
        self.assertEqual(next(row for row in rows if row["item_key"] == "item:P0000002"), old)
        self.assertEqual((result["items"], result["stored_items"], result["preserved"]), (2, 3, 1))
        self.assertEqual((result["terms"], result["stored_terms"]), (2, 3))
        receipt = self.store.keyword_library_snapshot_status("zotero", SCOPE)
        self.assertEqual((receipt["items"], receipt["terms"]), (3, 3))

    def test_repeated_partial_reuses_cache_without_rewriting_unseen_rows(self):
        self.sync([paper(1), paper(2)])
        before = self.state()
        result = self.sync([paper(1)], truncated=True)
        self.assertEqual((result["extracted"], result["reused"], result["preserved"]), (0, 1, 1))
        self.assertFalse(result["updated"])
        self.assertEqual(self.state(), before)
        self.assertEqual(self.llm.call_count, 1)

    def test_complete_read_prunes_removed_items_after_partial_runs(self):
        self.sync([paper(1), paper(2)])
        self.sync([paper(3)], truncated=True)
        result = self.sync([paper(1), paper(3)])
        self.assertFalse(result["truncated"])
        self.assertEqual(result["stored_items"], 2)
        self.assertEqual({row["item_key"] for row in self.store.get_keyword_library_snapshot("zotero", SCOPE)}, {"item:P0000001", "item:P0000003"})
        receipt = self.store.keyword_library_snapshot_status("zotero", SCOPE)
        self.assertEqual((receipt["items"], receipt["terms"]), (2, 2))

    def test_empty_partial_retains_data_while_empty_complete_clears_it(self):
        self.sync([paper(1)])
        result = self.sync([], truncated=True)
        self.assertEqual((result["items"], result["stored_items"]), (0, 1))
        self.assertEqual(self.sync([])["stored_items"], 0)
        self.assertEqual(self.store.get_keyword_library_snapshot("zotero", SCOPE), [])

    def test_partial_never_imports_another_scopes_items(self):
        self.sync([paper(1)])
        result = self.sync([paper(2)], truncated=True, scope="OTHER001")
        self.assertEqual(result["stored_items"], 1)
        self.assertEqual([row["item_key"] for row in self.store.get_keyword_library_snapshot("zotero", "user:123:OTHER001")], ["item:P0000002"])
        self.assertEqual(len(self.store.get_keyword_library_snapshot("zotero", SCOPE)), 1)

    def test_partial_can_keep_more_than_one_runs_2000_items(self):
        rows = [{"item_key": f"item:{index}", "terms": [{"term": "synthetic", "weight": 0.5}]} for index in range(2000)]
        self.store.replace_keyword_library_snapshot("zotero", SCOPE, rows)
        result = self.store.replace_keyword_library_snapshot(
            "zotero", SCOPE, [{"item_key": "item:new", "terms": [{"term": "new synthetic", "weight": 0.5}]}],
            preserve_missing=True,
        )
        self.assertEqual((result["items"], result["terms"]), (2001, 2001))
        self.assertEqual(self.store.keyword_library_snapshot_status("zotero", SCOPE)["items"], 2001)

    def test_transaction_failure_rolls_back_data_and_receipt_for_both_modes(self):
        self.sync([paper(1), paper(2)])
        before = self.state()
        with self.store._connect() as connection:
            connection.execute("""
                CREATE TRIGGER reject_synthetic_term BEFORE INSERT ON keyword_library_entries
                WHEN NEW.term = 'force synthetic failure'
                BEGIN SELECT RAISE(ABORT, 'synthetic transaction failure'); END
            """)
        for preserve_missing in (False, True):
            with self.subTest(preserve_missing=preserve_missing), self.assertRaises(sqlite3.IntegrityError):
                self.store.replace_keyword_library_snapshot("zotero", SCOPE, [{
                    "item_key": "item:P0000001", "terms": [{"term": "force synthetic failure", "weight": 0.5}],
                }], preserve_missing=preserve_missing)
            self.assertEqual(self.state(), before)


class ZoteroReadLimitWorkflowTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.store = DailyResearchStore(self.root / "daily.db")
        self.session = ZoteroSession({"ROOT0001": [paper(index) for index in range(1, 8)]})
        self.config = {
            "zotero": {"library_kind": "user", "library_id": "123", "collection_keys": ["ROOT0001"]},
            "zotero_keywords": {"max_papers_per_sync": 5},
        }
        self.llm = Mock(side_effect=extraction_response)
        self.agent = SimpleNamespace(
            cheap_model_config=ModelConfiguration(
                api_key="synthetic-key", base_url="https://llm.example.test/v1", model_name="synthetic-model",
            ),
            _call_cheap_llm=self.llm,
            cheap_client=SimpleNamespace(close=Mock()), smart_client=SimpleNamespace(close=Mock()),
        )
        patches = [
            patch.dict("utils.zotero._METADATA_CACHE", clear=True),
            patch.dict("utils.zotero._SERVER_BACKOFFS", clear=True),
            patch.object(settings, "DAILY_RESEARCH_DB_PATH", self.store.db_path),
            patch.object(settings, "TOKEN_TRACKING_ENABLED", False),
            patch.object(settings, "ZOTERO_KEYWORDS_ENABLED", True),
            patch.object(settings, "ZOTERO_AUTO_SYNC_ENABLED", True),
            patch.object(settings, "ZOTERO_SYNC_FREQUENCY", "weekly"),
            patch.object(sync_mode, "TRIGGER_DATA_DIR", self.root / "tasks"),
            patch.object(sync_mode, "read_env", return_value={"ZOTERO_API_KEY": "synthetic-key"}),
            patch("utils.config_io.read_config_json", side_effect=lambda: self.config),
            patch.object(sync_mode, "ZoteroClient", side_effect=lambda key, **kwargs: ZoteroClient(key, session=self.session, **kwargs)),
            patch("agents.analysis_agent.AnalysisAgent", return_value=self.agent),
        ]
        for patcher in patches:
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_manual_and_weekly_sync_obey_saved_limit_and_report_partial_completion(self):
        request_path, _ = enqueue_trigger_once(sync_mode.TRIGGER_DATA_DIR, "zotero_keyword_sync")
        request = read_trigger_payload(request_path)
        _write_status(sync_mode.TRIGGER_DATA_DIR, request, "running", started_at="2026-01-01T00:00:00+00:00")
        result = sync_mode.run_zotero_keyword_sync(request_id=request["request_id"])
        self.assertEqual((result["items"], result["read_count"], result["max_papers"]), (5, 5, 5))
        self.assertTrue(result["truncated"])
        self.assertEqual(sum(len(json.loads(call.args[0])["records"]) for call in self.llm.call_args_list), 5)
        status_path = trigger_status_directory(sync_mode.TRIGGER_DATA_DIR) / f"{request['request_id']}.json"
        status = json.loads(status_path.read_text())
        self.assertEqual(status["progress"]["papers_total"], 5)
        self.assertIn("本次限量同步完成", status["result_summary"])
        self.assertIn("上限（5 篇）", status["result_summary"])
        self.assertIn("旧文献已保留", status["result_summary"])

        self.config["zotero_keywords"]["max_papers_per_sync"] = 2
        before = self.session.records_read
        weekly = sync_mode.run_zotero_keyword_sync(scheduled=True, today=date(2026, 1, 5))
        self.assertEqual(self.session.records_read - before, 2)
        self.assertEqual((weekly["items"], weekly["reused"], weekly["stored_items"]), (2, 2, 5))
        self.assertEqual(self.llm.call_count, 1)
        self.assertTrue(self.session.closed)

    def test_missing_saved_limit_defaults_to_100_in_the_real_workflow(self):
        self.config["zotero_keywords"] = {}
        self.session.rows["ROOT0001"] = [paper(index) for index in range(101)]
        result = sync_mode.run_zotero_keyword_sync()
        self.assertEqual((result["items"], self.session.records_read, result["max_papers"]), (100, 100, 100))
        self.assertTrue(result["truncated"])

    def test_partial_scope_switch_removes_old_scope_without_mixing_its_terms(self):
        self.store.replace_keyword_library_snapshot("zotero", "user:123:OTHER001", [{
            "item_key": "item:old", "terms": [{"term": "old scope only", "weight": 0.7}],
        }])
        result = sync_mode.run_zotero_keyword_sync()
        self.assertEqual(result["stored_items"], 5)
        self.assertIsNone(self.store.keyword_library_snapshot_status("zotero", "user:123:OTHER001"))
        self.assertNotIn("old scope only", {row["term"] for row in self.store.get_keyword_library_terms("zotero")})

    def test_library_changes_during_pagination_preserve_snapshot_without_llm_use(self):
        self.config["zotero_keywords"]["max_papers_per_sync"] = 150
        self.session.rows["ROOT0001"] = [paper(index) for index in range(160)]
        self.store.replace_keyword_library_snapshot("zotero", SCOPE, [{
            "item_key": "item:old", "terms": [{"term": "old synthetic term", "weight": 0.7}],
        }])
        before = self.store.get_keyword_library_snapshot("zotero", SCOPE)
        receipt = self.store.keyword_library_snapshot_status("zotero", SCOPE)
        original_get = self.session.get

        def changing_library(*args, **kwargs):
            response = original_get(*args, **kwargs)
            response.headers["Last-Modified-Version"] = str(len(self.session.calls))
            return response

        with patch.object(self.session, "get", side_effect=changing_library):
            with self.assertRaisesRegex(ZoteroError, "文库在读取过程中发生变化"):
                sync_mode.run_zotero_keyword_sync()
        self.llm.assert_not_called()
        self.assertEqual(self.store.get_keyword_library_snapshot("zotero", SCOPE), before)
        self.assertEqual(self.store.keyword_library_snapshot_status("zotero", SCOPE), receipt)
        self.assertLessEqual(self.session.records_read, 150)

    def test_parent_notification_includes_limit_issue_without_extra_notification(self):
        import main

        result = sync_mode.run_zotero_keyword_sync()
        notifier = Mock()
        notifier.deliver_pending_workflow_results.return_value = {"sent": 1, "deferred": 0}
        with patch.object(settings, "ENABLE_NOTIFICATIONS", True), patch(
            "notifications.NotifierAgent", return_value=notifier
        ), patch("utils.daily_research_store.DailyResearchStore", return_value=self.store):
            main._notify_zotero_sync_result("a" * 32, result, None)
        notifier.enqueue_workflow_result.assert_called_once()
        notification = notifier.enqueue_workflow_result.call_args.args[2]
        self.assertTrue(notification.success)
        self.assertEqual(notification.summary["文献"], 5)
        self.assertEqual(notification.issues, [result["limit_summary"]])


if __name__ == "__main__":
    unittest.main()
