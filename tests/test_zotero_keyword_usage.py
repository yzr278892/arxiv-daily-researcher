"""Persist Zotero extraction usage across completion, failure and recovery."""

from __future__ import annotations

import json
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from agents.analysis_agent import AnalysisAgent  # noqa: E402
from config import settings  # noqa: E402
from modes import zotero_keyword_sync as sync_mode  # noqa: E402
from utils.daily_research_store import DailyResearchStore  # noqa: E402
from utils.llm_model_identity import ModelConfiguration  # noqa: E402
from utils.token_counter import token_counter  # noqa: E402
from utils.zotero_keyword_library import ZoteroKeywordExtractionError  # noqa: E402


class ZoteroKeywordUsageTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.store = DailyResearchStore(self.root / "daily.db")
        token_counter.reset()
        self.addCleanup(token_counter.reset)
        self.items = [{
            "identity": "item:TEST0001", "key": "TEST0001",
            "title": "Synthetic sensing research", "abstract": "Synthetic abstract.",
        }]
        self.completed_calls = 0
        self.stop_after_first_batch = None

        def llm(prompt, **_kwargs):
            if self.stop_after_first_batch is not None and self.completed_calls:
                raise self.stop_after_first_batch
            AnalysisAgent._record_token_usage("synthetic-model", 0, {
                "prompt_tokens": 130, "completion_tokens": 20,
                "prompt_tokens_details": {"cached_tokens": 30},
            })
            self.completed_calls += 1
            return json.dumps({"items": [
                {"identity": row["identity"], "terms": [
                    {"term": "sensing", "weight": 0.8},
                ]}
                for row in json.loads(prompt)["records"]
            ]})

        self.agent = SimpleNamespace(
            cheap_model_config=ModelConfiguration(
                api_key="synthetic-key", base_url="https://llm.example.test/v1",
                model_name="synthetic-model",
            ),
            _call_cheap_llm=Mock(side_effect=llm),
            cheap_client=SimpleNamespace(close=Mock()),
            smart_client=SimpleNamespace(close=Mock()),
        )
        client = SimpleNamespace(
            collections=Mock(return_value=[]),
            selected_items=Mock(side_effect=lambda *_args: (self.items, 1)),
            session=SimpleNamespace(close=Mock()),
        )
        patches = [
            patch.object(settings, "ZOTERO_KEYWORDS_ENABLED", True),
            patch.object(settings, "TOKEN_TRACKING_ENABLED", True),
            patch.object(settings, "DAILY_RESEARCH_DB_PATH", self.store.db_path),
            patch.object(sync_mode, "DailyResearchStore", return_value=self.store),
            patch.object(sync_mode, "safe_zotero_progress", return_value=True),
            patch.object(sync_mode, "read_env", return_value={"ZOTERO_API_KEY": "synthetic-key"}),
            patch.object(sync_mode, "ZoteroClient", return_value=client),
            patch("agents.analysis_agent.AnalysisAgent", return_value=self.agent),
            patch("utils.config_io.read_config_json", return_value={}),
            patch("utils.config_io.flatten_config_dict", return_value={
                "zotero_library_kind": "user", "zotero_library_id": "123",
                "zotero_collection_keys": ["ROOT0001"],
            }),
        ]
        for patcher in patches:
            patcher.start()
            self.addCleanup(patcher.stop)

    def multiple_batches(self):
        self.items = [
            {**self.items[0], "identity": f"item:TEST{index:04d}", "key": f"TEST{index:04d}"}
            for index in range(1, 12)
        ]

    def assert_usage(self, *, calls, runs):
        self.assertEqual(self.store.get_token_usage_summary(), {
            "prompt": 100 * calls, "cached_prompt": 30 * calls,
            "completion": 20 * calls, "total": 150 * calls, "runs": runs,
        })
        with self.store._connect() as connection:
            modes = {row[0] for row in connection.execute("SELECT DISTINCT mode FROM run_token_usage")}
            self.assertEqual(modes, {"zotero_keyword_sync"} if calls else set())
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM daily_runs").fetchone()[0], 0)

    def test_completed_sync_records_separate_token_buckets_without_a_daily_run(self):
        token_counter.add("previous-task", 900, 100)
        self.store.set_app_state("daily_run_phase", "synthetic unchanged daily status")

        result = sync_mode.run_zotero_keyword_sync()

        self.assertEqual(result["extracted"], 1)
        self.assert_usage(calls=1, runs=1)
        self.assertEqual(self.store.get_app_state("daily_run_phase"), "synthetic unchanged daily status")

    def test_failed_sync_and_same_request_retry_keep_both_attempts_usage(self):
        self.multiple_batches()
        request_id = "a" * 32
        self.stop_after_first_batch = RuntimeError("synthetic provider unavailable")

        with self.assertRaises(ZoteroKeywordExtractionError):
            sync_mode.run_zotero_keyword_sync(request_id=request_id)

        self.assert_usage(calls=1, runs=1)
        self.stop_after_first_batch = None
        result = sync_mode.run_zotero_keyword_sync(request_id=request_id)

        self.assertEqual((result["extracted"], result["reused"]), (1, 10))
        self.assert_usage(calls=2, runs=2)
        self.assertEqual(self.completed_calls, 2)

    def test_interrupted_sync_records_completed_batches_before_reraising(self):
        self.multiple_batches()
        self.stop_after_first_batch = KeyboardInterrupt()

        with self.assertRaises(KeyboardInterrupt):
            sync_mode.run_zotero_keyword_sync()

        self.assert_usage(calls=1, runs=1)
        self.agent.cheap_client.close.assert_called_once()
        self.agent.smart_client.close.assert_called_once()

    def test_all_cached_sync_does_not_count_previous_execution_again(self):
        sync_mode.run_zotero_keyword_sync()
        self.agent._call_cheap_llm.side_effect = AssertionError("cached input must not call a model")

        result = sync_mode.run_zotero_keyword_sync()

        self.assertEqual((result["extracted"], result["reused"]), (0, 1))
        self.assert_usage(calls=1, runs=1)

    def test_disabled_tracking_does_not_persist_stale_usage(self):
        token_counter.add("previous-task", 900, 100)
        with patch.object(settings, "TOKEN_TRACKING_ENABLED", False):
            result = sync_mode.run_zotero_keyword_sync()

        self.assertEqual(result["extracted"], 1)
        self.assert_usage(calls=0, runs=0)

    def test_usage_write_failure_does_not_fail_a_successful_sync(self):
        with patch.object(self.store, "record_token_usage", side_effect=sqlite3.OperationalError(
            "synthetic write failure"
        )), self.assertLogs(sync_mode.logger, level="WARNING") as logged:
            result = sync_mode.run_zotero_keyword_sync()

        self.assertEqual(result["extracted"], 1)
        self.assertIn("Token 用量写入失败", "\n".join(logged.output))
        self.assert_usage(calls=0, runs=0)


if __name__ == "__main__":
    unittest.main()
