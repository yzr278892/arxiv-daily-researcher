from datetime import datetime, timedelta, timezone
import json
from types import SimpleNamespace
from unittest.mock import patch

import httpx
import openai
import pytest

from agents.analysis_agent import AnalysisAgent, LLMResponseError
from config import settings
from utils import llm_endpoint_capabilities as caps


@pytest.fixture(autouse=True)
def isolated_capabilities(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "DATA_DIR", tmp_path)
    caps.clear_endpoint_capability_cache_for_tests()
    yield
    caps.clear_endpoint_capability_cache_for_tests()


def missing_model():
    return openai.NotFoundError("model does not exist", response=httpx.Response(
        404, request=httpx.Request("POST", "https://synthetic.test/v1/chat/completions")),
        body={"error": {"code": "model_not_found", "param": "model"}})


def test_model_404_never_poison_endpoint_after_restart():
    base = "https://synthetic.test/v1"
    agent = AnalysisAgent.__new__(AnalysisAgent)
    agent.cheap_client = SimpleNamespace(base_url=base, responses=SimpleNamespace(create=lambda **kw: None))
    with patch.object(settings.CHEAP_LLM, "base_url", base), patch(
        "agents.analysis_agent.call_chat_completion", side_effect=missing_model(),
    ), patch("agents.analysis_agent.call_responses") as fallback:
        with pytest.raises(LLMResponseError):
            agent._call_llm_with_fallback(agent.cheap_client, "wrong-model", "test", None)
        fallback.assert_not_called()
    caps.clear_endpoint_capability_cache_for_tests()
    with patch.object(settings.CHEAP_LLM, "base_url", base), patch(
        "agents.analysis_agent.call_chat_completion", return_value=SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content="OK"))]),
    ) as call:
        text, _ = agent._call_llm_with_fallback(agent.cheap_client, "correct-model", "test", None)
    assert text == "OK" and call.call_count == 1


def test_unsupported_route_expires_and_manual_reset_reprobes(tmp_path):
    base = "https://synthetic.test/v1"
    caps.record_endpoint_capability(base, "responses", "unsupported", reason="unknown endpoint")
    assert caps.endpoint_is_known_unsupported(base, "responses")
    caps.clear_endpoint_capability_cache_for_tests()
    assert caps.endpoint_is_known_unsupported(base, "responses")
    path = tmp_path / caps._CACHE_FILENAME
    data = json.loads(path.read_text())
    data[base]["responses"]["observed_at"] = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
    path.write_text(json.dumps(data))
    caps.clear_endpoint_capability_cache_for_tests()
    assert not caps.endpoint_is_known_unsupported(base, "responses")
    caps.record_endpoint_capability(base, "responses", "unsupported")
    caps.reset_endpoint_capabilities(base)
    assert not caps.endpoint_is_known_unsupported(base, "responses")


def test_legacy_ambiguous_404_observations_are_discarded(tmp_path):
    base = "https://synthetic.test/v1"
    (tmp_path / caps._CACHE_FILENAME).write_text(json.dumps({base: {
        "chat_completions": {"state": "unsupported", "observed_at": datetime.now(timezone.utc).isoformat(),
                             "reason": "model_not_found"}}}))
    assert not caps.endpoint_is_known_unsupported(base, "chat_completions")


@pytest.mark.parametrize("message,expected", [
    ("404 not found", False),
    ("404 unknown endpoint /responses", True),
    ("404 model_not_found", False),
    ("model not supported on this endpoint", False),
    ("404 Cannot POST /v1/responses", True),
])
def test_only_route_evidence_is_persisted(message, expected):
    error = RuntimeError(message)
    error.status_code = 404
    assert caps.is_unsupported_endpoint_error(error) is expected


def test_sanitize_reason_redacts_credentials_and_userinfo():
    raw = (
        "api_key=my-secret-value authorization: Bearer tok_123 "
        "sk-liveSecretKey99 https://alice:s3cr3t@relay.example.test/v1"
    )
    sanitized = caps._sanitize_reason(raw)
    assert "my-secret-value" not in sanitized
    assert "tok_123" not in sanitized
    assert "liveSecretKey99" not in sanitized
    assert "alice:s3cr3t" not in sanitized
    assert "relay.example.test/v1" in sanitized
