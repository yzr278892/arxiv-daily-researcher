import json
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import patch

from agents.analysis_agent import AnalysisAgent
from config import LLMConfig, settings
from utils.daily_research_fingerprints import _model_settings
from utils.llm_model_identity import freeze_model_config, freeze_task_models, model_cache_identity


def test_provider_identity_is_normalized_without_credentials():
    model = LLMConfig(api_key="synthetic-key", model_name="same-model", base_url="https://provider-one.test/v1/")
    first = model_cache_identity(model, 0.3)
    equivalent = model_cache_identity(model.model_copy(update={"base_url": "https://provider-one.test/v1"}), 0.3)
    changed = model_cache_identity(model.model_copy(update={"base_url": "https://provider-two.test/v1"}), 0.3)
    assert first == equivalent and first != changed
    assert "provider-one" not in json.dumps(first) and "synthetic-key" not in json.dumps(first)


def test_subscription_identity_matches_actual_reasoning_and_pinned_account():
    model = LLMConfig(api_key="unused", auth_mode="subscription", reasoning_effort="low")
    with patch("utils.subscription_state.selected_account", return_value={"client_id": "oaiapp_first"}) as select:
        frozen = freeze_task_models(model, model)
        assert select.call_count == 1
    first = _model_settings(frozen["cheap"], 0.3)
    with patch("utils.subscription_state.selected_account", side_effect=AssertionError("must not reread active account")):
        assert _model_settings(frozen["cheap"], 0.9) == first
    assert first != model_cache_identity(replace(frozen["cheap"], reasoning_effort="high"), 0.3)
    assert first != model_cache_identity(replace(frozen["cheap"], subscription_account_id="oaiapp_second"), 0.3)
    assert "temperature" not in first


def test_running_agent_uses_one_model_snapshot_for_requests_and_fingerprints():
    model = LLMConfig(api_key="synthetic-key", base_url="https://provider-one.test/v1", model_name="original", reasoning_effort="low")
    with patch.object(settings, "CHEAP_LLM", model), patch.object(settings, "SMART_LLM", model), patch(
        "agents.analysis_agent.build_llm_client", side_effect=lambda *args, **kwargs: SimpleNamespace(base_url=kwargs["model_config"].base_url),
    ), patch("agents.analysis_agent.MineruParser"), patch.object(settings, "TOKEN_TRACKING_ENABLED", False):
        agent = AnalysisAgent()
        original = model_cache_identity(agent.cheap_model_config, 0.3)
        model.model_name = "edited"
        model.base_url = "https://provider-two.test/v1"
        model.reasoning_effort = "high"
        with patch("agents.analysis_agent.call_llm_with_fallback", return_value=("OK", None)) as request:
            assert agent._call_cheap_llm_plain("test") == "OK"
        assert request.call_args.args[1] == "original"
        assert request.call_args.kwargs["reasoning_effort"] == "low"
        assert request.call_args.kwargs["base_url"] == "https://provider-one.test/v1"
        assert model_cache_identity(agent.cheap_model_config, 0.3) == original


def test_api_auto_fallback_effort_is_part_of_cache_identity():
    model = LLMConfig(api_key="synthetic-key", reasoning_effort="low")
    first = model_cache_identity(model, 0.3)
    model.reasoning_effort = "high"
    assert model_cache_identity(model, 0.3) != first
