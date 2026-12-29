"""Inspect cache boundaries and compatibility handling on real SDK requests."""

from contextlib import contextmanager
import json
from pathlib import Path
import sys
from unittest.mock import patch

import httpx
import openai
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from config import settings
from utils import subscription_siwc as siwc
from utils.llm_protocol import call_llm_with_fallback
from utils.llm_request_budget import llm_request_budget
from utils.llm_request_pool import call_chat_completion
from utils.subscription_state import SubscriptionError, SubscriptionLimitError


def completed_stream(text="OK"):
    events = [
        {"type": "response.output_text.delta", "delta": text, "sequence_number": 1},
        {"type": "response.completed", "response": {"usage": {
            "input_tokens": 1200, "output_tokens": 1,
            "input_tokens_details": {"cached_tokens": 1024},
        }}},
    ]
    wire = "".join("data: " + json.dumps(event) + "\n\n" for event in events)
    return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=wire.encode())


def messages(paper="Synthetic paper A"):
    return [
        {"role": "system", "content": "Apply the fixed scientific review rubric."},
        {"role": "developer", "content": "Preserve evidence and return the requested fields."},
        {"role": "user", "content": paper},
    ]


@contextmanager
def adapter_with_transport(transport):
    original = openai.OpenAI

    def factory(**kwargs):
        supplied_transport = kwargs.pop("http_client", None)
        if supplied_transport is not None:
            supplied_transport.close()
        return original(**kwargs, http_client=httpx.Client(transport=httpx.MockTransport(transport)))

    client = siwc.SIWCClient(account_id="synthetic-cache-registration")
    try:
        with patch("openai.OpenAI", side_effect=factory), patch.object(
            siwc, "get_access_token", return_value="synthetic-only"
        ), patch.object(siwc, "_block_quota"), patch.object(settings, "LLM_REQUEST_POOL_ENABLED", False):
            yield client
    finally:
        client.close()


@pytest.mark.parametrize("model", ["gpt-5.6", "gpt-6-luna", "gpt6luna", "gpt-6.1-sol"])
def test_different_papers_share_an_exact_first_prefix_without_padding(model):
    bodies = []

    def transport(request):
        bodies.append(json.loads(request.content))
        return completed_stream()

    with adapter_with_transport(transport) as client:
        for paper in ("Synthetic paper A", "Synthetic paper B"):
            response = call_chat_completion(client, model=model, messages=messages(paper))
            assert response.usage.input_tokens_details.cached_tokens == 1024
    prefix = {"role": "developer", "content": [{
        "type": "input_text",
        "text": "Apply the fixed scientific review rubric.\n\nPreserve evidence and return the requested fields.",
        "prompt_cache_breakpoint": {"mode": "explicit"},
    }]}
    assert bodies[0]["input"][0] == bodies[1]["input"][0] == prefix
    for body, paper in zip(bodies, ("Synthetic paper A", "Synthetic paper B")):
        assert body["input"] == [prefix, {"role": "user", "content": paper}]
        assert body["model"] == model
        assert body["store"] is False and body["stream"] is True
        assert "instructions" not in body
        assert "prompt_cache_options" not in body  # Keep the provider's default lifetime.
        assert "prompt_cache_key" not in body


@pytest.mark.parametrize("model", ["gpt-5.5", "gpt-4.1", "gpt", "custom-model"])
def test_other_models_preserve_the_existing_instructions_shape(model):
    bodies = []

    def transport(request):
        bodies.append(json.loads(request.content))
        return completed_stream()

    with adapter_with_transport(transport) as client:
        call_chat_completion(client, model=model, messages=messages())
    assert bodies[0]["instructions"] == "\n\n".join(message["content"] for message in messages()[:2])
    assert bodies[0]["input"] == [messages()[-1]]
    assert "prompt_cache_breakpoint" not in json.dumps(bodies[0])


def test_responses_passes_allowed_cache_options_through_the_pinned_sdk():
    bodies = []

    def transport(request):
        bodies.append(json.loads(request.content))
        return completed_stream()

    with adapter_with_transport(transport) as client:
        response = client.generate_responses(
            model="gpt-6-luna", instructions="Fixed rubric.", input="Synthetic paper.",
            prompt_cache_key="synthetic-rubric", prompt_cache_options={
                "mode": "implicit", "ttl": "30m", "unknown": "never forward",
            }, prompt_cache_retention="24h", previous_response_id="synthetic-previous",
            max_output_tokens=20, temperature=0.2,
        )
    assert response.output_text == "OK"
    assert bodies[0]["prompt_cache_key"] == "synthetic-rubric"
    assert bodies[0]["prompt_cache_options"] == {"mode": "implicit", "ttl": "30m"}
    for forbidden in ("extra_body", "prompt_cache_retention", "previous_response_id", "max_output_tokens", "temperature"):
        assert forbidden not in bodies[0]


@pytest.mark.parametrize("status", [400, 422])
def test_cache_field_rejection_downgrades_once_and_remembers_the_model(status):
    bodies = []

    def transport(request):
        body = json.loads(request.content)
        bodies.append(body)
        if "prompt_cache_breakpoint" in json.dumps(body):
            return httpx.Response(status, json={"error": {
                "param": "input[0].content[0].prompt_cache_breakpoint",
                "message": "Unknown parameter: prompt_cache_breakpoint", "code": "unknown_parameter",
            }})
        return completed_stream()

    with adapter_with_transport(transport) as client:
        for paper in ("Synthetic paper A", "Synthetic paper B"):
            assert call_chat_completion(
                client, model="gpt-6-luna", messages=messages(paper),
                prompt_cache_key="synthetic-rubric", prompt_cache_options={"mode": "implicit"},
            ).choices[0].message.content == "OK"
    assert len(bodies) == 3
    for body, paper in zip(bodies[1:], ("Synthetic paper A", "Synthetic paper B")):
        assert body["instructions"] == "\n\n".join(message["content"] for message in messages()[:2])
        assert body["input"] == [{"role": "user", "content": paper}]
        assert "prompt_cache" not in json.dumps(body)


@pytest.mark.parametrize("reject_cache_controls", [False, True])
def test_subscription_scoring_keeps_json_instruction_in_responses_input(reject_cache_controls):
    bodies = []

    def transport(request):
        body = json.loads(request.content)
        bodies.append(body)
        if "json" not in json.dumps(body["input"]).casefold():
            return httpx.Response(400, json={"error": {
                "param": "input",
                "message": "Response input messages must contain the word JSON in JSON mode.",
            }})
        if reject_cache_controls and "prompt_cache_breakpoint" in json.dumps(body["input"]):
            return httpx.Response(400, json={"error": {
                "param": "input[0].content[0].prompt_cache_breakpoint",
                "message": "Unknown parameter: prompt_cache_breakpoint",
            }})
        return completed_stream('{"score": 3}')

    with adapter_with_transport(transport) as client:
        result, _ = call_llm_with_fallback(
            client, "gpt-6-luna", "Score a synthetic paper.", None,
            response_format={"type": "json_object"},
            system_prompt="Apply the fixed scoring rubric.",
        )
    assert json.loads(result) == {"score": 3}
    assert len(bodies) == (2 if reject_cache_controls else 1)
    assert all(body["text"] == {"format": {"type": "json_object"}} for body in bodies)


@pytest.mark.parametrize("status,code,param,error_type", [
    (401, "invalid_api_key", None, SubscriptionError),
    (400, "context_length_exceeded", "input", SubscriptionError),
    (429, "subscription_sharing_usage_limit_exceeded", None, SubscriptionLimitError),
    (400, "subscription_sharing_usage_limit_exceeded", "prompt_cache_options", SubscriptionLimitError),
])
def test_authorization_quota_and_context_errors_never_trigger_cache_fallback(status, code, param, error_type):
    requests = []

    def transport(request):
        requests.append(request)
        return httpx.Response(status, json={"error": {
            "code": code, "param": param, "message": "Synthetic provider failure.",
        }})

    with adapter_with_transport(transport) as client, pytest.raises(error_type):
        call_chat_completion(client, model="gpt-6-luna", messages=messages())
    assert len(requests) == 1


@pytest.mark.parametrize("maximum,expected_requests", [(1, 1), (2, 2)])
def test_optional_cache_retries_do_not_spend_the_last_inference_slot(maximum, expected_requests):
    bodies = []

    def transport(request):
        body = json.loads(request.content)
        bodies.append(body)
        if "prompt_cache" in json.dumps(body):
            return httpx.Response(400, json={"error": {
                "message": "Unsupported prompt_cache_breakpoint", "code": "unknown_parameter",
            }})
        return completed_stream('{"score": 3}')

    with adapter_with_transport(transport) as client, llm_request_budget(maximum) as budget:
        response = call_chat_completion(
            client, model="gpt-6-luna", messages=messages(),
            response_format={"type": "json_object"},
            prompt_cache_key="synthetic-rubric", prompt_cache_options={"mode": "implicit"},
        )
        assert json.loads(response.choices[0].message.content) == {"score": 3}
        assert budget.used == expected_requests
    assert len(bodies) == expected_requests
    assert bodies[-1]["text"] == {"format": {"type": "json_object"}}
    assert "json" in json.dumps(bodies[-1]["input"]).casefold()
    assert "prompt_cache" not in json.dumps(bodies[-1])
