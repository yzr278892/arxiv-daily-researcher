import json
import sys
import unittest
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import httpx
import openai

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from agents.analysis_agent import AnalysisAgent, ScoreValidationError  # noqa: E402
from config import settings  # noqa: E402
from scoring_policy import (  # noqa: E402
    CORE_RELEVANCE_V2,
    WEIGHTED_KEYWORD_WITH_PENALTIES_V1,
)
from report.daily.modules.base_module import FormatHelper  # noqa: E402
from report.daily.modules.renderers import ScoringRenderer  # noqa: E402
from utils.llm_request_budget import llm_request_budget  # noqa: E402
from utils.subscription_siwc import SIWCClient  # noqa: E402


def _score_payload(**overrides):
    payload = {
        "keyword_scores": {"quantum sensing": 8, "noise": 2.5},
        "reasoning": "The paper directly studies quantum sensing under noise.",
        "tldr": "该论文改进了真实噪声条件下的量子传感方案。",
        "extracted_keywords": ["quantum sensing", "noise", "metrology"],
    }
    payload.update(overrides)
    return json.dumps(payload)


@contextmanager
def _subscription_scoring_agent(*replies, maximum=5):
    outputs = iter(replies)
    requests = []

    def dispatch(request):
        requests.append(json.loads(request.content))
        output = next(outputs)
        if isinstance(output, int):
            return httpx.Response(output, json={"error": {"message": "Synthetic provider error"}})
        events = [
            {"type": "response.output_text.delta", "delta": output, "sequence_number": 1},
            {"type": "response.completed", "response": {}},
        ]
        wire = "".join("data: " + json.dumps(event) + "\n\n" for event in events)
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=wire.encode())

    client = SIWCClient(account_id="synthetic-registration")
    model = SimpleNamespace(model_name="synthetic-review", temperature=0.3)
    agent = AnalysisAgent.__new__(AnalysisAgent)
    agent.model_configs = {"cheap": model}
    agent.cheap_client = client
    with openai.OpenAI(
        api_key="synthetic-only",
        base_url="https://scoring.example.test/v1",
        max_retries=0,
        http_client=httpx.Client(transport=httpx.MockTransport(dispatch)),
    ) as sdk, patch.object(client, "_token_for_run", return_value="synthetic-only"), patch.object(
        client, "_client_for_run", return_value=sdk
    ), patch.multiple(
        settings,
        SCORE_STRATEGY="legacy_weighted_keyword_v1",
        MAX_SCORE_PER_KEYWORD=10,
        LLM_RETRY_MAX_ATTEMPTS=maximum,
        LLM_REQUEST_POOL_ENABLED=False,
        TOKEN_TRACKING_ENABLED=False,
    ), patch("tenacity.wait_exponential_jitter", return_value=lambda _: 0):
        yield agent, requests


class ScoringValidationTests(unittest.TestCase):
    def _agent_with_response(self, payload):
        agent = AnalysisAgent.__new__(AnalysisAgent)
        agent._call_cheap_llm = lambda _prompt, **_kwargs: payload
        return agent

    def test_rejects_missing_extra_and_out_of_range_keyword_scores(self):
        keywords = {"quantum sensing": 1.0, "noise": 0.5}

        cases = [
            _score_payload(keyword_scores={"quantum sensing": 8}),
            _score_payload(keyword_scores={"quantum sensing": 8, "noise": 2, "fake": 10}),
            _score_payload(keyword_scores={"quantum sensing": 11, "noise": 2}),
            _score_payload(keyword_scores={"quantum sensing": float("nan"), "noise": 2}),
        ]
        for payload in cases:
            with self.subTest(payload=payload), patch.object(settings, "MAX_SCORE_PER_KEYWORD", 10):
                with self.assertRaisesRegex(RuntimeError, "论文评分失败"):
                    self._agent_with_response(payload).score_paper_with_keywords(
                        "title", ["Alice"], "abstract", keywords
                    )

    def test_invalid_score_json_logs_location_without_response_text(self):
        response_text = "Synthetic model reply to keep out of diagnostics"
        malformed = '{"reasoning": "' + response_text + '",\n}'
        with self.assertRaises(json.JSONDecodeError) as expected_error:
            json.loads(malformed)
        agent = self._agent_with_response(malformed)

        with self.assertLogs("agents.analysis_agent", "WARNING") as logs:
            with self.assertRaises(RuntimeError) as result:
                agent.score_paper_with_keywords(
                    "title", ["Alice"], "abstract", {"quantum sensing": 1.0}
                )

        self.assertNotIn(response_text, "\n".join(logs.output))
        self.assertNotIn(response_text, str(result.exception))
        self.assertRegex(
            str(result.exception),
            f"无效的 JSON（第 {expected_error.exception.lineno} 行，第 {expected_error.exception.colno} 列）",
        )

    def test_score_keyword_errors_leave_model_supplied_names_out_of_diagnostics(self):
        unexpected = "Synthetic model output"
        payload = _score_payload(keyword_scores={"quantum sensing": 8, unexpected: 2})

        with self.assertLogs("agents.analysis_agent", "WARNING") as logs:
            with self.assertRaisesRegex(RuntimeError, "缺少关键词: noise；包含 1 个未配置关键词") as result:
                self._agent_with_response(payload).score_paper_with_keywords(
                    "title", ["Alice"], "abstract", {"quantum sensing": 1.0, "noise": 0.5}
                )

        self.assertNotIn(unexpected, "\n".join(logs.output))
        self.assertNotIn(unexpected, str(result.exception))

    def test_complete_score_uses_exact_json_shape_and_one_request(self):
        keyword = '量子 "noise"'
        scores = {"quantum sensing": 8, keyword: 2.5}
        with _subscription_scoring_agent(_score_payload(keyword_scores=scores)) as (agent, requests):
            result = agent.score_paper_with_keywords(
                "title", ["Alice"], "abstract", dict.fromkeys(scores, 1),
            )

        self.assertEqual(result.keyword_scores, scores)
        self.assertEqual(len(requests), 1)
        self.assertEqual(requests[0]["text"]["format"], {"type": "json_object"})
        instructions = requests[0]["instructions"]
        shape = instructions.split("并将占位值替换为实际结果：\n")[1].split("\n\n要求:")[0]
        self.assertEqual(json.loads(shape)["keyword_scores"], dict.fromkeys(scores))

    def test_partial_score_completes_only_the_missing_positive_and_negative_keys(self):
        primary = _score_payload(keyword_scores={"quantum sensing": 8})
        supplementary = json.dumps({"keyword_scores": {"1": 2.5, "2": 4}})
        with _subscription_scoring_agent(primary, supplementary) as (agent, requests), patch.multiple(
            settings,
            SCORE_STRATEGY=WEIGHTED_KEYWORD_WITH_PENALTIES_V1,
            NEGATIVE_KEYWORDS=["quantum communication"],
            NEGATIVE_KEYWORD_WEIGHTS={"quantum communication": 0.5},
        ), llm_request_budget(4) as budget:
            result = agent.score_paper_with_keywords(
                "title", ["Alice"], "abstract", {"quantum sensing": 1, "noise": 0.5},
            )
            self.assertEqual((budget.used, budget.maximum), (2, 4))

        self.assertEqual(len(requests), 2)
        self.assertEqual(requests[1]["text"]["format"], {"type": "json_object"})
        instructions = requests[1]["instructions"]
        labels = instructions.split("关键词与编号：\n")[1].splitlines()[0]
        self.assertEqual(json.loads(labels), {"1": "noise", "2": "quantum communication"})
        shape = instructions.split("只返回 JSON 对象：\n")[1].splitlines()[0]
        self.assertEqual(json.loads(shape), {"keyword_scores": {"1": None, "2": None}})
        self.assertEqual(requests[0]["input"][-1]["content"], requests[1]["input"][-1]["content"])
        self.assertEqual(result.keyword_scores, {"quantum sensing": 8, "noise": 2.5})
        self.assertEqual(result.negative_keyword_scores, {"quantum communication": 4})
        self.assertEqual(result.reasoning, json.loads(primary)["reasoning"])

    def test_partial_score_recovers_an_omission_accompanied_by_a_rewritten_keyword(self):
        configured = "locality-preserving multipartite purification"
        rewritten = "locality preserving multipartite purificaton"
        primary = _score_payload(keyword_scores={"quantum sensing": 8, rewritten: 9})
        supplementary = json.dumps({"keyword_scores": {"1": 2.5}})
        with _subscription_scoring_agent(primary, supplementary) as (agent, requests):
            result = agent.score_paper_with_keywords(
                "title", ["Alice"], "abstract", {"quantum sensing": 1, configured: 0.5},
            )

        self.assertEqual(len(requests), 2)
        instructions = requests[1]["instructions"]
        labels = instructions.split("关键词与编号：\n")[1].splitlines()[0]
        self.assertEqual(json.loads(labels), {"1": configured})
        self.assertNotIn(rewritten, instructions)
        self.assertEqual(result.keyword_scores, {"quantum sensing": 8, configured: 2.5})
        self.assertEqual(result.total_score, 9.25)

    def test_partial_score_waits_for_stage_retry_when_no_request_budget_remains(self):
        primary = _score_payload(keyword_scores={"quantum sensing": 8})
        for maximum, responses in [(1, [primary]), (2, [503, primary])]:
            with self.subTest(maximum=maximum), _subscription_scoring_agent(
                *responses, '{"keyword_scores": {"1": 2.5}}', maximum=maximum,
            ) as (agent, requests):
                with self.assertRaisesRegex(RuntimeError, "缺少关键词: noise"):
                    agent.score_paper_with_keywords(
                        "title", ["Alice"], "abstract", {"quantum sensing": 1, "noise": 0.5},
                    )
            self.assertEqual(len(requests), maximum)

    def test_score_with_other_invalid_fields_does_not_request_supplementary_scores(self):
        cases = [
            {"keyword_scores": {}},
            {"keyword_scores": {"unrequested keyword": 2}},
            {"keyword_scores": {"quantum sensing": 8, "noise": 2, "unrequested keyword": 1}},
            {"keyword_scores": {"quantum sensing": 11}},
            {"keyword_scores": {"quantum sensing": 8}, "reasoning": ""},
            {"keyword_scores": {"quantum sensing": 8}, "tldr": ""},
            {"keyword_scores": {"quantum sensing": 8}, "extracted_keywords": [0]},
        ]
        for fields in cases:
            with self.subTest(fields=fields), _subscription_scoring_agent(
                _score_payload(**fields), '{"keyword_scores": {"1": 2.5}}',
            ) as (agent, requests):
                with self.assertRaises(RuntimeError):
                    agent.score_paper_with_keywords(
                        "title", ["Alice"], "abstract", {"quantum sensing": 1, "noise": 0.5},
                    )
            self.assertEqual(len(requests), 1)

    def test_bad_supplementary_score_leaves_original_paper_failed_without_more_requests(self):
        primary = _score_payload(keyword_scores={"quantum sensing": 8})
        foreign = "Synthetic unattested keyword"
        for supplementary in (
            503, '{"keyword_scores": {"1": null}}', '{"keyword_scores": {"1": 11}}',
            json.dumps({"keyword_scores": {"1": 2.5, foreign: 3}}),
            '{"keyword_scores": {"noise": 2.5}}',
            '{"keyword_scores": {"1": 2.5}, "reasoning": "unrequested field"}',
        ):
            with self.subTest(supplementary=supplementary), _subscription_scoring_agent(
                primary, supplementary, '{"keyword_scores": {"1": 2.5}}',
            ) as (agent, requests), self.assertLogs("agents.analysis_agent", "WARNING") as logs:
                with self.assertRaisesRegex(RuntimeError, "缺少关键词: noise.*关键词补评失败") as result:
                    agent.score_paper_with_keywords(
                        "title", ["Alice"], "abstract", {"quantum sensing": 1, "noise": 0.5},
                    )
            self.assertEqual(len(requests), 2)
            self.assertNotIn(foreign, "\n".join(logs.output))
            self.assertNotIn(foreign, str(result.exception))

    def test_rejects_missing_tldr_instead_of_persisting_a_placeholder(self):
        payload = _score_payload(tldr="")
        with self.assertRaisesRegex(RuntimeError, "tldr 必须是非空字符串"):
            self._agent_with_response(payload).score_paper_with_keywords(
                "title", ["Alice"], "abstract", {"quantum sensing": 1, "noise": 1}
            )

    def test_translates_english_tldr_without_repeating_scoring(self):
        agent = self._agent_with_response(
            _score_payload(tldr="It improves quantum sensing under realistic noise.")
        )
        calls = []

        def translate(tldr):
            calls.append(tldr)
            return "该论文改进了真实噪声条件下的量子传感方案。"

        agent.translate_tldr = translate
        result = agent.score_paper_with_keywords(
            "title", ["Alice"], "abstract", {"quantum sensing": 1, "noise": 1}
        )
        self.assertEqual(result.tldr, "该论文改进了真实噪声条件下的量子传感方案。")
        self.assertEqual(calls, ["It improves quantum sensing under realistic noise."])

    def test_rejects_untranslated_english_tldr(self):
        agent = self._agent_with_response(_score_payload(tldr="English summary."))
        agent._call_cheap_llm_plain = lambda *_args, **_kwargs: "Still English."
        with self.assertRaisesRegex(RuntimeError, "TL;DR 翻译未返回中文"):
            agent.score_paper_with_keywords(
                "title", ["Alice"], "abstract", {"quantum sensing": 1, "noise": 1}
            )

    def test_history_tldr_translation_fallback_returns_chinese(self):
        agent = AnalysisAgent.__new__(AnalysisAgent)
        responses = iter(["The method improves precision.", "该方法提高了精度。"])
        agent._call_cheap_llm_plain = lambda *_args, **_kwargs: next(responses)
        self.assertEqual(agent.generate_tldr("title", "abstract"), "该方法提高了精度。")

    def test_expert_bonus_uses_only_real_configured_authors_once(self):
        payload = _score_payload(
            expert_authors_found=["Imaginary Person", "Alice Smith", "Alice Smith"]
        )
        with patch.object(settings, "MAX_SCORE_PER_KEYWORD", 10), patch.object(
            settings, "ENABLE_AUTHOR_BONUS", True
        ), patch.object(settings, "EXPERT_AUTHORS", ["alice-smith", "Bob Jones"]), patch.object(
            settings, "AUTHOR_BONUS_POINTS", 3.0
        ), patch.object(
            settings, "SCORE_STRATEGY", "legacy_weighted_keyword_v1"
        ):
            result = self._agent_with_response(payload).score_paper_with_keywords(
                "title",
                ["Alice Smith", "Alice Smith", "Unrelated Author"],
                "abstract",
                {"quantum sensing": 1.0, "noise": 0.5},
            )

        self.assertEqual(result.expert_authors_found, ["Alice Smith"])
        self.assertEqual(result.author_bonus, 3.0)
        self.assertEqual(result.total_score, 12.25)

    def test_expert_bonus_uses_each_authors_configured_points(self):
        payload = _score_payload(expert_authors_found=["Alice Smith", "Bob Jones"])
        with patch.object(settings, "MAX_SCORE_PER_KEYWORD", 10), patch.object(
            settings, "ENABLE_AUTHOR_BONUS", True
        ), patch.object(
            settings, "EXPERT_AUTHORS", ["Alice Smith", "Bob Jones"]
        ), patch.object(
            settings, "AUTHOR_BONUS_POINTS", 3.0
        ), patch.object(
            settings, "AUTHOR_BONUS_BY_AUTHOR", {"Alice Smith": 1.5, "Bob Jones": 4.0}
        ), patch.object(
            settings, "SCORE_STRATEGY", "legacy_weighted_keyword_v1"
        ):
            result = self._agent_with_response(payload).score_paper_with_keywords(
                "title",
                ["Alice Smith", "Bob Jones"],
                "abstract",
                {"quantum sensing": 1.0, "noise": 0.5},
            )

        self.assertEqual(result.expert_authors_found, ["Alice Smith", "Bob Jones"])
        self.assertEqual(result.author_bonus, 5.5)
        self.assertEqual(result.total_score, 14.75)

    def test_invalid_score_configuration_fails_before_an_llm_call(self):
        agent = AnalysisAgent.__new__(AnalysisAgent)
        agent._call_cheap_llm = lambda _prompt, **_kwargs: self.fail("LLM must not be called")
        with patch.object(settings, "MAX_SCORE_PER_KEYWORD", 0):
            with self.assertRaises(ScoreValidationError):
                agent.score_paper_with_keywords("title", ["Alice"], "abstract", {"kw": 1})

    def test_penalty_strategy_subtracts_weighted_relevance_without_lowering_threshold(self):
        payload = _score_payload(
            keyword_scores={
                "quantum sensing": 8,
                "noise": 4,
                "quantum communication": 9,
                "photonic networks": 2,
            },
        )
        with patch.multiple(
            settings,
            SCORE_STRATEGY=WEIGHTED_KEYWORD_WITH_PENALTIES_V1,
            NEGATIVE_KEYWORDS=["quantum communication", "photonic networks"],
            NEGATIVE_KEYWORD_WEIGHTS={
                "quantum communication": 0.5,
                "photonic networks": 0.25,
            },
            ENABLE_AUTHOR_BONUS=False,
            PASSING_SCORE_BASE=5.0,
            PASSING_SCORE_WEIGHT_COEFFICIENT=3.0,
        ):
            result = self._agent_with_response(payload).score_paper_with_keywords(
                "title", ["Alice"], "abstract",
                {"quantum sensing": 1.0, "noise": 0.5},
            )

        self.assertEqual(result.strategy_id, WEIGHTED_KEYWORD_WITH_PENALTIES_V1)
        self.assertEqual(result.keyword_scores, {"quantum sensing": 8.0, "noise": 4.0})
        self.assertEqual(
            result.negative_keyword_scores,
            {"quantum communication": 9.0, "photonic networks": 2.0},
        )
        self.assertEqual(result.negative_keyword_penalty, 5.0)
        self.assertEqual(result.total_score, 5.0)
        self.assertEqual(result.passing_score, 9.5)
        self.assertFalse(result.is_qualified)
        self.assertIn("扣分 5.0", result.qualification_reason)

    def test_penalty_strategy_requires_every_negative_relevance_score(self):
        with patch.multiple(
            settings,
            SCORE_STRATEGY=WEIGHTED_KEYWORD_WITH_PENALTIES_V1,
            NEGATIVE_KEYWORDS=["quantum communication"],
            NEGATIVE_KEYWORD_WEIGHTS={"quantum communication": 0.5},
        ):
            with self.assertRaisesRegex(RuntimeError, "缺少关键词"):
                self._agent_with_response(_score_payload()).score_paper_with_keywords(
                    "title", ["Alice"], "abstract",
                    {"quantum sensing": 1.0, "noise": 0.5},
                )

    def test_penalty_strategy_rejects_overlap_before_llm_request(self):
        agent = AnalysisAgent.__new__(AnalysisAgent)
        agent._call_cheap_llm = lambda _prompt, **_kwargs: self.fail("LLM must not be called")
        with patch.multiple(
            settings,
            SCORE_STRATEGY=WEIGHTED_KEYWORD_WITH_PENALTIES_V1,
            NEGATIVE_KEYWORDS=["Noise"],
            NEGATIVE_KEYWORD_WEIGHTS={"Noise": 0.5},
        ):
            with self.assertRaisesRegex(ScoreValidationError, "不能同时作为加分关键词"):
                agent.score_paper_with_keywords(
                    "title", ["Alice"], "abstract", {"noise": 0.5}
                )

    def test_penalty_details_are_visible_in_markdown_scoring_module(self):
        renderer = ScoringRenderer(FormatHelper("mkdocs"))
        payload = _score_payload(
            keyword_scores={
                "quantum sensing": 8,
                "noise": 2.5,
                "quantum communication": 9,
            },
        )
        with patch.multiple(
            settings,
            SCORE_STRATEGY=WEIGHTED_KEYWORD_WITH_PENALTIES_V1,
            NEGATIVE_KEYWORDS=["quantum communication"],
            NEGATIVE_KEYWORD_WEIGHTS={"quantum communication": 0.5},
            ENABLE_AUTHOR_BONUS=False,
        ):
            result = self._agent_with_response(payload).score_paper_with_keywords(
                "title", ["Alice"], "abstract",
                {"quantum sensing": 1.0, "noise": 0.5},
            )
            lines = renderer.render(
                {"score_response": result, "keywords_dict": {"quantum sensing": 1.0, "noise": 0.5}},
                {"format": "list", "show_details": True, "show_reasoning": False},
            )
        self.assertIn("不关注：quantum communication", "\n".join(lines))
        self.assertIn("→ -4.5", "\n".join(lines))

    def test_v2_reference_keywords_cannot_lower_core_qualification(self):
        payload = _score_payload(
            keyword_scores={"core": 5.9, "reference": 10},
        )
        with patch.object(settings, "SCORE_STRATEGY", CORE_RELEVANCE_V2), patch.object(
            settings, "PRIMARY_KEYWORDS", ["core"]
        ), patch.object(settings, "CORE_RELEVANCE_THRESHOLD", 6.0), patch.object(
            settings, "CORE_KEYWORD_MIN_SCORE", 5.0
        ), patch.object(settings, "REFERENCE_RANKING_WEIGHT", 1.0):
            result = self._agent_with_response(payload).score_paper_with_keywords(
                "title", ["Alice"], "abstract", {"core": 1.0, "reference": 0.01}
            )

        self.assertFalse(result.is_qualified)
        self.assertEqual(result.relevance_score, 5.9)
        self.assertEqual(result.qualification_threshold, 6.0)
        self.assertEqual(result.core_keywords_used, ["core"])

    def test_v2_accepts_call_scoped_core_keyword_sources(self):
        payload = _score_payload(keyword_scores={"core": 5.0, "reference": 9.0})
        with patch.object(settings, "SCORE_STRATEGY", CORE_RELEVANCE_V2), patch.object(
            settings, "PRIMARY_KEYWORDS", ["core"]
        ), patch.object(settings, "CORE_RELEVANCE_THRESHOLD", 6.0), patch.object(
            settings, "CORE_KEYWORD_MIN_SCORE", 7.0
        ), patch.object(settings, "REFERENCE_RANKING_WEIGHT", 0.5):
            result = self._agent_with_response(payload).score_paper_with_keywords(
                "title", ["Alice"], "abstract", {"core": 1.0, "reference": 1.0},
                primary_keywords_override=["reference"],
            )

        self.assertTrue(result.is_qualified)
        self.assertEqual(result.core_keywords_used, ["reference"])
        self.assertEqual(result.relevance_score, 9.0)

    def test_v2_explicitly_empty_core_sources_do_not_fall_back_to_all(self):
        with patch.object(settings, "SCORE_STRATEGY", CORE_RELEVANCE_V2):
            with self.assertRaisesRegex(ScoreValidationError, "至少需要启用一个"):
                self._agent_with_response(_score_payload()).score_paper_with_keywords(
                    "title", ["Alice"], "abstract", {"quantum sensing": 1.0, "noise": 0.5},
                    primary_keywords_override=[],
                )

    def test_v2_expert_author_cannot_qualify_zero_core_relevance(self):
        payload = _score_payload(keyword_scores={"core": 0, "reference": 10})
        with patch.object(settings, "SCORE_STRATEGY", CORE_RELEVANCE_V2), patch.object(
            settings, "PRIMARY_KEYWORDS", ["core"]
        ), patch.object(settings, "CORE_RELEVANCE_THRESHOLD", 6.0), patch.object(
            settings, "CORE_KEYWORD_MIN_SCORE", 7.0), patch.object(
            settings, "REFERENCE_RANKING_WEIGHT", 1.0
        ), patch.object(settings, "ENABLE_AUTHOR_BONUS", True), patch.object(
            settings, "EXPERT_AUTHORS", ["Alice Smith"]
        ), patch.object(settings, "AUTHOR_BONUS_POINTS", 50.0):
            result = self._agent_with_response(payload).score_paper_with_keywords(
                "title", ["Alice Smith"], "abstract", {"core": 1.0, "reference": 1.0}
            )

        self.assertFalse(result.is_qualified)
        self.assertEqual(result.author_bonus, 0.0)
        self.assertEqual(result.author_preference_bonus, 0.0)
        self.assertEqual(result.ranking_score, 10.0)

    def test_v2_strong_primary_match_qualifies_and_author_only_changes_ranking(self):
        payload = _score_payload(keyword_scores={"core": 8, "reference": 2})
        common = dict(
            SCORE_STRATEGY=CORE_RELEVANCE_V2,
            PRIMARY_KEYWORDS=["core"],
            CORE_RELEVANCE_THRESHOLD=6.0,
            CORE_KEYWORD_MIN_SCORE=7.0,
            REFERENCE_RANKING_WEIGHT=0.5,
            ENABLE_AUTHOR_BONUS=True,
            EXPERT_AUTHORS=["Alice Smith"],
            AUTHOR_BONUS_POINTS=3.0,
        )
        with patch.multiple(settings, **common):
            expert = self._agent_with_response(payload).score_paper_with_keywords(
                "title", ["Alice Smith"], "abstract", {"core": 1.0, "reference": 1.0}
            )
            nonexpert = self._agent_with_response(payload).score_paper_with_keywords(
                "title", ["Other Author"], "abstract", {"core": 1.0, "reference": 1.0}
            )

        self.assertTrue(expert.is_qualified)
        self.assertTrue(nonexpert.is_qualified)
        self.assertEqual(expert.relevance_score, nonexpert.relevance_score)
        self.assertEqual(expert.ranking_score, nonexpert.ranking_score + 3.0)

    def test_v2_without_primary_keywords_has_explicit_safe_fallback(self):
        payload = _score_payload(keyword_scores={"reference": 8, "other": 1})
        with patch.object(settings, "SCORE_STRATEGY", CORE_RELEVANCE_V2), patch.object(
            settings, "PRIMARY_KEYWORDS", []
        ), patch.object(settings, "CORE_RELEVANCE_THRESHOLD", 4.0), patch.object(
            settings, "CORE_KEYWORD_MIN_SCORE", 7.0), patch.object(
            settings, "REFERENCE_RANKING_WEIGHT", 0.25):
            result = self._agent_with_response(payload).score_paper_with_keywords(
                "title", ["Alice"], "abstract", {"reference": 1.0, "other": 1.0}
            )

        self.assertTrue(result.is_qualified)
        self.assertEqual(result.core_keywords_used, ["reference", "other"])
        self.assertIn("未配置主要关键词", result.qualification_reason)

    def test_scoring_renderer_uses_configured_maximum_not_hardcoded_ten(self):
        renderer = ScoringRenderer(FormatHelper("mkdocs"))
        response = type(
            "Score", (),
            {
                "total_score": 4.0,
                "passing_score": 3.0,
                "is_qualified": True,
                "keyword_scores": {"kw": 4.0},
                "author_bonus": 0.0,
                "expert_authors_found": [],
                "reasoning": "test",
            },
        )()
        with patch.object(settings, "MAX_SCORE_PER_KEYWORD", 5):
            lines = renderer.render(
                {"score_response": response, "keywords_dict": {"kw": 1.0}},
                {"format": "list", "show_details": True, "show_reasoning": False},
            )
        self.assertIn("4.0/5", "\n".join(lines))


if __name__ == "__main__":
    unittest.main()
