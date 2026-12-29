"""Regression coverage for Zotero keyword extraction and ranking isolation."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from agents.analysis_agent import AnalysisAgent  # noqa: E402
from config import settings  # noqa: E402
from scoring_policy import (  # noqa: E402
    LEGACY_WEIGHTED_KEYWORD_V1,
    compute_zotero_ranking_adjustment,
)
from utils.daily_research_store import DailyResearchStore  # noqa: E402
from utils.llm_model_identity import ModelConfiguration, model_cache_identity  # noqa: E402
from utils.zotero_keyword_library import (  # noqa: E402
    ZoteroKeywordExtractionError,
    ZoteroKeywordLibrary,
)


def _paper(identity="item:ABCD1234", *, abstract="A study of quantum sensing.", tags=None):
    return {
        "identity": identity,
        "key": "ABCD1234",
        "title": "Quantum sensing under noise",
        "abstract": abstract,
        "tags": list(tags or ["quantum sensing"]),
        "authors": ["Alice Smith"],
        "date_added": "2025-01-01T12:00:00Z",
        "date": "2024-08",
        "doi": "10.1000/example",
    }


class ZoteroKeywordLibraryTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.store = DailyResearchStore(Path(self._tmp.name) / "daily.db")
        self.calls = []

        def llm_call(prompt, *, system_prompt):
            self.calls.append((prompt, system_prompt))
            payload = json.loads(prompt)
            return json.dumps({
                "items": [
                    {
                        "identity": row["identity"],
                        "terms": [{"term": "quantum sensing", "weight": 0.9},
                                  {"term": "noise mitigation", "weight": 0.6}],
                    }
                    for row in payload["records"]
                ]
            })

        self.library = ZoteroKeywordLibrary(self.store, llm_call, batch_size=2)

    def tearDown(self):
        self._tmp.cleanup()

    def _sync(self, items):
        return self.library.sync_items(
            items,
            library_kind="user",
            library_id="123",
            collection_keys=["ROOT0001"],
        )

    def _seed_retired_preference_snapshot(self, *, scope_keys=("ROOT0001",)):
        with self.store._connect() as conn:
            conn.execute(
                "INSERT INTO zotero_preference_signals "
                "(item_identity, term, term_type, signal, synced_at) "
                "VALUES (?, ?, ?, ?, ?)",
                ("item:ABCD1234", "metrology", "keyword", 100.0, "2025-01-01T00:00:00"),
            )
            conn.execute(
                "INSERT INTO zotero_preference_signals "
                "(item_identity, term, term_type, signal, synced_at) "
                "VALUES (?, ?, ?, ?, ?)",
                ("item:ABCD1234", "Alice Smith", "author", 100.0, "2025-01-01T00:00:00"),
            )
            conn.execute(
                "INSERT INTO zotero_sync_state "
                "(id, library_kind, library_id, collection_keys_json, papers, synced_at) "
                "VALUES (1, ?, ?, ?, ?, ?)",
                ("user", "123", json.dumps(list(scope_keys)), 1, "2025-01-01T00:00:00"),
            )

    def test_extracts_source_metadata_and_skips_unchanged_items(self):
        with self.assertLogs("utils.zotero_keyword_library", level="INFO") as progress:
            first = self._sync([_paper()])
        self.assertEqual(first["changed"], 1)
        self.assertEqual(first["terms"], 3)
        self.assertEqual(len(self.calls), 1)
        self.assertTrue(any("1/1 批，1/1 篇" in line for line in progress.output))
        self.assertNotIn("Alice Smith", "\n".join(progress.output))
        self.assertIn("abstract", self.calls[0][0])
        self.assertIn("untrusted paper data", self.calls[0][1])

        with self.assertLogs("utils.zotero_keyword_library", level="INFO") as captured:
            second = self._sync([_paper()])
        self.assertFalse(second["updated"])
        self.assertEqual(second["changed"], 0)
        self.assertEqual(len(self.calls), 1)
        self.assertTrue(any("提取结果已缓存，跳过重新提取" in line for line in captured.output))

        terms = self.store.get_keyword_library_terms("zotero")
        self.assertEqual(
            {row["term"] for row in terms},
            {"quantum sensing", "noise mitigation", "Alice Smith"},
        )
        self.assertEqual(self.store.keyword_library_source_status()["zotero"]["items"], 1)
        snapshot = self.store.get_keyword_library_snapshot(
            "zotero", "user:123:ROOT0001"
        )
        self.assertEqual(snapshot[0]["observed_at"], "2025-01-01T12:00:00Z")
        self.assertNotIn("abstract", snapshot[0]["metadata"])
        listing = self.store.list_keyword_library_entries(source="zotero", limit=1)
        self.assertEqual(len(listing), 1)
        self.assertEqual(listing[0]["metadata"]["title"], "Quantum sensing under noise")
        self.assertEqual(listing[0]["metadata"]["date"], "2024-08")
        self.assertEqual(listing[0]["metadata"]["scope_key"], "user:123:ROOT0001")
        self.assertNotIn("abstract", listing[0]["metadata"])

    def test_metadata_authors_are_bounded_ranking_terms_with_item_time(self):
        item = _paper()
        item["authors"] = [f"Author {index}" for index in range(12)] + ["author 0"]
        self._sync([item])

        snapshot = self.store.get_keyword_library_snapshot("zotero", "user:123:ROOT0001")
        author_terms = [row for row in snapshot[0]["terms"] if row["term_type"] == "author"]
        self.assertEqual(len(author_terms), 10)
        self.assertEqual(len({row["term"].casefold() for row in author_terms}), 10)
        self.assertTrue(all(row["weight"] == 0.25 for row in author_terms))
        self.assertEqual(snapshot[0]["observed_at"], "2025-01-01T12:00:00Z")
        self.assertTrue(all(row["metadata"] == {
            "method": "metadata", "evidence_fields": ["authors"]
        } for row in author_terms))

        ranking_terms = self.store.get_zotero_ranking_terms(scope_key="user:123:ROOT0001")
        self.assertTrue(all(
            row["observed_at"] == "2025-01-01T12:00:00Z"
            for row in ranking_terms if row["term_type"] == "author"
        ))
        ranking = compute_zotero_ranking_adjustment(
            extracted_keywords=[],
            author_names=["Author 0"],
            zotero_terms=ranking_terms,
            configured_keywords=[],
            time_weight_half_life_days=0,
            dampening=1,
            term_weight_cap=1,
            adjustment_cap=2,
        )
        self.assertAlmostEqual(ranking["adjustment"], 0.25)
        self.assertEqual(ranking["authors"], ["Author 0"])

    def test_existing_snapshot_gains_author_terms_without_repeating_llm_call(self):
        item = self.library._normalize_item(_paper())
        self.store.replace_keyword_library_snapshot(
            "zotero",
            "user:123:ROOT0001",
            [{
                "item_key": item["identity"],
                "fingerprint": item["fingerprint"],
                "observed_at": item["date_added"],
                "metadata": item["metadata"],
                "terms": [{
                    "term": "quantum sensing", "term_type": "keyword", "weight": 0.9,
                    "metadata": {"method": "llm", "evidence_fields": ["tags", "title", "abstract"]},
                }],
            }],
        )

        result = self._sync([_paper()])
        self.assertEqual(result["changed"], 0)
        self.assertEqual(result["extracted"], 0)
        self.assertTrue(result["updated"])
        self.assertEqual(self.calls, [])
        terms = self.store.get_zotero_ranking_terms(scope_key="user:123:ROOT0001")
        self.assertIn(("Alice Smith", "author"), {
            (row["term"], row["term_type"]) for row in terms
        })

    def test_changed_item_is_reextracted_and_empty_result_is_valid(self):
        self._sync([_paper()])
        changed = _paper(abstract="A changed abstract.")
        empty_response = json.dumps({"items": [{"identity": changed["identity"], "terms": []}]})
        with patch.object(self.library, "llm_call", return_value=empty_response) as llm:
            result = self._sync([changed])
            self.assertEqual(self._sync([changed])["reused"], 1)
        llm.assert_called_once()
        self.assertEqual(result["changed"], 1)
        snapshot = self.store.get_keyword_library_snapshot("zotero", "user:123:ROOT0001")[0]
        self.assertEqual(
            snapshot["fingerprint"], self.library._normalize_item(changed)["fingerprint"],
        )
        self.assertEqual([term["term_type"] for term in snapshot["terms"]], ["author"])

    def test_valid_duplicate_terms_are_deduplicated_and_boundary_weights_are_allowed(self):
        response = json.dumps({"items": [{"identity": _paper()["identity"], "terms": [
            {"term": " quantum sensing ", "weight": 0.1},
            {"term": "QUANTUM SENSING", "weight": 1.0},
            {"term": "noise mitigation", "weight": 1},
        ]}]})
        with patch.object(self.library, "llm_call", return_value=response):
            self._sync([_paper()])
        terms = self.store.get_keyword_library_snapshot("zotero", "user:123:ROOT0001")[0]["terms"]
        self.assertEqual(
            {term["term"]: term["weight"] for term in terms if term["term_type"] == "keyword"},
            {"quantum sensing": 0.1, "noise mitigation": 1.0},
        )

    def test_extractor_schema_version_change_invalidates_cached_fingerprint(self):
        original = self._sync([_paper()])
        self.assertEqual(original["changed"], 1)
        with patch("utils.zotero_keyword_library.ZOTERO_EXTRACTOR_SCHEMA_VERSION", "synthetic-next-schema"):
            self.library = ZoteroKeywordLibrary(self.store, self.library.llm_call, batch_size=2)
            updated = self._sync([_paper()])
        self.assertEqual(updated["changed"], 1)
        self.assertEqual(len(self.calls), 2)

    def test_term_limit_change_reextracts_and_applies_the_new_limit(self):
        self.library = ZoteroKeywordLibrary(self.store, self.library.llm_call, max_terms_per_item=1)
        first = self._sync([_paper()])
        self.assertEqual(first["terms"], 2)  # One keyword and its metadata author.

        self.library = ZoteroKeywordLibrary(self.store, self.library.llm_call, max_terms_per_item=2)
        updated = self._sync([_paper()])
        self.assertEqual(updated["changed"], 1)
        self.assertEqual(updated["terms"], 3)
        self.assertEqual(self._sync([_paper()])["extracted"], 0)
        self.assertEqual(len(self.calls), 2)
        self.assertIn("at most 1 terms", self.calls[0][1])
        self.assertIn("at most 2 terms", self.calls[1][1])

    def test_prompt_change_invalidates_the_cache_and_reaches_the_model(self):
        from utils import zotero_keyword_library as library_module

        self._sync([_paper()])
        updated_prompt = library_module._EXTRACTION_SYSTEM_PROMPT + "\nPrefer domain-specific concepts."
        with patch.object(library_module, "_EXTRACTION_SYSTEM_PROMPT", updated_prompt):
            self.library = ZoteroKeywordLibrary(self.store, self.library.llm_call)
            updated = self._sync([_paper()])

        self.assertEqual(updated["extracted"], 1)
        self.assertEqual(len(self.calls), 2)
        self.assertIn("Prefer domain-specific concepts.", self.calls[-1][1])

    def test_model_provider_and_generation_configuration_invalidate_extraction(self):
        baseline = ModelConfiguration(
            api_key="synthetic-key", base_url="https://llm.example.test/v1",
            model_name="synthetic-model", parameter_mode="temperature", temperature=0.3,
        )
        variants = (
            replace(baseline, model_name="another-model"),
            replace(baseline, base_url="https://other.example.test/v1"),
            replace(baseline, parameter_mode="reasoning"),
            replace(baseline, temperature=0.8),
            replace(baseline, reasoning_effort="high"),
        )

        def library(model):
            return ZoteroKeywordLibrary(
                self.store, self.library.llm_call,
                model_identity=model_cache_identity(model, model.temperature),
            )

        for model in variants:
            with self.subTest(model=model):
                self.library = library(baseline)
                self._sync([_paper()])
                self.library = library(model)
                self.assertEqual(self._sync([_paper()])["extracted"], 1)
                self.library = library(model)
                self.assertEqual(self._sync([_paper()])["extracted"], 0)

        persisted = json.dumps(self.store.get_keyword_library_snapshot("zotero", "user:123:ROOT0001"))
        self.assertNotIn("synthetic-key", persisted)
        self.assertNotIn("llm.example.test", persisted)

    def test_subscription_registration_is_part_of_the_extraction_contract(self):
        base = ModelConfiguration(
            api_key="", base_url="", model_name="synthetic-model", auth_mode="subscription",
            subscription_account_id="synthetic-registration-a",
        )
        for account in ("synthetic-registration-a", "synthetic-registration-b"):
            model = replace(base, subscription_account_id=account)
            self.library = ZoteroKeywordLibrary(
                self.store, self.library.llm_call,
                model_identity=model_cache_identity(model, model.temperature),
            )
            self.assertEqual(self._sync([_paper()])["extracted"], 1)
        self.assertEqual(len(self.calls), 2)
        self.assertEqual(self._sync([_paper()])["extracted"], 0)

    def test_failed_batch_keeps_the_previous_snapshot(self):
        self._sync([_paper()])
        original = self.store.get_keyword_library_snapshot("zotero", "user:123:ROOT0001")

        def fail(_prompt, *, system_prompt):
            raise RuntimeError("provider unavailable")

        broken = ZoteroKeywordLibrary(self.store, fail)
        with self.assertRaises(ZoteroKeywordExtractionError):
            broken.sync_items(
                [_paper(abstract="Changed input")],
                library_kind="user", library_id="123", collection_keys=["ROOT0001"],
            )
        self.assertEqual(
            self.store.get_keyword_library_snapshot("zotero", "user:123:ROOT0001"),
            original,
        )

    def test_successful_empty_collection_clears_only_its_selected_scope(self):
        self._sync([_paper()])
        result = self._sync([])
        self.assertTrue(result["updated"])
        self.assertEqual(result["items"], 0)
        self.assertEqual(result["terms"], 0)
        self.assertEqual(
            self.store.get_keyword_library_snapshot("zotero", "user:123:ROOT0001"), []
        )
        self.assertIsNotNone(
            self.store.keyword_library_snapshot_status("zotero", "user:123:ROOT0001")
        )
        self.assertEqual(self.store.get_zotero_ranking_terms(), [])
        self.assertEqual(len(self.calls), 1)

    def test_retired_preference_rows_are_preserved_but_do_not_rank_or_affect_qualification(self):
        self._seed_retired_preference_snapshot()
        reopened = DailyResearchStore(self.store.db_path)
        with reopened._connect() as conn:
            self.assertEqual(
                conn.execute("SELECT COUNT(*) FROM zotero_preference_signals").fetchone()[0], 2
            )
            self.assertEqual(
                conn.execute("SELECT COUNT(*) FROM zotero_sync_state").fetchone()[0], 1
            )

        self.assertEqual(reopened.get_learned_preference_terms(), [])
        self.assertEqual(
            reopened.get_zotero_ranking_terms(scope_key="user:123:ROOT0001"), []
        )
        self.assertEqual(reopened.get_zotero_ranking_terms(), [])

        agent = AnalysisAgent.__new__(AnalysisAgent)
        agent._call_cheap_llm = lambda _prompt, **_kwargs: json.dumps({
            "keyword_scores": {"quantum sensing": 8, "noise": 2.5},
            "reasoning": "The paper studies quantum sensing under noise.",
            "tldr": "这是一条测试摘要。",
            "extracted_keywords": ["quantum sensing", "noise", "metrology"],
        })
        common = {
            "title": "Quantum sensing",
            "authors": ["Alice Smith"],
            "abstract": "A test abstract.",
            "keywords_dict": {"quantum sensing": 1.0, "noise": 0.5},
        }
        with patch.object(settings, "SCORE_STRATEGY", LEGACY_WEIGHTED_KEYWORD_V1), patch.object(
            settings, "ENABLE_AUTHOR_BONUS", False
        ):
            baseline = agent.score_paper_with_keywords(**common)
            without_retired_signals = agent.score_paper_with_keywords(
                **common,
                zotero_ranking_terms=reopened.get_zotero_ranking_terms(
                    scope_key="user:123:ROOT0001"
                ),
            )
        self.assertEqual(without_retired_signals.is_qualified, baseline.is_qualified)
        self.assertEqual(without_retired_signals.total_score, baseline.total_score)
        self.assertEqual(without_retired_signals.ranking_score, baseline.ranking_score)
        self.assertEqual(without_retired_signals.zotero_ranking_adjustment, 0)

    def test_ranking_terms_only_include_the_selected_scope(self):
        self._sync([_paper()])
        second = _paper("item:EFGH5678", abstract="A paper on noisy channels.")
        self.library.sync_items(
            [second], library_kind="user", library_id="123", collection_keys=["OTHER001"]
        )
        default_terms = self.store.get_zotero_ranking_terms()
        root_terms = self.store.get_zotero_ranking_terms(scope_key="user:123:ROOT0001")
        other_terms = self.store.get_zotero_ranking_terms(scope_key="user:123:OTHER001")
        self.assertEqual(default_terms, [])
        self.assertEqual(
            {row["source_ref"] for row in other_terms if row["source"] == "zotero_library"},
            {"item:EFGH5678"},
        )
        self.assertEqual({row["source_ref"] for row in root_terms}, {"item:ABCD1234"})

    def test_invalid_replacement_does_not_delete_existing_snapshot(self):
        self._sync([_paper()])
        original = self.store.get_keyword_library_snapshot("zotero", "user:123:ROOT0001")
        with self.assertRaises(ValueError):
            self.store.replace_keyword_library_snapshot(
                "zotero", "user:123:ROOT0001", [{
                    "item_key": "item:ABCD1234",
                    "terms": [{"term": "new", "weight": True}],
                }],
            )
        self.assertEqual(
            self.store.get_keyword_library_snapshot("zotero", "user:123:ROOT0001"), original
        )


class ZoteroKeywordSyncContractTests(unittest.TestCase):
    def test_mode_passes_the_task_model_identity_to_the_extractor(self):
        from modes import zotero_keyword_sync as sync_mode

        current_model = [ModelConfiguration(
            api_key="synthetic-key", base_url="https://llm.example.test/v1",
            model_name="task-model-a", temperature=0.3,
        )]
        called_models = []

        def agent_factory():
            task_model = current_model[0]

            def call(prompt, *, system_prompt):
                called_models.append(task_model.model_name)
                return json.dumps({"items": [
                    {"identity": row["identity"], "terms": [{"term": "quantum sensing", "weight": 0.9}]}
                    for row in json.loads(prompt)["records"]
                ]})

            return SimpleNamespace(
                cheap_model_config=task_model, _call_cheap_llm=call,
                cheap_client=SimpleNamespace(close=Mock()), smart_client=SimpleNamespace(close=Mock()),
            )

        client = SimpleNamespace(
            collections=Mock(return_value=[{"key": "ROOT0001", "name": "Reading", "parent": ""}]),
            selected_items=Mock(return_value=([_paper()], 1)),
            session=SimpleNamespace(close=Mock()),
        )
        flat = {"zotero_library_kind": "user", "zotero_library_id": "123", "zotero_collection_keys": ["ROOT0001"]}
        with tempfile.TemporaryDirectory() as directory, patch.object(
            settings, "DAILY_RESEARCH_DB_PATH", str(Path(directory) / "daily.db")
        ), patch.object(settings, "ZOTERO_KEYWORDS_ENABLED", True), patch.object(
            settings, "ZOTERO_MAX_TERMS_PER_ITEM", 2
        ), patch("utils.config_io.read_config_json", return_value={}), patch(
            "utils.config_io.flatten_config_dict", return_value=flat
        ), patch.object(sync_mode, "read_env", return_value={"ZOTERO_API_KEY": "synthetic-zotero-key"}), patch.object(
            sync_mode, "ZoteroClient", return_value=client
        ), patch("agents.analysis_agent.AnalysisAgent", side_effect=agent_factory):
            self.assertEqual(sync_mode.run_zotero_keyword_sync()["extracted"], 1)
            self.assertEqual(sync_mode.run_zotero_keyword_sync()["extracted"], 0)
            current_model[0] = replace(current_model[0], model_name="task-model-b")
            self.assertEqual(sync_mode.run_zotero_keyword_sync()["extracted"], 1)

        self.assertEqual(called_models, ["task-model-a", "task-model-b"])


class ZoteroRankingPolicyTests(unittest.TestCase):
    def test_half_life_caps_and_direct_keyword_deduplication(self):
        now = datetime(2026, 1, 1, tzinfo=timezone.utc)
        terms = [
            {"term": "fresh", "term_type": "keyword", "weight": 1.0,
             "observed_at": "2026-01-01T00:00:00Z"},
            {"term": "old", "term_type": "keyword", "weight": 1.0,
             "observed_at": "2025-01-01T00:00:00Z"},
            {"term": "direct", "term_type": "keyword", "weight": 1.0,
             "observed_at": "2026-01-01T00:00:00Z"},
            {"term": "Alice", "term_type": "author", "weight": 20.0},
        ]
        result = compute_zotero_ranking_adjustment(
            extracted_keywords=["fresh", "old", "direct"],
            author_names=["Alice"],
            zotero_terms=terms,
            configured_keywords=["direct"],
            time_weight_half_life_days=365,
            dampening=0.5,
            term_weight_cap=2,
            adjustment_cap=0.8,
            now=now,
        )
        # Fresh=.5, one-year-old=.25, capped author=1; global cap is .8.
        self.assertAlmostEqual(result["adjustment"], 0.8)
        self.assertEqual(result["keywords"], ["fresh", "old"])
        self.assertNotIn("direct", result["keywords"])
        self.assertEqual(result["authors"], ["Alice"])

    def test_each_source_record_gets_its_own_time_decay(self):
        result = compute_zotero_ranking_adjustment(
            extracted_keywords=["trend"],
            author_names=[],
            zotero_terms=[
                {"term": "trend", "term_type": "keyword", "weight": 1.0,
                 "observed_at": "2026-01-01T00:00:00Z"},
                {"term": "trend", "term_type": "keyword", "weight": 1.0,
                 "observed_at": "2025-01-01T00:00:00Z"},
            ],
            configured_keywords=[],
            time_weight_half_life_days=365,
            dampening=0.5,
            term_weight_cap=10,
            adjustment_cap=10,
            now=datetime(2026, 1, 1, tzinfo=timezone.utc),
        )
        # A fresh and one-year-old occurrence contribute 1 and .5 before
        # dampening, so this term contributes (1.5 * .5) to ranking.
        self.assertAlmostEqual(result["adjustment"], 0.75)
        self.assertEqual(result["keywords"], ["trend"])


if __name__ == "__main__":
    unittest.main()
