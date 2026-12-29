"""Connection probes exercise the actual SDK request contract offline."""
import json
from types import SimpleNamespace
from unittest.mock import patch

import httpx
import openai
import pytest

from modern_webui import backend
from utils.config_io import validate_llm_connection
from utils.llm_parameters import clear_parameter_cache
from utils.subscription_state import SubscriptionTransientError


def probe(handler, **options):
    real_openai = openai.OpenAI
    clients, requests = [], []

    def dispatch(request):
        requests.append((request.url.path, json.loads(request.content)))
        return handler(requests[-1])

    def factory(**kwargs):
        client = real_openai(**kwargs, http_client=httpx.Client(transport=httpx.MockTransport(dispatch)))
        clients.append(client)
        return client

    clear_parameter_cache()
    with patch("openai.OpenAI", side_effect=factory):
        result = validate_llm_connection("synthetic-key", "https://synthetic.test/v1", "synthetic-model", **options)
    assert clients and all(client.is_closed() for client in clients)
    return result, requests


def chat_result(text="OK"):
    return httpx.Response(200, json={"model": "synthetic-model", "choices": [{"message": {"role": "assistant", "content": text}}]})


def test_probe_negotiates_parameters_like_worker_without_tiny_output_limit():
    def handler(request):
        path, data = request
        if "temperature" in data:
            return httpx.Response(400, json={"error": {"code": "unsupported_parameter", "param": "temperature",
                                                       "message": "temperature is not supported"}})
        return chat_result()

    (ok, _), requests = probe(handler, reasoning_effort="low")
    assert ok and len(requests) == 2
    assert requests[-1][1]["reasoning_effort"] == "low"
    assert all("max_tokens" not in payload for _, payload in requests)


@pytest.mark.parametrize("chat_missing", [False, True])
def test_probe_supports_responses_only_and_empty_chat_gateways(chat_missing):
    def handler(request):
        path, data = request
        if path.endswith("chat/completions"):
            if chat_missing:
                return httpx.Response(404, json={"error": {"message": "unknown endpoint /chat/completions"}})
            return chat_result("")
        return httpx.Response(200, json={"id": "resp_synthetic", "output": [
            {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": "OK"}]}
        ]})

    (ok, _), requests = probe(handler)
    assert ok and [path for path, _ in requests] == ["/v1/chat/completions", "/v1/responses"]


def test_empty_success_status_is_not_a_successful_probe():
    (ok, message), _ = probe(lambda request: httpx.Response(200, json={"choices": [], "output": []}))
    assert not ok and "未返回可用正文" in message


def test_missing_model_never_falls_back_to_another_endpoint():
    (ok, _), requests = probe(lambda request: httpx.Response(404, json={
        "error": {"code": "model_not_found", "message": "model does not exist"}}))
    assert not ok and len(requests) == 1


@pytest.mark.parametrize(("output", "ok"), [
    ('{"ok":true}', True),
    ("OK", False),
    ('{"ok":false}', False),
    (None, False),
])
def test_subscription_check_verifies_json_inference(output, ok):
    with patch.object(backend, "read_env", return_value={}), patch.object(
        backend, "subscription_public_status", return_value={"active": {"connected": True, "authorized": True}},
    ), patch("utils.subscription_siwc.SIWCClient") as adapter:
        if output is None:
            adapter.return_value.generate_chat.side_effect = SubscriptionTransientError("Synthetic provider unavailable.")
        else:
            adapter.return_value.generate_chat.return_value = SimpleNamespace(
                choices=[SimpleNamespace(message=SimpleNamespace(content=output))])
        result = backend.connection_test("smart_llm", {"auth_mode": "subscription", "model": "gpt6luna", "reasoning_effort": "low"})
        adapter.return_value.generate_chat.assert_called_once()
        assert adapter.return_value.generate_chat.call_args.kwargs["response_format"] == {"type": "json_object"}
    assert result["ok"] is ok
