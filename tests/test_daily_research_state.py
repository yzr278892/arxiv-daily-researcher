import json
import sys
import tempfile
import unittest
from contextlib import ExitStack
from datetime import datetime, timezone
from pathlib import Path
from threading import Event
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from agents.analysis_agent import WeightedScoreResponse  # noqa: E402
from config import Settings, settings  # noqa: E402
from modes import daily_research as daily_research_module  # noqa: E402
from modes.daily_research import (  # noqa: E402
    DailyResearchPipeline,
    _keyword_configuration_error,
    _load_zotero_ranking_terms,
    _score_or_hydrate_paper,
)
from sources.base_source import PaperMetadata  # noqa: E402
from utils.daily_research_errors import PaperStageError  # noqa: E402
from utils.daily_research_fingerprints import build_stage_input_fingerprints  # noqa: E402
from utils.daily_research_store import DailyResearchStore  # noqa: E402


def _paper():
    return PaperMetadata(
        paper_id="2501.12345v1",
        title="A paper",
        authors=["Alice"],
        abstract="An abstract",
        published_date=datetime.now(timezone.utc),
        url="https://arxiv.org/abs/2501.12345v1",
        source="arxiv",
    )


def _score():
    return WeightedScoreResponse(
        total_score=4,
        keyword_scores={"quantum": 4},
        author_bonus=0,
        expert_authors_found=[],
        passing_score=3,
        is_qualified=True,
        reasoning="relevant",
        tldr="A concise TLDR",
        extracted_keywords=["quantum"],
    )


class _Agent:
    deep_template = {"modules": []}

    def __init__(self, score_result=None, translation_result="中文摘要"):
        self.score_result = score_result or _score()
        self.translation_result = translation_result
        self.score_calls = 0
        self.score_kwargs = []
        self.translation_calls = 0
        self.external_tldr_calls = 0

    def score_paper_with_keywords(self, **_kwargs):
        self.score_calls += 1
        self.score_kwargs.append(_kwargs)
        if isinstance(self.score_result, BaseException):
            raise self.score_result
        return self.score_result

    def translate_abstract(self, _abstract):
        self.translation_calls += 1
        if isinstance(self.translation_result, BaseException):
            raise self.translation_result
        return self.translation_result

    def translate_tldr(self, _tldr):
        self.external_tldr_calls += 1
        return "这篇论文给出了外部摘要所述的主要结果。"


class DailyResearchStateTests(unittest.TestCase):
    def test_semantic_scholar_translation_defaults_to_enabled(self):
        self.assertTrue(Settings.model_fields["TRANSLATE_SEMANTIC_SCHOLAR_TLDR"].default)

    def test_reference_extraction_can_be_the_only_keyword_source(self):
        self.assertIsNone(_keyword_configuration_error(None, [], True))
        self.assertIsNone(
            _keyword_configuration_error({"reference term": 0.8}, [], True)
        )
        self.assertIn(
            "未产出关键词", _keyword_configuration_error({}, [], True) or ""
        )
        self.assertIn(
            "未启用", _keyword_configuration_error(None, [], False) or ""
        )

    def _run_score_or_hydrate(self, store, run_id, paper, agent, keywords):
        return _score_or_hydrate_paper(
            run_id,
            "arxiv",
            paper,
            agent,
            keywords,
            {},
            __import__("threading").Lock(),
            store,
        )

    def test_translation_failure_is_typed_and_does_not_mark_score_failed(self):
        with tempfile.TemporaryDirectory() as temp_dir, patch.object(
            settings, "DAILY_RESEARCH_PERSISTENCE_ENABLED", True
        ):
            store = DailyResearchStore(Path(temp_dir) / "daily.db")
            paper = _paper()
            agent = _Agent(translation_result=RuntimeError("backend is down"))
            run_id = store.start_run(1)

            with self.assertRaises(PaperStageError) as raised:
                self._run_score_or_hydrate(store, run_id, paper, agent, {"quantum": 1.0})
            self.assertEqual(raised.exception.stage, "translation")
            store.update_error(run_id, "arxiv", paper.paper_id, str(raised.exception), raised.exception.stage)

            record = store.get_paper_record("arxiv", paper.paper_id)
            self.assertEqual(record["score_status"], "succeeded")
            self.assertEqual(record["translation_status"], "failed")
            self.assertIsNotNone(record["score_json"])

    def test_qualified_score_is_automatically_favorited_when_enabled(self):
        with tempfile.TemporaryDirectory() as temp_dir, patch.object(
            settings, "AUTO_FAVORITE_QUALIFIED_PAPERS", True
        ):
            store = DailyResearchStore(Path(temp_dir) / "daily.db")
            paper = _paper()
            run_id = store.start_run(1)

            self._run_score_or_hydrate(store, run_id, paper, _Agent(), {"quantum": 1.0})

            preference = store.get_paper_preference("arxiv", paper.paper_id)
            self.assertIsNotNone(preference)
            self.assertEqual(preference["preference"], "like")
            self.assertEqual(preference["title"], paper.title)

    def test_qualified_score_is_not_automatically_favorited_when_disabled(self):
        with tempfile.TemporaryDirectory() as temp_dir, patch.object(
            settings, "AUTO_FAVORITE_QUALIFIED_PAPERS", False
        ):
            store = DailyResearchStore(Path(temp_dir) / "daily.db")
            paper = _paper()
            run_id = store.start_run(1)

            self._run_score_or_hydrate(store, run_id, paper, _Agent(), {"quantum": 1.0})

            self.assertIsNone(store.get_paper_preference("arxiv", paper.paper_id))

    def test_score_fingerprint_change_rescores_an_incomplete_paper(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            store = DailyResearchStore(Path(temp_dir) / "daily.db")
            paper = _paper()
            first_agent = _Agent()
            first_run = store.start_run(1)
            self._run_score_or_hydrate(store, first_run, paper, first_agent, {"quantum": 1.0})
            store.update_error(first_run, "arxiv", paper.paper_id, "analysis later", "analysis")

            changed_agent = _Agent()
            retry_run = store.start_run(1)
            self._run_score_or_hydrate(
                store, retry_run, paper, changed_agent, {"quantum": 0.5, "sensing": 1.0}
            )

            self.assertEqual(changed_agent.score_calls, 1)
            self.assertEqual(changed_agent.translation_calls, 0)
            record = store.get_paper_record("arxiv", paper.paper_id)
            self.assertEqual(record["score_status"], "succeeded")
            self.assertEqual(record["translation_status"], "succeeded")

    def test_independent_stage_hash_changes_keep_other_outputs(self):
        for changed_stage in ("score", "translation", "analysis"):
            with self.subTest(stage=changed_stage), tempfile.TemporaryDirectory() as temp_dir:
                store = DailyResearchStore(Path(temp_dir) / "daily.db")
                paper = _paper()
                run_id = store.start_run(1)
                fingerprints = {stage: stage + "-v1" for stage in ("score", "translation", "analysis")}
                store.upsert_paper_seen(run_id, "arxiv", paper, fingerprints)
                with store._connect() as conn:
                    conn.execute("UPDATE daily_papers SET score_json = '{}', abstract_cn = '合成译文', "
                                 "analysis_json = '{\"content\":\"synthetic\"}', score_status = 'succeeded', "
                                 "translation_status = 'succeeded', analysis_status = 'succeeded'")
                fingerprints[changed_stage] += "-changed"
                store.upsert_paper_seen(run_id, "arxiv", paper, fingerprints)
                record = store.get_paper_record("arxiv", paper.paper_id)
                for stage, column in (("score", "score_json"), ("translation", "abstract_cn"), ("analysis", "analysis_json")):
                    self.assertEqual(record[column] is None, stage == changed_stage)
                    self.assertEqual(record[stage + "_status"], "pending" if stage == changed_stage else "succeeded")

    def test_stable_inputs_reuse_persisted_score_and_translation(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            store = DailyResearchStore(Path(temp_dir) / "daily.db")
            paper = _paper()
            first_agent = _Agent()
            first_run = store.start_run(1)
            self._run_score_or_hydrate(store, first_run, paper, first_agent, {"quantum": 1.0})
            store.update_error(first_run, "arxiv", paper.paper_id, "analysis later", "analysis")

            retry_agent = _Agent()
            retry_run = store.start_run(1)
            result = self._run_score_or_hydrate(store, retry_run, paper, retry_agent, {"quantum": 1.0})

            self.assertEqual(retry_agent.score_calls, 0)
            self.assertEqual(retry_agent.translation_calls, 0)
            self.assertEqual(result["abstract_cn"], "中文摘要")

    def test_semantic_scholar_translation_is_persisted_and_reused(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            store = DailyResearchStore(Path(temp_dir) / "daily.db")
            paper = _paper()
            paper.semantic_scholar_tldr = "The method improves precision."
            first_agent = _Agent()
            first_run = store.start_run(1)
            result = self._run_score_or_hydrate(
                store, first_run, paper, first_agent, {"quantum": 1.0}
            )
            self.assertEqual(first_agent.external_tldr_calls, 1)
            self.assertEqual(
                result["score_response"].semantic_scholar_tldr_cn,
                "这篇论文给出了外部摘要所述的主要结果。",
            )
            stored = json.loads(store.get_paper_record("arxiv", paper.paper_id)["score_json"])
            self.assertEqual(stored["semantic_scholar_tldr_source"], paper.semantic_scholar_tldr)

            retry = _paper()
            retry_agent = _Agent()
            retry_run = store.start_run(1)
            result = self._run_score_or_hydrate(
                store, retry_run, retry, retry_agent, {"quantum": 1.0}
            )
            self.assertEqual(retry.semantic_scholar_tldr, paper.semantic_scholar_tldr)
            self.assertEqual(retry_agent.external_tldr_calls, 0)
            self.assertEqual(retry_agent.score_calls, 0)
            self.assertEqual(result["score_response"].semantic_scholar_tldr_source,
                             paper.semantic_scholar_tldr)

            changed = _paper()
            changed.semantic_scholar_tldr = "A newer external summary."
            changed_agent = _Agent()
            changed_run = store.start_run(1)
            self._run_score_or_hydrate(
                store, changed_run, changed, changed_agent, {"quantum": 1.0}
            )
            self.assertEqual(changed_agent.score_calls, 0)
            self.assertEqual(changed_agent.external_tldr_calls, 1)
            updated = json.loads(store.get_paper_record("arxiv", paper.paper_id)["score_json"])
            self.assertEqual(updated["semantic_scholar_tldr_source"],
                             changed.semantic_scholar_tldr)

    def test_semantic_scholar_translation_switch_skips_llm_and_can_be_reenabled(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            store = DailyResearchStore(Path(temp_dir) / "daily.db")
            paper = _paper()
            paper.semantic_scholar_tldr = "An English external summary."
            disabled_agent = _Agent()
            with patch.object(settings, "ENABLE_SEMANTIC_SCHOLAR_TLDR", True), patch.object(
                settings, "TRANSLATE_SEMANTIC_SCHOLAR_TLDR", False
            ):
                disabled = self._run_score_or_hydrate(
                    store, store.start_run(1), paper, disabled_agent, {"quantum": 1.0}
                )
            self.assertEqual(disabled_agent.external_tldr_calls, 0)
            self.assertIsNone(disabled["score_response"].semantic_scholar_tldr_cn)

            enabled_agent = _Agent()
            with patch.object(settings, "ENABLE_SEMANTIC_SCHOLAR_TLDR", True), patch.object(
                settings, "TRANSLATE_SEMANTIC_SCHOLAR_TLDR", True
            ):
                enabled = self._run_score_or_hydrate(
                    store, store.start_run(1), _paper(), enabled_agent, {"quantum": 1.0}
                )
            self.assertEqual(enabled_agent.external_tldr_calls, 1)
            self.assertEqual(enabled_agent.score_calls, 0)
            self.assertEqual(enabled["score_response"].semantic_scholar_tldr_source,
                             paper.semantic_scholar_tldr)

            retry_agent = _Agent()
            with patch.object(settings, "TRANSLATE_SEMANTIC_SCHOLAR_TLDR", True):
                self._run_score_or_hydrate(
                    store, store.start_run(1), _paper(), retry_agent, {"quantum": 1.0}
                )
            self.assertEqual(retry_agent.external_tldr_calls, 0)

    def test_semantic_scholar_translation_failure_does_not_block_daily_paper(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            store = DailyResearchStore(Path(temp_dir) / "daily.db")
            paper = _paper()
            paper.semantic_scholar_tldr = "An English summary."
            agent = _Agent()
            agent.translate_tldr = lambda _text: "Still English."
            run_id = store.start_run(1)
            result = self._run_score_or_hydrate(
                store, run_id, paper, agent, {"quantum": 1.0}
            )
            self.assertEqual(store.get_paper_record("arxiv", paper.paper_id)["score_status"],
                             "succeeded")
            self.assertEqual(result["abstract_cn"], "中文摘要")
            self.assertIsNone(result["score_response"].semantic_scholar_tldr_cn)

    def test_optional_enrichment_is_hydrated_before_one_fingerprinted_upsert(self):
        """A retry must not need a preliminary SQLite write to restore a PDF URL."""
        with tempfile.TemporaryDirectory() as temp_dir:
            store = DailyResearchStore(Path(temp_dir) / "daily.db")
            first = _paper()
            first.pdf_url = "https://arxiv.org/pdf/2501.12345v1.pdf"
            first_run = store.start_run(1)
            store.upsert_paper_seen(first_run, "arxiv", first)

            retry = _paper()
            retry_run = store.start_run(1)
            with patch.object(store, "upsert_paper_seen", wraps=store.upsert_paper_seen) as upsert:
                self._run_score_or_hydrate(
                    store, retry_run, retry, _Agent(), {"quantum": 1.0}
                )

            self.assertEqual(upsert.call_count, 1)
            self.assertEqual(retry.pdf_url, first.pdf_url)
            record = store.get_paper_record("arxiv", retry.paper_id)
            expected = build_stage_input_fingerprints(
                retry, {"quantum": 1.0}, _Agent.deep_template
            )
            self.assertEqual(record["analysis_input_fingerprint"], expected["analysis"])

    def test_new_scores_persist_non_secret_audit_evidence(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            store = DailyResearchStore(Path(temp_dir) / "daily.db")
            paper = _paper()
            run_id = store.start_run(1)

            self._run_score_or_hydrate(store, run_id, paper, _Agent(), {"quantum": 1.0})
            record = store.get_paper_record("arxiv", paper.paper_id)
            audit = json.loads(record["score_audit_json"])

        self.assertEqual(audit["strategy_id"], settings.normalized_score_strategy())
        self.assertIn("policy_fingerprint", audit)
        serialized = json.dumps(audit).lower()
        self.assertNotIn('"api_key":', serialized)
        self.assertNotIn(settings.CHEAP_LLM.api_key, serialized)
        self.assertNotIn("base_url", serialized)
        self.assertNotIn("research_context\"", serialized)

    def test_primary_keyword_membership_invalidates_unfinished_score_cache(self):
        with tempfile.TemporaryDirectory() as temp_dir, patch.object(
            settings, "SCORE_STRATEGY", "core_relevance_v2"
        ), patch.object(settings, "PRIMARY_KEYWORDS", ["quantum"]):
            store = DailyResearchStore(Path(temp_dir) / "daily.db")
            paper = _paper()
            first_agent = _Agent()
            first_run = store.start_run(1)
            self._run_score_or_hydrate(store, first_run, paper, first_agent, {"quantum": 1.0})
            store.update_error(first_run, "arxiv", paper.paper_id, "analysis later", "analysis")

            with patch.object(settings, "PRIMARY_KEYWORDS", ["sensing"]):
                retry_agent = _Agent()
                retry_run = store.start_run(1)
                self._run_score_or_hydrate(
                    store, retry_run, paper, retry_agent, {"quantum": 1.0}
                )

        self.assertEqual(retry_agent.score_calls, 1)

    def test_v2_fingerprint_changes_when_primary_membership_changes(self):
        paper = _paper()
        with patch.object(settings, "SCORE_STRATEGY", "core_relevance_v2"), patch.object(
            settings, "PRIMARY_KEYWORDS", ["quantum"]
        ):
            first = build_stage_input_fingerprints(paper, {"quantum": 1.0}, {})["score"]
        with patch.object(settings, "SCORE_STRATEGY", "core_relevance_v2"), patch.object(
            settings, "PRIMARY_KEYWORDS", ["other"]
        ):
            second = build_stage_input_fingerprints(paper, {"quantum": 1.0}, {})["score"]
        self.assertNotEqual(first, second)

    def test_selected_keyword_sources_and_zotero_ranking_reach_scoring(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            store = DailyResearchStore(Path(temp_dir) / "daily.db")
            paper = _paper()
            agent = _Agent()
            terms = [{"term": "quantum", "term_type": "keyword", "weight": 0.8,
                      "observed_at": "2026-09-01T00:00:00Z"}]
            _score_or_hydrate_paper(
                store.start_run(1), "arxiv", paper, agent, {"reference": 0.8},
                {}, __import__("threading").Lock(), store,
                primary_keywords_override=["reference"],
                zotero_ranking_terms=terms,
                zotero_ranking_fingerprint="selected-scope-v1",
            )
            self.assertEqual(agent.score_calls, 1)
            self.assertEqual(agent.score_kwargs[0]["primary_keywords_override"], ["reference"])
            self.assertIs(agent.score_kwargs[0]["zotero_ranking_terms"], terms)
            audit = json.loads(store.get_paper_record("arxiv", paper.paper_id)["score_audit_json"])
            self.assertEqual(audit["primary_keywords"], ["reference"])
            self.assertEqual(audit["zotero_ranking"]["terms_fingerprint"], "selected-scope-v1")

    def test_zotero_ranking_change_preserves_all_model_stage_fingerprints(self):
        paper = _paper()
        first = build_stage_input_fingerprints(
            paper, {"quantum": 1.0}, {},
            primary_keywords_override=["quantum"],
            zotero_ranking_fingerprint="scope-a",
        )
        changed = build_stage_input_fingerprints(
            paper, {"quantum": 1.0}, {},
            primary_keywords_override=["quantum"],
            zotero_ranking_fingerprint="scope-b",
        )
        disabled = build_stage_input_fingerprints(
            paper, {"quantum": 1.0}, {},
            primary_keywords_override=["quantum"],
        )
        self.assertEqual(first["score"], changed["score"])
        self.assertEqual(first["score"], disabled["score"])
        self.assertEqual(first["translation"], changed["translation"])
        self.assertEqual(first["analysis"], changed["analysis"])

    def test_daily_ranking_uses_only_the_selected_zotero_folder_scope(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            store = DailyResearchStore(Path(temp_dir) / "daily.db")
            for scope, term in (
                ("user:123:ROOT0001", "selected term"),
                ("user:123:OTHER001", "old folder term"),
            ):
                store.replace_keyword_library_snapshot("zotero", scope, [{
                    "item_key": term.replace(" ", "-"),
                    "fingerprint": "fixture",
                    "terms": [{"term": term, "term_type": "keyword", "weight": 0.8}],
                }])
            selection = {
                "zotero_library_kind": "user",
                "zotero_library_id": "123",
                "zotero_collection_keys": ["ROOT0001"],
            }
            with patch("utils.config_io.read_config_json", return_value={}), patch(
                "utils.config_io.flatten_config_dict", return_value=selection
            ), patch.object(settings, "ZOTERO_KEYWORDS_ENABLED", True), patch.object(
                settings, "USE_ZOTERO_KEYWORD_LIBRARY", True
            ):
                rows = _load_zotero_ranking_terms(store)
            self.assertEqual({row["term"] for row in rows}, {"selected term"})

    def test_penalty_terms_invalidate_only_penalty_strategy_score_fingerprint(self):
        paper = _paper()
        with patch.object(settings, "SCORE_STRATEGY", "weighted_keyword_with_penalties_v1"), patch.object(
            settings, "NEGATIVE_KEYWORDS", ["communication"]
        ), patch.object(settings, "NEGATIVE_KEYWORD_WEIGHTS", {"communication": 0.5}):
            first = build_stage_input_fingerprints(paper, {"quantum": 1.0}, {})
            with patch.object(settings, "NEGATIVE_KEYWORD_WEIGHTS", {"communication": 0.8}):
                second = build_stage_input_fingerprints(paper, {"quantum": 1.0}, {})
        self.assertNotEqual(first["score"], second["score"])
        self.assertEqual(first["translation"], second["translation"])

        with patch.object(settings, "SCORE_STRATEGY", "legacy_weighted_keyword_v1"), patch.object(
            settings, "NEGATIVE_KEYWORDS", ["communication"]
        ), patch.object(settings, "NEGATIVE_KEYWORD_WEIGHTS", {"communication": 0.5}):
            legacy_first = build_stage_input_fingerprints(paper, {"quantum": 1.0}, {})
            with patch.object(settings, "NEGATIVE_KEYWORD_WEIGHTS", {"communication": 0.8}):
                legacy_second = build_stage_input_fingerprints(paper, {"quantum": 1.0}, {})
        self.assertEqual(legacy_first["score"], legacy_second["score"])

    def test_pipeline_limit_queues_complete_scan_before_processing_one_paper(self):
        class _KeywordAgent:
            def get_all_keywords(self):
                return {"quantum": 1.0}

        class _SearchAgent:
            def __init__(self, **_kwargs):
                pass

            def get_enabled_sources(self):
                return ["arxiv"]

            def fetch_all_papers(self, **kwargs):
                callback = kwargs["scan_receipt_callbacks"]["arxiv"]
                callback(
                    {
                        "source": "arxiv",
                        "status": "succeeded",
                        "scanned_at": "2026-08-21T08:00:00+00:00",
                        "domain_receipts": [],
                        "total_new_candidates": 3,
                    }
                )
                return {
                    "arxiv": [
                        PaperMetadata(
                            paper_id=f"2501.1234{index}v1",
                            title=f"Paper {index}",
                            authors=["Alice"],
                            abstract=f"Abstract {index}",
                            published_date=datetime.now(timezone.utc),
                            url=f"https://arxiv.org/abs/2501.1234{index}v1",
                            source="arxiv",
                        )
                        for index in range(3)
                    ]
                }

            def can_download_pdf(self, _source):
                return False

        class _AnalysisAgent(_Agent):
            pass

        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            db_path = root / "daily.db"
            report_path = root / "ARXIV_Report.html"

            class _Reporter:
                processed_counts = []

                def generate_reports_by_source(self, **kwargs):
                    count = len(kwargs["scored_papers_by_source"]["arxiv"])
                    self.__class__.processed_counts.append(count)
                    report_path.write_text("<html>one queued batch</html>", encoding="utf-8")
                    return {"arxiv_html": report_path}

            overrides = {
                "TOKEN_TRACKING_ENABLED": False,
                "DAILY_RESEARCH_DB_PATH": db_path,
                "ENABLE_NOTIFICATIONS": False,
                "ENABLED_SOURCES": ["arxiv"],
                "TARGET_DOMAINS": ["quant-ph"],
                "TARGET_JOURNALS": [],
                "ENABLE_REFERENCE_EXTRACTION": False,
                "PRIMARY_KEYWORDS": ["quantum"],
                "PRIMARY_KEYWORD_WEIGHT": 1.0,
                "SCORE_STRATEGY": "legacy_weighted_keyword_v1",
                "HISTORY_DIR": root / "history",
                "OPENALEX_API_KEY": "",
                "ENABLE_SEMANTIC_SCHOLAR_TLDR": False,
                "SEMANTIC_SCHOLAR_API_KEY": "",
                "KEYWORD_TRACKER_ENABLED": False,
                "DAILY_ENABLE_DEEP_ANALYSIS": False,
                "DAILY_MAX_PAPERS_PER_RUN": 1,
                "ENABLE_CONCURRENCY": False,
                "ENABLE_MARKDOWN_REPORT": False,
                "ENABLE_HTML_REPORT": True,
                "REPORTS_DIR": root,
            }
            with ExitStack() as stack:
                for name, value in overrides.items():
                    stack.enter_context(patch.object(settings, name, value))
                stack.enter_context(patch("modes.daily_research.KeywordAgent", _KeywordAgent))
                stack.enter_context(patch("modes.daily_research.SearchAgent", _SearchAgent))
                stack.enter_context(patch("modes.daily_research.AnalysisAgent", _AnalysisAgent))
                stack.enter_context(patch("modes.daily_research.Reporter", _Reporter))
                stack.enter_context(
                    patch("modes.daily_research.after_report_sync_maintenance_entry", return_value=None)
                )
                result = DailyResearchPipeline().run()

            store = DailyResearchStore(db_path)
            pending, pending_count = store.select_pending_papers(["arxiv"], limit=0)

            self.assertTrue(result.success)
            self.assertEqual(result.total_papers_fetched, 1)
            self.assertEqual(_Reporter.processed_counts, [1])
            self.assertEqual(pending_count, 2)
            self.assertEqual(sum(len(items) for items in pending.values()), 2)
            self.assertEqual(
                len(store.get_version_records("arxiv", "2501.12340"))
                + len(store.get_version_records("arxiv", "2501.12341"))
                + len(store.get_version_records("arxiv", "2501.12342")),
                3,
            )

    def test_partial_stage_failure_delivers_complete_papers_and_keeps_failed_one_retryable(self):
        """A transient LLM failure must not discard an otherwise valid daily report."""

        class _KeywordAgent:
            def get_all_keywords(self):
                return {"quantum": 1.0}

        class _SearchAgent:
            def __init__(self, **_kwargs):
                pass

            def get_enabled_sources(self):
                return ["arxiv"]

            def fetch_all_papers(self, **kwargs):
                kwargs["scan_receipt_callbacks"]["arxiv"](
                    {
                        "source": "arxiv",
                        "status": "succeeded",
                        "scanned_at": "2026-08-24T08:00:00+00:00",
                        "domain_receipts": [],
                        "total_new_candidates": 2,
                    }
                )
                return {
                    "arxiv": [
                        PaperMetadata(
                            paper_id="2501.20001v1",
                            title="Fails once",
                            authors=["Alice"],
                            abstract="Temporary provider failure",
                            published_date=datetime.now(timezone.utc),
                            url="https://arxiv.org/abs/2501.20001v1",
                            source="arxiv",
                        ),
                        PaperMetadata(
                            paper_id="2501.20002v1",
                            title="Completes normally",
                            authors=["Bob"],
                            abstract="A complete paper",
                            published_date=datetime.now(timezone.utc),
                            url="https://arxiv.org/abs/2501.20002v1",
                            source="arxiv",
                        ),
                    ]
                }

            def can_download_pdf(self, _source):
                return False

        class _PartialAnalysisAgent(_Agent):
            def score_paper_with_keywords(self, **kwargs):
                if kwargs["title"] == "Fails once":
                    raise RuntimeError("temporary provider outage")
                return super().score_paper_with_keywords(**kwargs)

        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            db_path = root / "daily.db"
            report_path = root / "ARXIV_Report.html"

            class _Reporter:
                processed_titles = []

                def generate_reports_by_source(self, **kwargs):
                    papers = kwargs["scored_papers_by_source"]["arxiv"]
                    self.__class__.processed_titles.append(
                        [paper["title"] for paper in papers]
                    )
                    report_path.write_text("<html>partial report</html>", encoding="utf-8")
                    return {"arxiv_html": report_path}

            overrides = {
                "TOKEN_TRACKING_ENABLED": False,
                "DAILY_RESEARCH_DB_PATH": db_path,
                "ENABLE_NOTIFICATIONS": False,
                "ENABLED_SOURCES": ["arxiv"],
                "TARGET_DOMAINS": ["quant-ph"],
                "TARGET_JOURNALS": [],
                "ENABLE_REFERENCE_EXTRACTION": False,
                "PRIMARY_KEYWORDS": ["quantum"],
                "PRIMARY_KEYWORD_WEIGHT": 1.0,
                "SCORE_STRATEGY": "legacy_weighted_keyword_v1",
                "HISTORY_DIR": root / "history",
                "OPENALEX_API_KEY": "",
                "ENABLE_SEMANTIC_SCHOLAR_TLDR": False,
                "SEMANTIC_SCHOLAR_API_KEY": "",
                "KEYWORD_TRACKER_ENABLED": False,
                "DAILY_ENABLE_DEEP_ANALYSIS": False,
                "DAILY_MAX_PAPERS_PER_RUN": 2,
                "ENABLE_CONCURRENCY": False,
                "ENABLE_MARKDOWN_REPORT": False,
                "ENABLE_HTML_REPORT": True,
                "REPORTS_DIR": root,
            }
            with ExitStack() as stack:
                for name, value in overrides.items():
                    stack.enter_context(patch.object(settings, name, value))
                stack.enter_context(patch("modes.daily_research.KeywordAgent", _KeywordAgent))
                stack.enter_context(patch("modes.daily_research.SearchAgent", _SearchAgent))
                stack.enter_context(
                    patch("modes.daily_research.AnalysisAgent", _PartialAnalysisAgent)
                )
                stack.enter_context(patch("modes.daily_research.Reporter", _Reporter))
                stack.enter_context(
                    patch("modes.daily_research.after_report_sync_maintenance_entry", return_value=None)
                )
                result = DailyResearchPipeline().run()

            store = DailyResearchStore(db_path)
            failed = store.get_paper_record("arxiv", "2501.20001v1")
            completed = store.get_paper_record("arxiv", "2501.20002v1")
            _pending, pending_count = store.select_pending_papers(["arxiv"], limit=0)

            self.assertTrue(result.success)
            self.assertEqual(result.total_papers_fetched, 2)
            self.assertEqual(_Reporter.processed_titles, [["Completes normally"]])
            self.assertEqual(failed["score_status"], "failed")
            self.assertIsNone(failed["completed_at"])
            self.assertEqual(failed["retry_count"], 1)
            self.assertIsNotNone(completed["completed_at"])
            self.assertEqual(pending_count, 1)

    def test_pipeline_closes_source_sessions_after_the_run(self):
        """A finished run must not leave source HTTP sessions open."""
        closed = []

        class _KeywordAgent:
            def get_all_keywords(self):
                return {"quantum": 1.0}

        class _SearchAgent:
            def __init__(self, **_kwargs):
                pass

            def get_enabled_sources(self):
                return ["arxiv"]

            def fetch_all_papers(self, **kwargs):
                kwargs["scan_receipt_callbacks"]["arxiv"](
                    {
                        "source": "arxiv",
                        "status": "succeeded",
                        "scanned_at": "2026-09-01T08:00:00+00:00",
                        "domain_receipts": [],
                        "total_new_candidates": 1,
                    }
                )
                return {
                    "arxiv": [
                        PaperMetadata(
                            paper_id="2501.50001v1",
                            title="Closed sessions",
                            authors=["Alice"],
                            abstract="An abstract",
                            published_date=datetime.now(timezone.utc),
                            url="https://arxiv.org/abs/2501.50001v1",
                            source="arxiv",
                        )
                    ]
                }

            def can_download_pdf(self, _source):
                return False

            def close(self):
                closed.append(True)

        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            db_path = root / "daily.db"
            report_path = root / "ARXIV_Report.html"

            class _Reporter:
                def generate_reports_by_source(self, **_kwargs):
                    report_path.write_text("<html>report</html>", encoding="utf-8")
                    return {"arxiv_html": report_path}

            overrides = {
                "TOKEN_TRACKING_ENABLED": False,
                "DAILY_RESEARCH_DB_PATH": db_path,
                "ENABLE_NOTIFICATIONS": False,
                "ENABLED_SOURCES": ["arxiv"],
                "TARGET_DOMAINS": ["quant-ph"],
                "TARGET_JOURNALS": [],
                "ENABLE_REFERENCE_EXTRACTION": False,
                "PRIMARY_KEYWORDS": ["quantum"],
                "PRIMARY_KEYWORD_WEIGHT": 1.0,
                "SCORE_STRATEGY": "legacy_weighted_keyword_v1",
                "HISTORY_DIR": root / "history",
                "OPENALEX_API_KEY": "",
                "ENABLE_SEMANTIC_SCHOLAR_TLDR": False,
                "SEMANTIC_SCHOLAR_API_KEY": "",
                "KEYWORD_TRACKER_ENABLED": False,
                "DAILY_ENABLE_DEEP_ANALYSIS": False,
                "DAILY_MAX_PAPERS_PER_RUN": 1,
                "ENABLE_CONCURRENCY": False,
                "ENABLE_MARKDOWN_REPORT": False,
                "ENABLE_HTML_REPORT": True,
                "REPORTS_DIR": root,
                "BACKUP_ENABLED": False,
            }
            with ExitStack() as stack:
                for name, value in overrides.items():
                    stack.enter_context(patch.object(settings, name, value))
                stack.enter_context(patch("modes.daily_research.KeywordAgent", _KeywordAgent))
                stack.enter_context(patch("modes.daily_research.SearchAgent", _SearchAgent))
                stack.enter_context(patch("modes.daily_research.AnalysisAgent", _Agent))
                stack.enter_context(patch("modes.daily_research.Reporter", _Reporter))
                stack.enter_context(
                    patch("modes.daily_research.after_report_sync_maintenance_entry", return_value=None)
                )
                result = DailyResearchPipeline().run()

        self.assertTrue(result.success)
        self.assertEqual(closed, [True])

    def test_deep_analysis_downloads_the_pdf_once_across_retries(self):
        """A transient LLM failure must not re-transfer the paper's PDF."""

        class _RetryingAgent:
            def __init__(self):
                self.downloads = 0
                self.calls = 0
                self.last_pdf_text = None

            def _download_and_parse_pdf(self, _url):
                self.downloads += 1
                return "parsed full text"

            def deep_analyze(self, **kwargs):
                self.calls += 1
                self.last_pdf_text = kwargs["pdf_text"]
                raise RuntimeError("provider temporarily unavailable")

        agent = _RetryingAgent()
        with patch.object(settings, "RETRY_MAX_ATTEMPTS", 3), patch.object(
            settings, "RETRY_MIN_WAIT", 0
        ), patch.object(settings, "RETRY_MAX_WAIT", 0):
            with self.assertRaises(PaperStageError):
                daily_research_module._deep_analyze_single_paper(
                    {
                        "paper_id": "2501.40001v1",
                        "title": "Retrying paper",
                        "abstract": "An abstract",
                        "pdf_url": "https://example.test/paper.pdf",
                    },
                    agent,
                )

        self.assertEqual(agent.downloads, 1)
        self.assertEqual(agent.calls, 3)
        self.assertEqual(agent.last_pdf_text, "parsed full text")

    def test_deep_analysis_fails_fast_on_a_fatal_provider_error(self):
        """Auth/schema failures repeat identically, so they must not retry."""

        class _FatalError(Exception):
            status_code = 401

        class _FatalAgent:
            def __init__(self):
                self.downloads = 0
                self.calls = 0

            def _download_and_parse_pdf(self, _url):
                self.downloads += 1
                return ""

            def deep_analyze(self, **_kwargs):
                self.calls += 1
                raise _FatalError("invalid api key")

        agent = _FatalAgent()
        blocked = Event()
        with patch.object(settings, "RETRY_MAX_ATTEMPTS", 3), patch.object(
            settings, "RETRY_MIN_WAIT", 0
        ):
            with self.assertRaises(PaperStageError) as raised:
                daily_research_module._deep_analyze_single_paper(
                    {
                        "paper_id": "2501.40002v1",
                        "title": "Unauthorised paper",
                        "abstract": "An abstract",
                        "pdf_url": "https://example.test/paper.pdf",
                    },
                    agent,
                    blocked,
                )
            with self.assertRaises(daily_research_module._HighCostModelBlocked):
                daily_research_module._deep_analyze_single_paper({}, agent, blocked)

        self.assertEqual(agent.downloads, 1)
        self.assertEqual(agent.calls, 1)
        self.assertIn("invalid api key", str(raised.exception))

    def test_deep_analysis_checks_gate_again_after_an_inflight_pdf(self):
        blocked = Event()
        agent = Mock()
        agent._download_and_parse_pdf.side_effect = lambda _url: blocked.set()
        with self.assertRaises(daily_research_module._HighCostModelBlocked):
            daily_research_module._deep_analyze_single_paper(
                {"pdf_url": "https://example.test/paper.pdf"}, agent, blocked,
            )
        agent._download_and_parse_pdf.assert_called_once()
        agent.deep_analyze.assert_not_called()

    def test_deep_analyze_reports_a_fatal_error_instead_of_returning_none(self):
        """The fatal/transient distinction must survive the agent boundary."""
        from agents.analysis_agent import AnalysisAgent

        class _FatalError(Exception):
            status_code = 403

        agent = AnalysisAgent.__new__(AnalysisAgent)
        agent.deep_template = {"modules": [], "prompts": {}}

        def _fatal(*_args, **_kwargs):
            raise _FatalError("permission denied")

        with patch.object(agent, "_download_and_parse_pdf", return_value="full text"), patch.object(
            agent, "_call_smart_llm", side_effect=_fatal
        ):
            with self.assertRaises(_FatalError):
                agent.deep_analyze("T", "https://example.test/p.pdf", "abstract")

    def test_concurrent_scoring_forwards_learned_terms_to_every_paper(self):
        """The pooled branch must forward the learned library, not the legacy hint."""

        class _KeywordAgent:
            def get_all_keywords(self):
                return {"quantum": 1.0}

        class _SearchAgent:
            def __init__(self, **_kwargs):
                pass

            def get_enabled_sources(self):
                return ["arxiv"]

            def fetch_all_papers(self, **kwargs):
                kwargs["scan_receipt_callbacks"]["arxiv"](
                    {
                        "source": "arxiv",
                        "status": "succeeded",
                        "scanned_at": "2026-08-24T08:00:00+00:00",
                        "domain_receipts": [],
                        "total_new_candidates": 2,
                    }
                )
                return {
                    "arxiv": [
                        PaperMetadata(
                            paper_id=f"2501.3000{index}v1",
                            title=f"Concurrent paper {index}",
                            authors=["Alice"],
                            abstract=f"Abstract {index}",
                            published_date=datetime.now(timezone.utc),
                            url=f"https://arxiv.org/abs/2501.3000{index}v1",
                            source="arxiv",
                        )
                        for index in range(2)
                    ]
                }

            def can_download_pdf(self, _source):
                return False

        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            db_path = root / "daily.db"
            report_path = root / "ARXIV_Report.html"

            class _Reporter:
                def generate_reports_by_source(self, **_kwargs):
                    report_path.write_text("<html>concurrent report</html>", encoding="utf-8")
                    return {"arxiv_html": report_path}

            learned_terms = {"keyword": {"quantum": 9.9}, "author": {}}
            received = []
            original = daily_research_module._score_or_hydrate_paper

            def _recording_score(*args, **kwargs):
                received.append((args, kwargs))
                return original(*args, **kwargs)

            overrides = {
                "TOKEN_TRACKING_ENABLED": False,
                "DAILY_RESEARCH_DB_PATH": db_path,
                "ENABLE_NOTIFICATIONS": False,
                "ENABLED_SOURCES": ["arxiv"],
                "TARGET_DOMAINS": ["quant-ph"],
                "TARGET_JOURNALS": [],
                "ENABLE_REFERENCE_EXTRACTION": False,
                "PRIMARY_KEYWORDS": ["quantum"],
                "PRIMARY_KEYWORD_WEIGHT": 1.0,
                "SCORE_STRATEGY": "legacy_weighted_keyword_v1",
                "HISTORY_DIR": root / "history",
                "OPENALEX_API_KEY": "",
                "ENABLE_SEMANTIC_SCHOLAR_TLDR": False,
                "SEMANTIC_SCHOLAR_API_KEY": "",
                "KEYWORD_TRACKER_ENABLED": False,
                "DAILY_ENABLE_DEEP_ANALYSIS": False,
                "DAILY_MAX_PAPERS_PER_RUN": 2,
                "ENABLE_CONCURRENCY": True,
                "CONCURRENCY_WORKERS": 2,
                "ENABLE_MARKDOWN_REPORT": False,
                "ENABLE_HTML_REPORT": True,
                "REPORTS_DIR": root,
                # Scoring plumbing must not mirror a test database to a real
                # WebDAV endpoint configured in the local .env file.
                "BACKUP_ENABLED": False,
            }
            with ExitStack() as stack:
                for name, value in overrides.items():
                    stack.enter_context(patch.object(settings, name, value))
                stack.enter_context(patch("modes.daily_research.KeywordAgent", _KeywordAgent))
                stack.enter_context(patch("modes.daily_research.SearchAgent", _SearchAgent))
                stack.enter_context(patch("modes.daily_research.AnalysisAgent", _Agent))
                stack.enter_context(patch("modes.daily_research.Reporter", _Reporter))
                stack.enter_context(
                    patch("modes.daily_research._load_learned_terms", return_value=learned_terms)
                )
                stack.enter_context(
                    patch("modes.daily_research._score_or_hydrate_paper", side_effect=_recording_score)
                )
                stack.enter_context(
                    patch("modes.daily_research.after_report_sync_maintenance_entry", return_value=None)
                )
                result = DailyResearchPipeline().run()

            self.assertTrue(result.success)
            self.assertEqual(len(received), 2)
            for args, kwargs in received:
                forwarded = kwargs.get("learned_terms", args[8] if len(args) > 8 else None)
                self.assertIs(forwarded, learned_terms)


if __name__ == "__main__":
    unittest.main()
