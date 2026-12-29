"""Regression tests for runtime generation-parameter negotiation."""

import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from config import LLMConfig, settings
from utils.llm_parameters import (
    call_with_adaptive_parameters,
    clear_parameter_cache,
    effective_model_parameters,
    generation_parameter_candidates,
    unsupported_parameter,
)


class _ParameterRejected(Exception):
    """Minimal OpenAI-compatible capability error for tests."""

    def __init__(self, parameter, *, status_code=400):
        self.status_code = status_code
        self.body = {
            "error": {
                "message": (
                    f"Unsupported parameter: '{parameter}' is not supported "
                    "with this model."
                ),
                "param": parameter,
                "code": "unsupported_parameter",
            }
        }
        super().__init__(self.body["error"]["message"])


class ParameterNegotiationTests(unittest.TestCase):
    def setUp(self):
        clear_parameter_cache()

    def tearDown(self):
        clear_parameter_cache()

    def test_auto_prefers_temperature_then_reasoning_then_minimal(self):
        candidates = generation_parameter_candidates(
            "any-model", 0.3, endpoint="chat_completions", parameter_mode="auto"
        )
        self.assertEqual(
            candidates,
            [
                {"temperature": 0.3},
                {"reasoning_effort": "medium"},
                {},
            ],
        )

    def test_explicit_modes_only_change_the_order(self):
        reasoning = generation_parameter_candidates(
            "custom", 0.7, parameter_mode="reasoning", reasoning_effort="high"
        )
        self.assertEqual(
            reasoning,
            [
                {"reasoning_effort": "high"},
                {"temperature": 0.7},
                {},
            ],
        )
        temperature = generation_parameter_candidates(
            "custom", 0.7, parameter_mode="temperature"
        )
        self.assertEqual(
            temperature,
            [
                {"temperature": 0.7},
                {"reasoning_effort": "medium"},
                {},
            ],
        )

    def test_responses_uses_nested_reasoning_payload(self):
        candidates = generation_parameter_candidates(
            "any-model",
            0.3,
            endpoint="responses",
            parameter_mode="reasoning",
            reasoning_effort="low",
        )
        self.assertEqual(candidates[0], {"reasoning": {"effort": "low"}})
        self.assertEqual(candidates[1], {"temperature": 0.3})

    def test_none_temperature_is_skipped(self):
        candidates = generation_parameter_candidates(
            "any-model", None, parameter_mode="auto"
        )
        self.assertEqual(candidates, [{"reasoning_effort": "medium"}, {}])

    def test_invalid_configuration_fails_early(self):
        with self.assertRaises(ValueError):
            generation_parameter_candidates("m", 0.3, parameter_mode="nope")
        with self.assertRaises(ValueError):
            generation_parameter_candidates("m", 0.3, reasoning_effort="nope")

    def test_unsupported_parameter_only_matches_capability_errors(self):
        self.assertEqual(
            unsupported_parameter(_ParameterRejected("temperature")), "temperature"
        )
        self.assertEqual(
            unsupported_parameter(_ParameterRejected("reasoning_effort")), "reasoning"
        )
        self.assertIsNone(unsupported_parameter(RuntimeError("Invalid API key")))
        self.assertIsNone(
            unsupported_parameter(
                _ParameterRejected("temperature", status_code=500)
            )
        )
        self.assertIsNone(unsupported_parameter(ValueError("bad json")))
        ambiguous = _ParameterRejected("temperature and reasoning_effort")
        self.assertEqual(
            unsupported_parameter(ambiguous, preferred="reasoning"), "reasoning"
        )
        self.assertEqual(
            unsupported_parameter(ambiguous, preferred="temperature"), "temperature"
        )

    def test_rejected_temperature_falls_back_and_is_cached(self):
        calls = []

        def call(**kwargs):
            calls.append(kwargs)
            if "temperature" in kwargs:
                raise _ParameterRejected("temperature")
            return "ok"

        result = call_with_adaptive_parameters(
            call,
            model_name="provider-model",
            base_url="https://example.test/v1",
            endpoint="chat_completions",
            parameter_mode="auto",
            temperature=0.3,
            reasoning_effort="medium",
            extra={"model": "provider-model", "messages": []},
        )
        self.assertEqual(result, "ok")
        self.assertIn("temperature", calls[0])
        self.assertNotIn("temperature", calls[1])
        self.assertEqual(calls[1]["reasoning_effort"], "medium")

        calls.clear()
        call_with_adaptive_parameters(
            call,
            model_name="provider-model",
            base_url="https://example.test/v1",
            endpoint="chat_completions",
            parameter_mode="auto",
            temperature=0.3,
            reasoning_effort="medium",
            extra={"model": "provider-model", "messages": []},
        )
        self.assertNotIn("temperature", calls[0])
        self.assertEqual(calls[0]["reasoning_effort"], "medium")

    def test_both_parameters_rejected_uses_minimal_request(self):
        calls = []

        def call(**kwargs):
            calls.append(kwargs)
            if "temperature" in kwargs:
                raise _ParameterRejected("temperature")
            if "reasoning_effort" in kwargs:
                raise _ParameterRejected("reasoning_effort")
            return "ok"

        with self.assertLogs("utils.llm_parameters", level="WARNING") as logs:
            result = call_with_adaptive_parameters(
                call,
                model_name="minimal-model",
                base_url="https://example.test/v1",
                endpoint="chat_completions",
                parameter_mode="auto",
                temperature=0.3,
                reasoning_effort="medium",
                extra={"model": "minimal-model", "messages": []},
            )
        self.assertEqual(result, "ok")
        self.assertEqual(len(calls), 3)
        self.assertEqual(calls[-1], {"model": "minimal-model", "messages": []})
        self.assertEqual(len(logs.records), 2)

    def test_unrelated_error_is_not_retried(self):
        calls = []

        def call(**kwargs):
            calls.append(kwargs)
            raise RuntimeError("rate limit")

        with self.assertRaises(RuntimeError):
            call_with_adaptive_parameters(
                call,
                model_name="m",
                base_url="https://example.test/v1",
                endpoint="chat_completions",
                parameter_mode="auto",
                temperature=0.3,
                reasoning_effort="medium",
                extra={"model": "m", "messages": []},
            )
        self.assertEqual(len(calls), 1)

    def test_config_defaults_and_fingerprint_snapshot(self):
        model = LLMConfig(api_key="k")
        self.assertEqual(model.parameter_mode, "auto")
        self.assertEqual(model.reasoning_effort, "medium")
        self.assertEqual(
            effective_model_parameters("gpt-4o", 0.3),
            {"model_name": "gpt-4o", "temperature": 0.3, "parameter_mode": "auto", "reasoning_effort": "medium"},
        )
        self.assertEqual(
            effective_model_parameters(
                "custom", 0.3, parameter_mode="reasoning", reasoning_effort="high"
            ),
            {"model_name": "custom", "reasoning_effort": "high", "parameter_mode": "reasoning", "temperature": 0.3},
        )

    def test_analysis_agent_downgrades_chat_parameters_without_failing(self):
        from agents.analysis_agent import AnalysisAgent

        agent = AnalysisAgent.__new__(AnalysisAgent)
        agent.cheap_client = SimpleNamespace(
            base_url="https://example.test/v1",
            responses=SimpleNamespace(create=lambda **_: None),
        )
        agent.smart_client = object()
        chat_result = SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content="ok"))]
        )
        attempts = []

        def fake_call(client, **kwargs):
            attempts.append(kwargs)
            if "temperature" in kwargs:
                raise _ParameterRejected("temperature")
            return chat_result

        with patch.object(settings.CHEAP_LLM, "model_name", "any-model"), patch.object(
            settings.CHEAP_LLM, "base_url", "https://example.test/v1"
        ), patch.object(settings.CHEAP_LLM, "parameter_mode", "auto"), patch(
            "agents.analysis_agent.call_chat_completion", side_effect=fake_call
        ):
            result, _ = agent._call_llm_with_fallback(
                agent.cheap_client, "any-model", "prompt", 0.3
            )

        self.assertEqual(result, "ok")
        self.assertIn("temperature", attempts[0])
        self.assertNotIn("temperature", attempts[1])
        self.assertEqual(attempts[1]["reasoning_effort"], "medium")

    def test_subscription_only_sends_reasoning_even_in_temperature_mode(self):
        from agents.analysis_agent import AnalysisAgent

        agent = AnalysisAgent.__new__(AnalysisAgent)
        agent.cheap_client = SimpleNamespace(subscription_provider="openai_siwc")
        agent.smart_client = object()
        chat_result = SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content="ok"))]
        )
        for mode in ("auto", "temperature"):
            with self.subTest(mode=mode):
                attempts = []

                def fake_call(client, **kwargs):
                    attempts.append(kwargs)
                    return chat_result

                with patch.object(
                    settings.CHEAP_LLM, "parameter_mode", mode
                ), patch.object(
                    settings.CHEAP_LLM, "reasoning_effort", "high"
                ), patch(
                    "agents.analysis_agent.call_chat_completion", side_effect=fake_call
                ):
                    result, _ = agent._call_llm_with_fallback(
                        agent.cheap_client, "any-model", "prompt", 0.3
                    )

                self.assertEqual(result, "ok")
                self.assertEqual(len(attempts), 1)
                self.assertNotIn("temperature", attempts[0])
                self.assertEqual(attempts[0]["reasoning_effort"], "high")


if __name__ == "__main__":
    unittest.main()
