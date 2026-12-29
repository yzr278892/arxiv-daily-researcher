"""Keyless connection checks exercise the real SDK with synthetic HTTP only."""

import json

import httpx
import openai
import pytest

from utils.config_io import validate_llm_connection
from utils.llm_parameters import clear_parameter_cache


@pytest.mark.parametrize("api_key", ["", "synthetic-provider-key"])
@pytest.mark.parametrize("status_code", [200, 401])
def test_probe_preserves_optional_auth_and_reports_server_rejection(monkeypatch, api_key, status_code):
    # An explicitly keyless provider must not inherit a different account's key.
    monkeypatch.setenv("OPENAI_API_KEY", "synthetic-environment-key")
    real_openai = openai.OpenAI
    clients, requests = [], []

    def respond(request):
        requests.append(request)
        if status_code == 401:
            return httpx.Response(401, json={"error": {
                "code": "invalid_api_key", "message": "Authentication required for this synthetic provider.",
            }})
        return httpx.Response(200, json={"model": "synthetic-model", "choices": [
            {"message": {"role": "assistant", "content": "OK"}},
        ]})

    def client_factory(**kwargs):
        client = real_openai(**kwargs, http_client=httpx.Client(transport=httpx.MockTransport(respond)))
        clients.append(client)
        return client

    monkeypatch.setattr(openai, "OpenAI", client_factory)
    clear_parameter_cache()
    try:
        ok, message = validate_llm_connection(api_key, "http://localhost:12345/v1", "synthetic-model")
    finally:
        clear_parameter_cache()

    assert ok is (status_code == 200)
    assert clients and all(client.is_closed() for client in clients)
    assert len(requests) == 1
    request = requests[0]
    assert request.method == "POST" and request.url.path == "/v1/chat/completions"
    assert json.loads(request.content)["model"] == "synthetic-model"
    if api_key:
        assert request.headers["Authorization"] == "Bearer " + api_key
    else:
        assert "Authorization" not in request.headers
    if status_code == 401:
        assert "401" in message and "Authentication required" in message


@pytest.mark.parametrize("base_url,model_name", [
    ("", "synthetic-model"), ("http://localhost:12345/v1", ""), ("", ""),
])
def test_keyless_probe_still_requires_base_url_and_model(monkeypatch, base_url, model_name):
    def unexpected_client(**kwargs):
        pytest.fail("Missing required fields must be rejected before creating an SDK client.")

    monkeypatch.setattr(openai, "OpenAI", unexpected_client)
    ok, message = validate_llm_connection("", base_url, model_name)
    assert not ok
    assert message == "Base URL and Model Name are required."
