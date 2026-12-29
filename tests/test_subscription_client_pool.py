"""Real SDK requests reuse transport without retaining stale authorization."""

from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import sys
import threading
from unittest.mock import patch

import httpx
import openai
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from utils import subscription_siwc as siwc
from utils.subscription_state import SubscriptionError


def stream_response():
    events = [
        {"type": "response.output_text.delta", "delta": "OK", "sequence_number": 1},
        {"type": "response.completed", "response": {"usage": {"input_tokens": 12, "output_tokens": 1}}},
    ]
    wire = "".join("data: " + json.dumps(event) + "\n\n" for event in events)
    return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=wire.encode())


def test_one_sdk_client_uses_fresh_request_tokens_and_closes_once():
    requests = []
    sdk_clients = []
    original = openai.OpenAI

    def transport(request):
        requests.append(request)
        return stream_response()

    def factory(**kwargs):
        supplied_transport = kwargs.pop("http_client", None)
        if supplied_transport is not None:
            supplied_transport.close()
        client = original(**kwargs, http_client=httpx.Client(transport=httpx.MockTransport(transport)))
        sdk_clients.append(client)
        return client

    adapter = siwc.SIWCClient(account_id="synthetic-registration")
    with patch("openai.OpenAI", side_effect=factory), patch.object(
        siwc, "get_access_token", side_effect=["synthetic-token-first", "synthetic-token-renewed"]
    ) as access:
        for _ in range(2):
            result = adapter.generate_chat(model="gpt-6-luna", messages=[{"role": "user", "content": "Test"}])
            assert result.choices[0].message.content == "OK"
    assert len(sdk_clients) == 1
    assert [request.headers["authorization"] for request in requests] == [
        "Bearer synthetic-token-first", "Bearer synthetic-token-renewed",
    ]
    assert all(call.args == ("synthetic-registration",) for call in access.call_args_list)
    assert all("Authorization" not in json.loads(request.content) for request in requests)
    adapter.close()
    adapter.close()
    assert sdk_clients[0].is_closed()
    with pytest.raises(SubscriptionError, match="closed"):
        adapter.generate_chat(model="gpt-6-luna", messages=[{"role": "user", "content": "Test"}])


def test_parallel_requests_freeze_one_account_and_share_one_sdk_client():
    original = openai.OpenAI
    headers = []
    lock = threading.Lock()

    def transport(request):
        with lock:
            headers.append(request.headers["authorization"])
        return stream_response()

    def factory(**kwargs):
        supplied_transport = kwargs.pop("http_client", None)
        if supplied_transport is not None:
            supplied_transport.close()
        return original(**kwargs, http_client=httpx.Client(transport=httpx.MockTransport(transport)))

    adapter = siwc.SIWCClient()
    try:
        with patch("openai.OpenAI", side_effect=factory) as sdk, patch.object(
            siwc, "selected_account", return_value={"client_id": "synthetic-registration"}
        ) as selected, patch.object(siwc, "get_access_token", return_value="synthetic-token"):
            with ThreadPoolExecutor(max_workers=4) as pool:
                results = list(pool.map(lambda _: adapter.generate_chat(
                    model="gpt-6-luna", messages=[{"role": "user", "content": "Test"}],
                ), range(8)))
            selected.assert_called_once()
            sdk.assert_called_once()
        assert len(results) == 8
        assert headers == ["Bearer synthetic-token"] * 8
    finally:
        adapter.close()
