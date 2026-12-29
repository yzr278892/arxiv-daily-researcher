"""Cached model evidence uses the current local preference weights."""

from contextlib import ExitStack
from datetime import datetime, timezone
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import threading
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from agents.analysis_agent import AnalysisAgent
from config import LLMConfig, settings
from modes.daily_research import _score_or_hydrate_paper
from sources.base_source import PaperMetadata
from utils.daily_research_store import DailyResearchStore


class PreferenceCacheTests(unittest.TestCase):
    def setUp(self):
        self.context = ExitStack()
        self.addCleanup(self.context.close)
        directory = self.context.enter_context(TemporaryDirectory())
        self.store = DailyResearchStore(Path(directory) / "papers.db")
        self.paper = PaperMetadata(
            paper_id="2611.00001v1", title="Synthetic quantum sensor", authors=["Test Author"],
            abstract="A synthetic comparison of quantum sensing methods.",
            published_date=datetime(2026, 11, 1, tzinfo=timezone.utc),
            url="https://example.test/paper", source="arxiv",
        )
        model = LLMConfig(api_key="synthetic-only", base_url="https://example.test/v1", model_name="fixture")
        for name, value in {
            "CHEAP_LLM": model, "SMART_LLM": model,
            "SCORE_STRATEGY": "learned_preference_v1",
            "PRIMARY_KEYWORDS": ["quantum sensing"],
            "ENABLE_AUTHOR_BONUS": False, "AUTO_FAVORITE_QUALIFIED_PAPERS": False,
            "PASSING_SCORE_BASE": 9.0, "PASSING_SCORE_WEIGHT_COEFFICIENT": 0.0,
            "LEARNED_WEIGHT_DAMPENING": 0.25, "LEARNED_TERM_WEIGHT_CAP": 2.0,
        }.items():
            self.context.enter_context(patch.object(settings, name, value))
        self.agent = AnalysisAgent.__new__(AnalysisAgent)
        self.agent.deep_template = {"modules": []}
        self.agent._call_cheap_llm = Mock(return_value=json.dumps({
            "keyword_scores": {"quantum sensing": 8.0}, "reasoning": "合成评分理由",
            "tldr": "这项合成研究比较了量子测量方法。", "extracted_keywords": ["entanglement"],
        }))
        self.agent.translate_abstract = Mock(return_value="合成摘要译文")
        self.keywords = {"quantum sensing": 1.0}

    def score(self, terms, **kwargs):
        run_id = self.store.start_run(1)
        result = _score_or_hydrate_paper(
            run_id, "arxiv", self.paper, self.agent, self.keywords, {}, threading.Lock(),
            self.store, learned_terms=terms, **kwargs,
        )
        return result

    def test_changed_preferences_recompute_score_without_model_or_translation_calls(self):
        first = self.score({"keyword": {"entanglement": 1.0}})
        self.assertAlmostEqual(first["score_response"].total_score, 8.25)
        self.assertFalse(first["score_response"].is_qualified)
        first_record = self.store.get_paper_record("arxiv", self.paper.paper_id)

        terms = {"keyword": {"entanglement": 2.0}}
        with patch.object(settings, "LEARNED_WEIGHT_DAMPENING", 0.75):
            second = self.score(terms)
            self.agent._call_cheap_llm.assert_called_once()
            self.agent.translate_abstract.assert_called_once()
            fresh = self.agent.score_paper_with_keywords(
                self.paper.title, self.paper.authors, self.paper.abstract,
                self.keywords, learned_terms=terms,
            )
        current = second["score_response"]
        self.assertAlmostEqual(current.total_score, 9.5)
        self.assertTrue(current.is_qualified)
        for field in ("total_score", "ranking_score", "is_qualified", "learned_adjustment",
                      "learned_keywords_matched", "qualification_reason"):
            self.assertEqual(getattr(current, field), getattr(fresh, field))
        record = self.store.get_paper_record("arxiv", self.paper.paper_id)
        persisted = json.loads(record["score_json"])
        self.assertEqual(persisted["total_score"], 9.5)
        self.assertEqual(record["translation_status"], "succeeded")
        self.assertEqual(record["translation_input_fingerprint"], first_record["translation_input_fingerprint"])
        audit = json.loads(record["score_audit_json"])
        self.assertEqual(audit["learned_preference"]["weight_dampening"], 0.75)
        self.assertNotIn("entanglement", json.dumps(audit))

    def test_cleared_preferences_remove_old_adjustment_instead_of_accumulating_it(self):
        with patch.object(settings, "LEARNED_WEIGHT_DAMPENING", 1.0):
            self.assertTrue(self.score({"keyword": {"entanglement": 2.0}})["score_response"].is_qualified)
        for _ in range(2):
            response = self.score(None)["score_response"]
            self.assertEqual(response.total_score, 8.0)
            self.assertEqual(response.ranking_score, 8.0)
            self.assertEqual(response.learned_adjustment, 0.0)
            self.assertEqual(response.learned_keywords_matched, [])
            self.assertFalse(response.is_qualified)
        self.agent._call_cheap_llm.assert_called_once()
        self.agent.translate_abstract.assert_called_once()

    def test_zotero_scope_and_weight_changes_reuse_model_evidence(self):
        first = self.score(
            None, zotero_ranking_terms=[{"term": "entanglement", "weight": 1.0}],
            zotero_ranking_fingerprint="original-scope",
        )["score_response"]
        with patch.object(settings, "ZOTERO_RANKING_DAMPENING", 0.75):
            current = self.score(
                None, zotero_ranking_terms=[{"term": "entanglement", "weight": 2.0}],
                zotero_ranking_fingerprint="new-scope",
            )["score_response"]
        self.assertEqual(current.total_score, first.total_score)
        self.assertEqual(current.is_qualified, first.is_qualified)
        self.assertEqual(current.ranking_score, first.total_score + 1.5)
        record = self.store.get_paper_record("arxiv", self.paper.paper_id)
        self.assertEqual(json.loads(record["score_audit_json"])["zotero_ranking"]["terms_fingerprint"], "new-scope")
        cleared = self.score(None, zotero_ranking_terms=[])["score_response"]
        self.assertEqual(cleared.zotero_ranking_adjustment, 0.0)
        self.assertEqual(cleared.ranking_score, cleared.total_score)
        self.assertEqual(cleared.is_qualified, first.is_qualified)
        self.agent._call_cheap_llm.assert_called_once()
        self.agent.translate_abstract.assert_called_once()
