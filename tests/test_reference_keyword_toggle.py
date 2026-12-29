import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from agents.keyword_agent import KeywordAgent  # noqa: E402
from config import settings  # noqa: E402
class ReferenceKeywordToggleTests(unittest.TestCase):
    def test_disabled_runtime_does_not_read_or_merge_cached_keywords(self):
        agent = KeywordAgent.__new__(KeywordAgent)
        with patch.object(settings, "ENABLE_REFERENCE_EXTRACTION", False), patch.object(
            type(settings), "get_merged_keywords", return_value={"primary": 1.0}
        ), patch.object(
            agent,
            "generate_weighted_keywords",
            side_effect=AssertionError("disabled extraction must not read the cache"),
        ):
            result = agent.get_all_keywords()

        self.assertEqual(result, {"primary": 1.0})

    def test_penalty_mode_does_not_readd_downweighted_reference_term(self):
        agent = KeywordAgent.__new__(KeywordAgent)
        with patch.object(settings, "SCORE_STRATEGY", "weighted_keyword_with_penalties_v1"), patch.object(
            settings, "NEGATIVE_KEYWORDS", ["Communication"]
        ), patch.object(settings, "ENABLE_REFERENCE_EXTRACTION", True), patch.object(
            type(settings), "get_merged_keywords", return_value={"sensing": 1.0}
        ), patch.object(
            agent, "generate_weighted_keywords",
            return_value={"communication": 0.8, "metrology": 0.3},
        ):
            result = agent.get_all_keywords()
        self.assertEqual(result, {"sensing": 1.0, "metrology": 0.3})

    def test_call_scoped_source_toggles_do_not_mutate_global_settings(self):
        agent = KeywordAgent.__new__(KeywordAgent)
        with patch.object(settings, "ENABLE_REFERENCE_EXTRACTION", False), patch.object(
            type(settings), "get_merged_keywords", return_value={"manual": 1.0}
        ), patch.object(
            agent, "generate_weighted_keywords", return_value={"reference": 0.5}
        ) as extract:
            result = agent.get_all_keywords(
                use_manual_source=False,
                use_reference_source=True,
            )
            self.assertFalse(settings.ENABLE_REFERENCE_EXTRACTION)

        self.assertEqual(result, {"reference": 0.5})
        extract.assert_called_once_with(force_enabled=True)

    def test_manual_and_reference_sources_can_both_be_disabled_per_call(self):
        agent = KeywordAgent.__new__(KeywordAgent)
        with patch.object(settings, "ENABLE_REFERENCE_EXTRACTION", True), patch.object(
            type(settings), "get_merged_keywords", return_value={"manual": 1.0}
        ), patch.object(
            agent,
            "generate_weighted_keywords",
            side_effect=AssertionError("disabled source must not be read"),
        ):
            result = agent.get_all_keywords(
                use_manual_source=False,
                use_reference_source=False,
            )
            self.assertTrue(settings.ENABLE_REFERENCE_EXTRACTION)

        self.assertEqual(result, {})


if __name__ == "__main__":
    unittest.main()
