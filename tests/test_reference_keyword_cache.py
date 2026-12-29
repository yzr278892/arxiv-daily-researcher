"""Isolated PDF extraction, cache recovery, and source-library contracts."""

from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import tempfile
import textwrap
import unittest
from contextlib import ExitStack, redirect_stderr
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import fitz

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from agents import keyword_agent
from agents.keyword_agent import KeywordAgent
from config import settings
from modern_webui import backend
from utils.daily_research_store import DailyResearchStore


def model(**changes):
    values = {
        "model_name": "synthetic-reference-model", "api_key": "synthetic-secret-key",
        "base_url": "https://synthetic-model.example.test/v1", "temperature": 0.7,
        "parameter_mode": "auto", "reasoning_effort": "medium", "auth_mode": "api_key",
    }
    values.update(changes)
    return SimpleNamespace(**values)


class ReferenceKeywordCacheTests(unittest.TestCase):
    def setUp(self):
        self.context = ExitStack()
        self.addCleanup(self.context.close)
        self.root = Path(self.context.enter_context(tempfile.TemporaryDirectory()))
        self.pdf_root = self.root / "reference"
        self.pdf_root.mkdir()
        for name, value in {
            "DATA_DIR": self.root / "data", "REF_PDF_DIR": self.pdf_root,
            "ENABLE_REFERENCE_EXTRACTION": True, "TOKEN_TRACKING_ENABLED": False,
            "CHEAP_LLM": model(), "RESEARCH_CONTEXT": "synthetic private research context",
            "REFERENCE_COUNT_HIGH": 3, "REFERENCE_COUNT_MEDIUM": 6, "REFERENCE_COUNT_LOW": 3,
            "REFERENCE_WEIGHT_HIGH": 0.8, "REFERENCE_WEIGHT_MEDIUM": 0.5, "REFERENCE_WEIGHT_LOW": 0.3,
            "SIMILARITY_THRESHOLD": 1.0, "MAX_REFERENCE_KEYWORDS": 12,
        }.items():
            self.context.enter_context(patch.object(settings, name, value))
        self.build_client = self.context.enter_context(
            patch.object(keyword_agent, "build_llm_client", return_value=object())
        )
        self.context.enter_context(patch.object(type(settings), "get_merged_keywords", return_value={}))
        self.failures = {}
        self.outputs = {}
        self.chat = self.context.enter_context(
            patch.object(keyword_agent, "call_chat_completion", side_effect=self.complete)
        )
        self.agent = KeywordAgent()

    def pdf(self, filename, text=None):
        path = self.pdf_root / filename
        with fitz.open() as document:
            page = document.new_page()
            if text != "":
                page.insert_text((72, 72), text or f"Synthetic research excerpt for {filename}.")
            document.save(path)
        return path

    def complete(self, _client, **arguments):
        payload = json.loads(arguments["messages"][-1]["content"].split("\n", 1)[1])
        filename = payload["filename"]
        if filename in self.failures:
            raise self.failures[filename]
        content = self.outputs.get(filename, {
            "high_importance": [f"concept {Path(filename).stem}"],
            "medium_importance": [], "low_importance": [],
        })
        if isinstance(content, (dict, list)):
            content = json.dumps(content)
        return SimpleNamespace(
            usage=None, choices=[SimpleNamespace(message=SimpleNamespace(content=content))],
        )

    def cache(self):
        return json.loads(self.agent.cache_file.read_text(encoding="utf-8"))

    def requested_names(self):
        return [
            json.loads(call.kwargs["messages"][-1]["content"].split("\n", 1)[1])["filename"]
            for call in self.chat.call_args_list
        ]

    def test_more_than_five_pdfs_are_extracted_individually_and_reused(self):
        for index in range(6):
            self.pdf(f"paper-{index}.pdf")
        first = self.agent.generate_weighted_keywords()
        self.assertEqual(self.chat.call_count, 6)
        self.assertEqual(len(first), 6)
        cache = self.cache()
        for index in range(6):
            filename = f"paper-{index}.pdf"
            self.assertEqual(cache["pdf_keywords"][filename], {f"concept paper-{index}": 0.8})
            self.assertIn(filename, cache["pdf_hashes"])
            self.assertIn(filename, cache["pdf_extraction_fingerprints"])
        self.assertEqual(self.agent.generate_weighted_keywords(), first)
        self.assertEqual(self.chat.call_count, 6)
        prefixes = [call.kwargs["messages"][0] for call in self.chat.call_args_list]
        self.assertTrue(all(prefix == prefixes[0] for prefix in prefixes))
        self.assertEqual(prefixes[0]["role"], "system")
        encoded = self.agent.cache_file.read_text(encoding="utf-8")
        for private_value in (settings.RESEARCH_CONTEXT, settings.CHEAP_LLM.api_key, settings.CHEAP_LLM.base_url):
            self.assertNotIn(private_value, encoded)

    def test_failure_is_not_cached_as_success_and_only_the_failed_file_is_retried(self):
        for filename in ("alpha.pdf", "beta.pdf", "gamma.pdf"):
            self.pdf(filename)
        self.failures["beta.pdf"] = RuntimeError("provider unavailable api_key=synthetic-reference-credential")
        with self.assertLogs(keyword_agent.logger, level="WARNING") as logs, redirect_stderr(io.StringIO()):
            first = self.agent.generate_weighted_keywords()
        self.assertEqual(self.chat.call_count, 3)
        self.assertNotIn("concept beta", first)
        self.assertNotIn("beta.pdf", self.cache()["pdf_hashes"])
        self.assertIn("下次运行将重试", "\n".join(logs.output))
        self.assertNotIn("synthetic-reference-credential", "\n".join(logs.output))
        del self.failures["beta.pdf"]
        self.agent.generate_weighted_keywords()
        self.assertEqual(self.chat.call_count, 4)
        self.assertEqual(self.requested_names()[-1], "beta.pdf")
        self.assertIn("beta.pdf", self.cache()["pdf_hashes"])

    def test_interrupted_run_resumes_after_the_last_per_document_checkpoint(self):
        for index in range(4):
            self.pdf(f"resume-{index}.pdf")
        calls = 0

        def interrupted(client, **arguments):
            nonlocal calls
            calls += 1
            if calls == 3:
                raise KeyboardInterrupt("synthetic interruption")
            return self.complete(client, **arguments)

        self.chat.side_effect = interrupted
        with self.assertRaises(KeyboardInterrupt):
            self.agent.generate_weighted_keywords()
        completed = set(self.cache()["pdf_hashes"])
        self.assertEqual(len(completed), 2)
        self.assertEqual(set(self.cache()["pdf_keyword_tiers"]), completed)
        self.chat.reset_mock()
        self.chat.side_effect = self.complete
        resumed = KeywordAgent().generate_weighted_keywords()
        self.assertEqual(self.chat.call_count, 2)
        self.assertFalse(completed.intersection(self.requested_names()))
        self.assertEqual(len(resumed), 4)

    def test_changed_pdf_retries_independently_and_stale_terms_do_not_survive_a_failure(self):
        changed = self.pdf("changed.pdf")
        self.pdf("unchanged.pdf")
        self.agent.generate_weighted_keywords()
        previous_hash = self.cache()["pdf_hashes"][changed.name]
        changed.unlink()
        self.pdf(changed.name, text="A different synthetic excerpt.")
        self.failures[changed.name] = RuntimeError("synthetic extraction failure")
        self.assertEqual(self.agent.generate_weighted_keywords(), {"concept unchanged": 0.8})
        self.assertEqual(self.chat.call_count, 3)
        self.assertNotIn(changed.name, self.cache()["pdf_hashes"])
        del self.failures[changed.name]
        self.outputs[changed.name] = {
            "high_importance": ["replacement concept"], "medium_importance": [], "low_importance": [],
        }
        result = self.agent.generate_weighted_keywords()
        self.assertEqual(self.chat.call_count, 4)
        self.assertIn("replacement concept", result)
        self.assertNotIn("concept changed", result)
        self.assertNotEqual(self.cache()["pdf_hashes"][changed.name], previous_hash)

    def test_empty_tiers_are_cacheable_but_missing_or_malformed_results_are_retryable(self):
        self.pdf("empty.pdf")
        empty = {"high_importance": [], "medium_importance": [], "low_importance": []}
        for content in (None, "", "{}", [], {**empty, "high_importance": [42]}):
            with self.subTest(content=content):
                self.agent.cache_file.unlink(missing_ok=True)
                self.outputs["empty.pdf"] = content
                self.agent.generate_weighted_keywords()
                self.assertNotIn("empty.pdf", self.cache()["pdf_hashes"])
                self.outputs["empty.pdf"] = empty
                self.assertEqual(self.agent.generate_weighted_keywords(), {})
                self.assertIn("empty.pdf", self.cache()["pdf_hashes"])
        calls = self.chat.call_count
        self.assertEqual(self.agent.generate_weighted_keywords(), {})
        self.assertEqual(self.chat.call_count, calls)

    def test_unreadable_pdf_and_hash_failure_remain_retryable_without_model_calls(self):
        path = self.pdf("unreadable.pdf", text="")
        self.assertEqual(self.agent.generate_weighted_keywords(), {})
        self.chat.assert_not_called()
        self.assertNotIn(path.name, self.cache()["pdf_hashes"])
        path.unlink()
        self.pdf(path.name)
        with patch.object(self.agent, "_calculate_pdf_hash", return_value=""):
            self.assertEqual(self.agent.generate_weighted_keywords(), {})
        self.chat.assert_not_called()
        self.agent.generate_weighted_keywords()
        self.chat.assert_called_once()

    def test_legacy_hash_only_entries_are_reextracted_instead_of_skipped_forever(self):
        paths = [self.pdf(f"legacy-{index}.pdf") for index in range(6)]
        self.agent.cache_file.parent.mkdir(parents=True)
        self.agent.cache_file.write_text(json.dumps({
            "pdf_hashes": {path.name: self.agent._calculate_pdf_hash(path) for path in paths},
            "pdf_keywords": {path.name: {"old mixed term": 0.8} for path in paths[:5]},
            "keywords": {"old mixed term": 0.8},
        }), encoding="utf-8")
        result = self.agent.generate_weighted_keywords()
        self.assertEqual(self.chat.call_count, 6)
        self.assertNotIn("old mixed term", result)
        self.assertEqual(self.cache()["schema_version"], 2)

    def test_extraction_context_counts_and_model_identity_invalidate_the_cache(self):
        self.pdf("contract.pdf")
        self.agent.generate_weighted_keywords()
        fingerprints = {self.cache()["pdf_extraction_fingerprints"]["contract.pdf"]}
        changes = [
            ("RESEARCH_CONTEXT", "another synthetic context"),
            ("REFERENCE_COUNT_HIGH", 2),
            ("CHEAP_LLM", model(model_name="another-synthetic-model")),
            ("CHEAP_LLM", model(base_url="https://another-model.example.test/v1")),
            ("CHEAP_LLM", model(reasoning_effort="high")),
        ]
        for name, value in changes:
            with self.subTest(name=name, value=value), patch.object(settings, name, value):
                calls = self.chat.call_count
                KeywordAgent().generate_weighted_keywords()
                self.assertEqual(self.chat.call_count, calls + 1)
                fingerprints.add(self.cache()["pdf_extraction_fingerprints"]["contract.pdf"])
        self.assertEqual(len(fingerprints), len(changes) + 1)

    def test_weight_and_similarity_changes_are_applied_locally_without_model_calls(self):
        self.pdf("weights.pdf")
        self.outputs["weights.pdf"] = {
            "high_importance": ["quantum sensor", "quantum sensors"],
            "medium_importance": ["atomic clock"], "low_importance": ["interferometer"],
        }
        self.agent.generate_weighted_keywords()
        fingerprint = self.cache()["pdf_extraction_fingerprints"]["weights.pdf"]
        with patch.object(settings, "REFERENCE_WEIGHT_HIGH", 0.2), patch.object(settings, "SIMILARITY_THRESHOLD", 0.9):
            result = self.agent.generate_weighted_keywords()
        self.assertEqual(self.chat.call_count, 1)
        self.assertEqual(len(result), 3)
        self.assertEqual(result["atomic clock"], 0.5)
        self.assertTrue(any(term.startswith("quantum") and weight == 0.2 for term, weight in result.items()))
        self.assertEqual(self.cache()["pdf_extraction_fingerprints"]["weights.pdf"], fingerprint)
        self.assertEqual(self.cache()["pdf_keywords"]["weights.pdf"]["quantum sensor"], 0.2)

    def test_frozen_model_and_subscription_account_match_the_client_for_the_whole_run(self):
        self.pdf("account.pdf")
        with patch.object(settings, "CHEAP_LLM", model(auth_mode="subscription")), patch(
            "utils.subscription_state.selected_account", return_value={"client_id": "synthetic-account-a"}
        ) as selected:
            first = KeywordAgent()
            first.generate_weighted_keywords()
            fingerprint = self.cache()["pdf_extraction_fingerprints"]["account.pdf"]
            selected.return_value = {"client_id": "synthetic-account-b"}
            first.generate_weighted_keywords()
            self.assertEqual(self.chat.call_count, 1)
            self.assertEqual(self.cache()["pdf_extraction_fingerprints"]["account.pdf"], fingerprint)
            KeywordAgent().generate_weighted_keywords()
            self.assertEqual(self.chat.call_count, 2)
            self.assertNotEqual(self.cache()["pdf_extraction_fingerprints"]["account.pdf"], fingerprint)
        self.assertEqual(first.model_config.subscription_account_id, "synthetic-account-a")
        self.assertEqual(self.build_client.call_args.kwargs["model_config"].subscription_account_id, "synthetic-account-b")
        encoded = self.agent.cache_file.read_text(encoding="utf-8")
        self.assertNotIn("synthetic-account-a", encoded)
        self.assertNotIn("synthetic-account-b", encoded)

    def test_file_removal_updates_cache_sqlite_and_keyword_panel_without_new_model_calls(self):
        first = self.pdf("alpha.pdf")
        second = self.pdf("beta.pdf")
        store = DailyResearchStore(self.root / "isolated.db")
        self.agent.generate_weighted_keywords()
        self.agent.sync_keyword_library(store)
        self.assertEqual(len(store.get_keyword_library_snapshot("reference", "reference-pdfs")), 2)
        first.unlink()
        self.assertEqual(self.agent.generate_weighted_keywords(), {"concept beta": 0.8})
        self.agent.sync_keyword_library(store)
        snapshot = store.get_keyword_library_snapshot("reference", "reference-pdfs")
        self.assertEqual([row["item_key"] for row in snapshot], ["beta.pdf"])
        for field in ("pdf_hashes", "pdf_keyword_tiers", "pdf_keywords", "pdf_extraction_fingerprints"):
            self.assertNotIn("alpha.pdf", self.cache()[field])
        with patch.object(backend, "configured_data_dir", return_value=settings.DATA_DIR):
            self.assertEqual(backend.extracted_keywords(), [{"keyword": "concept beta", "weight": 0.8}])
            second.unlink()
            self.assertEqual(self.agent.generate_weighted_keywords(), {})
            self.agent.sync_keyword_library(store)
            self.assertEqual(backend.extracted_keywords(), [])
        self.assertEqual(store.get_keyword_library_snapshot("reference", "reference-pdfs"), [])
        self.assertEqual(self.chat.call_count, 2)

    def test_sqlite_mirroring_consumes_prepared_results_without_retrying_failures(self):
        self.pdf("pending.pdf")
        self.failures["pending.pdf"] = RuntimeError("synthetic provider failure")
        store = DailyResearchStore(self.root / "isolated.db")
        self.agent.get_all_keywords(use_manual_source=False)
        self.agent.sync_keyword_library(store)
        self.assertEqual(self.chat.call_count, 1)
        del self.failures["pending.pdf"]
        self.agent.sync_keyword_library(store)
        self.assertEqual(self.chat.call_count, 2)
        row = store.get_keyword_library_snapshot("reference", "reference-pdfs")[0]
        self.assertEqual(row["terms"][0]["term"], "concept pending")

    def test_failed_checkpoint_write_preserves_the_last_complete_cache(self):
        self.pdf("durable.pdf")
        self.agent.generate_weighted_keywords()
        previous = self.agent.cache_file.read_bytes()
        with patch.object(keyword_agent.os, "replace", side_effect=OSError("synthetic disk failure")):
            self.assertFalse(self.agent._save_cache({"keywords": {"new": 1.0}}))
        self.assertEqual(self.agent.cache_file.read_bytes(), previous)
        self.assertEqual(list(self.agent.cache_file.parent.glob("*.tmp")), [])

    def test_file_order_and_derived_terms_are_stable_while_manual_order_is_preserved(self):
        paths = [self.pdf(name) for name in ("zeta.pdf", "Alpha.pdf", "beta.pdf")]
        reversed_directory = SimpleNamespace(glob=lambda _pattern: iter(reversed(paths)))
        with patch.object(settings, "REF_PDF_DIR", reversed_directory):
            self.agent.generate_weighted_keywords()
        self.assertEqual(self.requested_names(), ["Alpha.pdf", "beta.pdf", "zeta.pdf"])
        manual = {"manual zeta": 1.0, "manual alpha": 1.0}
        with patch.object(type(settings), "get_merged_keywords", return_value=manual):
            merged = self.agent.get_all_keywords()
        self.assertEqual(list(merged), [
            "manual zeta", "manual alpha", "concept Alpha", "concept beta", "concept zeta",
        ])

    def test_reference_limit_is_global_and_can_change_without_reextracting_or_limiting_manual_terms(self):
        self.pdf("limits.pdf")
        self.pdf("other.pdf")
        self.outputs["limits.pdf"] = {
            "high_importance": ["gamma", "alpha", "beta"],
            "medium_importance": ["epsilon", "delta"], "low_importance": ["zeta"],
        }
        self.outputs["other.pdf"] = {
            "high_importance": ["omega"], "medium_importance": [], "low_importance": [],
        }
        with patch.object(settings, "MAX_REFERENCE_KEYWORDS", 2):
            self.assertEqual(list(self.agent.generate_weighted_keywords()), ["alpha", "beta"])
            fingerprint = self.cache()["pdf_extraction_fingerprints"]["limits.pdf"]
            self.assertEqual(len(self.cache()["pdf_keywords"]["limits.pdf"]), 6)
            with patch.object(type(settings), "get_merged_keywords", return_value={"manual one": 1.0, "manual two": 1.0}):
                self.assertEqual(len(self.agent.get_all_keywords()), 4)
        with patch.object(settings, "MAX_REFERENCE_KEYWORDS", 5):
            self.assertEqual(list(self.agent.generate_weighted_keywords()), ["alpha", "beta", "gamma", "omega", "delta"])
        with patch.object(settings, "MAX_REFERENCE_KEYWORDS", 1):
            self.assertEqual(self.agent.generate_weighted_keywords(), {"alpha": 0.8})
            self.assertEqual(self.cache()["keywords"], {"alpha": 0.8})
        self.assertEqual(self.chat.call_count, 2)
        self.assertEqual(self.cache()["pdf_extraction_fingerprints"]["limits.pdf"], fingerprint)

    def test_reference_limit_applies_after_fuzzy_deduplication_and_keeps_the_highest_weights(self):
        self.pdf("deduplicate.pdf")
        self.outputs["deduplicate.pdf"] = {
            "high_importance": ["alpha sensor", "alpha sensors", "beta clock"],
            "medium_importance": ["medium concept"], "low_importance": [],
        }
        with patch.object(settings, "MAX_REFERENCE_KEYWORDS", 2), patch.object(settings, "SIMILARITY_THRESHOLD", 0.9):
            self.assertEqual(self.agent.generate_weighted_keywords(), {"alpha sensor": 0.8, "beta clock": 0.8})
            with patch.object(settings, "REFERENCE_WEIGHT_MEDIUM", 0.9):
                self.assertEqual(self.agent.generate_weighted_keywords(), {"medium concept": 0.9, "alpha sensor": 0.8})
        self.assertEqual(self.chat.call_count, 1)

    def test_reference_limit_rejects_invalid_values_before_reading_or_model_calls(self):
        self.pdf("limit-validation.pdf")
        for value in (0, -1, True, 1.5, "invalid", None):
            with self.subTest(value=value), patch.object(settings, "MAX_REFERENCE_KEYWORDS", value):
                with self.assertRaisesRegex(ValueError, "数量上限"):
                    self.agent.generate_weighted_keywords()
        self.chat.assert_not_called()
        self.assertFalse(self.agent.cache_file.exists())

    def test_equal_weight_fuzzy_matches_and_per_file_terms_ignore_insertion_order(self):
        with patch.object(settings, "SIMILARITY_THRESHOLD", 0.9):
            for terms in (
                {"quantum sensors": 0.8, "quantum sensor": 0.8},
                {"quantum sensor": 0.8, "quantum sensors": 0.8},
            ):
                self.assertEqual(self.agent._deduplicate_keywords(terms), {"quantum sensor": 0.8})
        for terms in (["zeta", "alpha"], ["alpha", "zeta"]):
            weighted = self.agent._weight_keyword_tiers({
                "high_importance": terms, "medium_importance": [], "low_importance": [],
            })
            self.assertEqual(list(weighted), ["alpha", "zeta"])

    def test_reference_order_and_fingerprints_match_across_python_hash_seeds(self):
        for name in ("zeta.pdf", "alpha.pdf", "beta.pdf", "delta.pdf"):
            self.pdf(name)
        script = textwrap.dedent('''
            import json, logging, sys
            from pathlib import Path
            from types import SimpleNamespace
            from unittest.mock import patch
            logging.disable(logging.CRITICAL)
            from agents import keyword_agent
            from agents.keyword_agent import KeywordAgent
            from config import settings
            from utils.daily_research_fingerprints import stage_input_fingerprint
            from utils.daily_research_store import DailyResearchStore
            settings.REF_PDF_DIR = Path(sys.argv[1])
            settings.DATA_DIR = Path(sys.argv[2])
            settings.ENABLE_REFERENCE_EXTRACTION = True
            settings.TOKEN_TRACKING_ENABLED = False
            settings.RESEARCH_CONTEXT = "stable synthetic reference context"
            settings.SIMILARITY_THRESHOLD = 1.0
            settings.REFERENCE_COUNT_HIGH = 3
            settings.REFERENCE_COUNT_MEDIUM = 6
            settings.REFERENCE_COUNT_LOW = 3
            settings.REFERENCE_WEIGHT_HIGH = 0.8
            settings.REFERENCE_WEIGHT_MEDIUM = 0.5
            settings.REFERENCE_WEIGHT_LOW = 0.3
            settings.CHEAP_LLM = SimpleNamespace(
                api_key="synthetic-key", base_url="https://synthetic.example.test/v1",
                model_name="synthetic-model", parameter_mode="auto", reasoning_effort="medium",
            )
            def complete(_client, **arguments):
                payload = json.loads(arguments["messages"][-1]["content"].split("\\n", 1)[1])
                name = Path(payload["filename"]).stem
                result = {"high_importance": [f"zeta term {name}", f"alpha term {name}"],
                          "medium_importance": [], "low_importance": []}
                return SimpleNamespace(usage=None, choices=[SimpleNamespace(
                    message=SimpleNamespace(content=json.dumps(result)))])
            with patch.object(keyword_agent, "build_llm_client", return_value=object()), patch.object(
                keyword_agent, "call_chat_completion", side_effect=complete
            ), patch.object(type(settings), "get_merged_keywords", return_value={}):
                agent = KeywordAgent()
                cold = agent.generate_weighted_keywords()
                warm = agent.generate_weighted_keywords()
                store = DailyResearchStore(settings.DATA_DIR / "isolated.db")
                agent.sync_keyword_library(store)
                second = agent.sync_keyword_library(store)
                rows = store.get_keyword_library_snapshot("reference", "reference-pdfs")
                print(json.dumps({
                    "cold": list(cold.items()), "warm": list(warm.items()),
                    "fingerprint": stage_input_fingerprint(list(warm.items())),
                    "source_fingerprints": [row["fingerprint"] for row in rows],
                    "mirrored_again": second["reference"]["updated"],
                }))
        ''')
        results = []
        for seed in ("1", "7", "23"):
            process = subprocess.run(
                [sys.executable, "-c", script, str(self.pdf_root), str(self.root / f"seed-{seed}")],
                env={**os.environ, "PYTHONHASHSEED": seed},
                capture_output=True, text=True, timeout=30, check=True,
            )
            # The isolated config loader may announce its missing optional
            # runtime file before the child prints the actual comparison row.
            result = json.loads(process.stdout.splitlines()[-1])
            self.assertEqual(result["cold"], result["warm"])
            self.assertFalse(result["mirrored_again"])
            results.append(result)
        self.assertTrue(all(result == results[0] for result in results))


if __name__ == "__main__":
    unittest.main()
