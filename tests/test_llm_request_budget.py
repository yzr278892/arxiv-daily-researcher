"""Count real SDK transport calls across nested retries and negotiation."""

from contextlib import ExitStack
import json
from pathlib import Path
import sys
from unittest.mock import patch

import httpx
import openai
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from agents.analysis_agent import AnalysisAgent
from config import settings
from modes.daily_research import _deep_analyze_single_paper
from utils.daily_research_errors import PaperStageError
from utils.llm_model_identity import ModelConfiguration
from utils.llm_request_budget import llm_request_budget, request_budget_exhausted
from utils.llm_request_pool import call_chat_completion


def agent_for(client):
    agent = AnalysisAgent.__new__(AnalysisAgent)
    agent.smart_client = client
    agent._health_recorder = None
    agent.model_configs = {"smart": ModelConfiguration(
        api_key="synthetic-only", base_url="https://budget.example.test/v1", model_name="synthetic-model",
    )}
    agent.deep_template = {"modules": [{"id": "summary", "prompt": "Summarize the supplied text."}]}
    return agent


@pytest.mark.parametrize("status,expected_calls", [(500, 4), (429, 4), (401, 1)])
def test_deep_stage_does_not_multiply_sdk_and_application_retries(status, expected_calls):
    requests = []

    def transport(request):
        requests.append(request)
        return httpx.Response(status, json={"error": {"message": "synthetic provider failure"}})

    with ExitStack() as stack:
        client = stack.enter_context(openai.OpenAI(
            api_key="synthetic-only", base_url="https://budget.example.test/v1", max_retries=2,
            http_client=httpx.Client(transport=httpx.MockTransport(transport)),
        ))
        for name, value in {
            "LLM_RETRY_MAX_ATTEMPTS": 4, "RETRY_MAX_ATTEMPTS": 3,
            "TOKEN_TRACKING_ENABLED": False, "LLM_REQUEST_POOL_ENABLED": False,
            "RETRY_MIN_WAIT": 0, "RETRY_MAX_WAIT": 0,
        }.items():
            stack.enter_context(patch.object(settings, name, value))
        stack.enter_context(patch("tenacity.wait_exponential_jitter", return_value=lambda _: 0))
        agent = agent_for(client)
        stack.enter_context(patch.object(agent, "_download_and_parse_pdf", return_value=""))
        with pytest.raises(PaperStageError, match="synthetic provider failure"):
            _deep_analyze_single_paper({
                "paper_id": "synthetic-paper", "title": "Synthetic research",
                "abstract": "Synthetic abstract", "pdf_url": None,
            }, agent)
        assert client.max_retries == 2  # Other callers retain their configuration.
    assert len(requests) == expected_calls
    assert not request_budget_exhausted()  # A future task gets a fresh budget.


def test_validation_retry_and_transient_retry_share_the_remaining_requests():
    bodies = [None, "{}", None, json.dumps({"summary": "A valid synthetic result."})]
    requests = []

    def transport(request):
        requests.append(request)
        content = bodies.pop(0)
        if content is None:
            return httpx.Response(500, json={"error": {"message": "synthetic provider failure"}})
        return httpx.Response(200, json={
            "id": "synthetic", "object": "chat.completion", "created": 0,
            "model": "synthetic-model", "choices": [{"index": 0,
                "message": {"role": "assistant", "content": content}, "finish_reason": "stop"}],
        })

    with ExitStack() as stack:
        client = stack.enter_context(openai.OpenAI(
            api_key="synthetic-only", base_url="https://budget.example.test/v1", max_retries=2,
            http_client=httpx.Client(transport=httpx.MockTransport(transport)),
        ))
        for name, value in {
            "LLM_RETRY_MAX_ATTEMPTS": 4, "RETRY_MAX_ATTEMPTS": 3,
            "TOKEN_TRACKING_ENABLED": False, "LLM_REQUEST_POOL_ENABLED": False,
            "RETRY_MIN_WAIT": 0, "RETRY_MAX_WAIT": 0,
        }.items():
            stack.enter_context(patch.object(settings, name, value))
        stack.enter_context(patch("tenacity.wait_exponential_jitter", return_value=lambda _: 0))
        agent = agent_for(client)
        stack.enter_context(patch.object(agent, "_download_and_parse_pdf", return_value=""))
        result = _deep_analyze_single_paper({
            "paper_id": "synthetic-paper", "title": "Synthetic research",
            "abstract": "Synthetic abstract", "pdf_url": None,
        }, agent)
    assert result["analysis"]["summary"] == "A valid synthetic result."
    assert len(requests) == 4


def test_explicit_budget_counts_raw_calls_and_restarts_for_the_next_stage():
    requests = []

    def transport(request):
        requests.append(request)
        return httpx.Response(200, json={"choices": [{"message": {"content": "OK"}}]})

    with openai.OpenAI(api_key="synthetic-only", max_retries=2,
                       http_client=httpx.Client(transport=httpx.MockTransport(transport))) as client:
        for _ in range(2):
            with llm_request_budget(1), patch.object(settings, "LLM_REQUEST_POOL_ENABLED", False):
                call_chat_completion(client, model="synthetic", messages=[])
                assert request_budget_exhausted()
                with pytest.raises(RuntimeError, match="上限"):
                    call_chat_completion(client, model="synthetic", messages=[])
    assert len(requests) == 2
